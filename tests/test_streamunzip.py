"""Test suite (standard library unittest; run: PYTHONPATH=src python3 -m unittest -v)."""

from __future__ import annotations

import io
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from streamunzip import (  # noqa: E402
    ArchiveError,
    DiskLowError,
    IntegrityError,
    UnsafePathError,
    extract_archive,
    inspect_archive,
    plan_job,
)
from streamunzip.cli import parse_size  # noqa: E402
from streamunzip.core import render_inspect, render_summary  # noqa: E402
from streamunzip.zipindex import build_index  # noqa: E402

RESERVE = 256 * 1024
CHUNK = 512 * 1024


def rand_bytes(n: int, seed: int = 1) -> bytes:
    return random.Random(seed).randbytes(n)


def make_zip(path: Path, files, *, compress=zipfile.ZIP_DEFLATED) -> Path:
    """files: list of (name, bytes). A name ending with '/' is a directory entry."""
    with zipfile.ZipFile(path, "w", compress) as zf:
        for name, data in files:
            if name.endswith("/"):
                zi = zipfile.ZipInfo(name)
                zi.external_attr = 0o40755 << 16
                zf.writestr(zi, b"")
            else:
                zf.writestr(name, data)
    return path


class _Unseekable(io.RawIOBase):
    """File wrapper without seek(), to make zipfile emit data descriptors."""

    def __init__(self, f):
        self.f = f

    def writable(self):
        return True

    def write(self, b):
        return self.f.write(b)

    def tell(self):
        return self.f.tell()

    def seekable(self):
        return False

    def flush(self):
        self.f.flush()


class FakeDisk:
    """Volume model: capacity minus bytes on disk (archive + destination tree)."""

    def __init__(self, capacity: int, archive: Path, dest: Path, reserve: int = RESERVE):
        self.capacity = capacity
        self.archive = Path(archive)
        self.dest = Path(dest)
        self.reserve = reserve
        self.sizes_log: list = []
        self.used_log: list = []
        self.collapse_part_over: int | None = None
        self.collapse_after_finished: int = 1
        self.hook = None

    def finished_files(self) -> int:
        count = 0
        if self.dest.exists():
            for _dirpath, _dirs, files in os.walk(self.dest):
                count += sum(1 for name in files if not name.endswith(".part"))
        return count

    @staticmethod
    def _tree_bytes(root: Path) -> int:
        total = 0
        if root.exists():
            for dirpath, _dirs, files in os.walk(root):
                for name in files:
                    try:
                        total += os.path.getsize(os.path.join(dirpath, name))
                    except OSError:
                        pass
        return total

    def archive_size(self) -> int:
        try:
            return self.archive.stat().st_size
        except FileNotFoundError:
            return 0

    def used(self) -> int:
        return self.archive_size() + self._tree_bytes(self.dest)

    def __call__(self) -> int:
        used = self.used()
        self.sizes_log.append(self.archive_size())
        self.used_log.append(used)
        if self.collapse_part_over is not None and self.capacity > used + self.reserve:
            if self.finished_files() >= self.collapse_after_finished and self.dest.exists():
                for dirpath, _dirs, files in os.walk(self.dest):
                    for name in files:
                        if name.endswith(".part"):
                            try:
                                if os.path.getsize(os.path.join(dirpath, name)) >= self.collapse_part_over:
                                    self.capacity = self.used() + self.reserve - 1
                            except OSError:
                                pass
        if self.hook is not None:
            self.hook(self)
        return max(0, self.capacity - self.used())

    @property
    def peak_used(self) -> int:
        return max(self.used_log) if self.used_log else 0


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="t-su-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def tree_of(self, root: Path) -> dict:
        out = {}
        for dirpath, _dirs, files in os.walk(root):
            for name in files:
                p = Path(dirpath) / name
                out[str(p.relative_to(root))] = p.read_bytes()
        return out

    def assertNoLeftovers(self, dest: Path, archive: Path):
        self.assertFalse(Path(str(archive) + ".streamunzip-state.json").exists())
        self.assertFalse(Path(str(archive) + ".streamunzip-done.log").exists())
        if dest.exists():
            self.assertEqual([p for p in dest.rglob("*.part")], [])


class RoundTripTests(Base):
    def build_sample(self):
        files = [
            ("a/hello.txt", b"hello world\n" * 100),
            ("a/b/zeros.bin", b"\0" * (6 * 1024 * 1024)),          # very compressible
            ("c/rand1.bin", rand_bytes(3 * 1024 * 1024, 1)),
            ("c/deep/dir/rand2.bin", rand_bytes(5 * 1024 * 1024, 2)),
            ("zero.dat", b""),
            ("empty/", b""),
        ]
        arc = make_zip(self.tmp / "sample.zip", files)
        expected = {n: d for n, d in files if not n.endswith("/")}
        return arc, expected

    def check_tree(self, dest: Path, expected: dict):
        got = self.tree_of(dest)
        self.assertEqual(sorted(got.keys()), sorted(expected.keys()))
        for k, v in expected.items():
            self.assertEqual(len(got[k]), len(v), k)
            self.assertEqual(got[k], v, k)
        self.assertTrue((dest / "empty").is_dir())

    def test_keep_mode_roundtrip(self):
        arc, expected = self.build_sample()
        size_before = arc.stat().st_size
        dest = self.tmp / "out-keep"
        summary = extract_archive(
            arc, dest, mode="keep", chunk_size=CHUNK, reserve=RESERVE,
            free_fn=lambda: 1 << 50, quiet=True,
        )
        self.assertEqual(summary.files_extracted, len(expected))
        self.assertFalse(summary.archive_removed)
        self.assertEqual(arc.stat().st_size, size_before)
        self.check_tree(dest, expected)
        self.assertNoLeftovers(dest, arc)

    def test_reverse_mode_roundtrip_and_reclaim(self):
        arc, expected = self.build_sample()
        dest = self.tmp / "out-rev"
        info = inspect_archive(arc, dest)
        original = arc.stat().st_size
        extra = info["needed_extra"]["reverse"]
        self.assertIsNotNone(extra)
        # tight volume: only the reverse peak estimate is available (plus slack)
        disk = FakeDisk(original + extra + RESERVE + 2 * 1024 * 1024, arc, dest)
        summary = extract_archive(
            arc, dest, mode="reverse", chunk_size=CHUNK, reserve=RESERVE,
            check_bytes=CHUNK, free_fn=disk, quiet=True,
        )
        self.assertEqual(summary.files_extracted, len(expected))
        self.assertTrue(summary.archive_removed)
        self.assertFalse(arc.exists())
        self.check_tree(dest, expected)
        self.assertNoLeftovers(dest, arc)
        # the archive shrank progressively (several distinct sizes before vanishing)
        self.assertEqual(0, disk.sizes_log[-1])  # gone at the very end
        seen = [s for s in disk.sizes_log if s > 0]
        self.assertEqual(seen[0], original)                 # started from the full archive
        self.assertGreater(len(set(seen)), 2)               # several distinct sizes
        self.assertLess(min(seen), original)                # actually shrank before vanishing
        self.assertTrue(all(a >= b for a, b in zip(seen, seen[1:])))  # monotonic non-increasing
        # never dipped into the reserve
        self.assertLessEqual(disk.peak_used, disk.capacity - RESERVE)

    def test_reverse_succeeds_where_keep_cannot_fit(self):
        arc, expected = self.build_sample()
        original = arc.stat().st_size
        dest = self.tmp / "out-tight"
        info = inspect_archive(arc, dest)
        self.assertGreater(info["needed_extra"]["keep"], info["needed_extra"]["reverse"])
        capacity = original + info["needed_extra"]["reverse"] + RESERVE + 2 * 1024 * 1024
        disk = FakeDisk(capacity, arc, dest)
        with self.assertRaises(DiskLowError):
            extract_archive(
                arc, dest, mode="keep", chunk_size=CHUNK, reserve=RESERVE,
                free_fn=disk, quiet=True,
            )
        # failed before writing anything and left no state behind
        self.assertEqual(self.tree_of(dest) if dest.exists() else {}, {})
        self.assertNoLeftovers(dest, arc)
        self.assertEqual(arc.stat().st_size, original)

        disk = FakeDisk(capacity, arc, dest)
        summary = extract_archive(
            arc, dest, mode="reverse", chunk_size=CHUNK, reserve=RESERVE,
            check_bytes=CHUNK, free_fn=disk, quiet=True,
        )
        self.assertTrue(summary.archive_removed)
        self.check_tree(dest, expected)

    def test_data_descriptor_entries_reverse(self):
        # zipfile written to an unseekable stream sets flag bit 3 (data descriptor)
        arc = self.tmp / "dd.zip"
        data = rand_bytes(2 * 1024 * 1024, 7)
        with open(arc, "wb") as raw:
            with zipfile.ZipFile(_Unseekable(raw), "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("x/first.bin", data[:1024 * 1024])
                zf.writestr("x/second.txt", b"streamed " * 5000)
        idx = build_index(arc)
        self.assertTrue(any(e.flags & 0x08 for e in idx.entries), "test setup: no data descriptor flag")
        dest = self.tmp / "out-dd"
        summary = extract_archive(
            arc, dest, mode="reverse", chunk_size=64 * 1024, reserve=RESERVE,
            free_fn=lambda: 1 << 50, quiet=True,
        )
        self.assertTrue(summary.archive_removed)
        self.assertEqual(self.tree_of(dest), {
            "x/first.bin": data[:1024 * 1024],
            "x/second.txt": b"streamed " * 5000,
        })


class LowDiskTests(Base):
    FILES = [
        ("p01.bin", rand_bytes(1 * 1024 * 1024, 11)),
        ("p02.bin", rand_bytes(2 * 1024 * 1024, 12)),
        ("p03.bin", rand_bytes(4 * 1024 * 1024, 13)),
        ("p04.bin", rand_bytes(1 * 1024 * 1024, 14)),
    ]

    def setUp(self):
        super().setUp()
        self.arc = make_zip(self.tmp / "big.zip", self.FILES)
        self.expected = dict(self.FILES)
        self.original = self.arc.stat().st_size

    def _capacity(self, mode: str, dest: Path) -> int:
        info = inspect_archive(self.arc, dest)
        return self.original + info["needed_extra"][mode] + RESERVE + 2 * 1024 * 1024

    def test_mid_file_abort_and_resume_reverse(self):
        dest = self.tmp / "out-abort-rev"
        capacity = self._capacity("reverse", dest)
        disk = FakeDisk(capacity, self.arc, dest)
        disk.collapse_part_over = 512 * 1024  # "another program fills the disk" mid-file

        with self.assertRaises(DiskLowError):
            extract_archive(
                self.arc, dest, mode="reverse", chunk_size=CHUNK, reserve=RESERVE,
                check_bytes=CHUNK, free_fn=disk, quiet=True,
            )
        # partial output was discarded; verified entries and archive bytes are consistent
        state = Path(str(self.arc) + ".streamunzip-state.json")
        log = Path(str(self.arc) + ".streamunzip-done.log")
        self.assertTrue(state.exists() and log.exists())
        done = [l for l in log.read_text().splitlines() if l.strip()]
        self.assertGreaterEqual(len(done), 1)
        self.assertLess(len(done), len(self.FILES))
        self.assertEqual(list(dest.rglob("*.part")), [])
        self.assertLess(self.arc.stat().st_size, self.original)
        # every recorded entry has a correct output; nothing half-written is visible
        got = self.tree_of(dest)
        self.assertEqual(len(got), len(done))
        for name, data in got.items():
            self.assertEqual(data, self.expected[name])
        size_at_abort = self.arc.stat().st_size

        # user frees space (or the other program exits): resume with the same command
        disk.collapse_part_over = None
        disk.capacity = 1 << 40
        summary = extract_archive(
            self.arc, dest, mode="reverse", chunk_size=CHUNK, reserve=RESERVE,
            check_bytes=CHUNK, free_fn=disk, quiet=True,
        )
        self.assertTrue(summary.resumed)
        self.assertEqual(summary.files_skipped, len(done))
        self.assertEqual(summary.files_extracted, len(self.FILES) - len(done))
        self.assertTrue(summary.archive_removed)
        self.assertEqual(self.tree_of(dest), self.expected)
        self.assertNoLeftovers(dest, self.arc)

    def test_mid_file_abort_and_resume_keep(self):
        dest = self.tmp / "out-abort-keep"
        disk = FakeDisk(self._capacity("keep", dest), self.arc, dest)
        disk.collapse_part_over = 512 * 1024
        with self.assertRaises(DiskLowError):
            extract_archive(
                self.arc, dest, mode="keep", chunk_size=CHUNK, reserve=RESERVE,
                check_bytes=CHUNK, free_fn=disk, quiet=True,
            )
        self.assertEqual(self.arc.stat().st_size, self.original)  # archive untouched
        self.assertEqual(list(dest.rglob("*.part")), [])
        log = Path(str(self.arc) + ".streamunzip-done.log")
        done = [l for l in log.read_text().splitlines() if l.strip()]
        self.assertGreaterEqual(len(done), 1)
        self.assertLess(len(done), len(self.FILES))

        disk.collapse_part_over = None
        summary = extract_archive(
            self.arc, dest, mode="keep", chunk_size=CHUNK, reserve=RESERVE,
            check_bytes=CHUNK, free_fn=lambda: 1 << 50, quiet=True,
        )
        self.assertTrue(summary.resumed)
        self.assertEqual(summary.files_skipped, len(done))
        self.assertEqual(self.tree_of(dest), self.expected)
        self.assertNoLeftovers(dest, self.arc)
        self.assertTrue(self.arc.exists())

    def test_per_entry_precheck_stops_before_writing_big_file(self):
        # After the first entry the volume is (almost) full; the guard must refuse
        # to start the second entry, before creating its .part file.
        dest = self.tmp / "out-entry"
        first = self.FILES[0][1]
        disk = FakeDisk(1 << 40, self.arc, dest)

        def fill_disk(d: FakeDisk):
            if d.finished_files() >= 1 and d.capacity > (1 << 39):
                d.capacity = d.used() + RESERVE + 1000  # 1000 bytes of slack left
                d.used_log.append(d.used())
        disk.hook = fill_disk
        with self.assertRaises(DiskLowError):
            extract_archive(
                self.arc, dest, mode="keep", chunk_size=CHUNK, reserve=RESERVE,
                check_bytes=CHUNK, free_fn=disk, quiet=True,
            )
        got = self.tree_of(dest)
        self.assertEqual(got, {"p01.bin": first})
        self.assertEqual(list(dest.rglob("*.part")), [])
        self.assertEqual(self.arc.stat().st_size, self.original)

        # free space -> resume finishes the rest without redoing p01.bin
        disk.hook = None
        disk.capacity = 1 << 40
        summary = extract_archive(
            self.arc, dest, mode="keep", chunk_size=CHUNK, reserve=RESERVE,
            check_bytes=CHUNK, free_fn=disk, quiet=True,
        )
        self.assertTrue(summary.resumed)
        self.assertEqual(summary.files_skipped, 1)
        self.assertEqual(self.tree_of(dest), self.expected)
        self.assertNoLeftovers(dest, self.arc)

    def test_delete_source_after_all_verified(self):
        dest = self.tmp / "out-del"
        summary = extract_archive(
            self.arc, dest, mode="keep", delete_source=True, chunk_size=CHUNK,
            reserve=RESERVE, free_fn=lambda: 1 << 50, quiet=True,
        )
        self.assertTrue(summary.archive_removed)
        self.assertFalse(self.arc.exists())
        self.assertEqual(self.tree_of(dest), self.expected)
        self.assertNoLeftovers(dest, self.arc)


class SafetyTests(Base):
    def test_safe_parts_rejects_nul_and_dotdot(self):
        from streamunzip.zipindex import safe_parts
        for bad in ("a/\0b", "../x", "a/../../b", "/abs", "C:/x", "..\\x", "", "/"):
            with self.assertRaises(UnsafePathError, msg=repr(bad)):
                safe_parts(bad)
        self.assertEqual(safe_parts("dir/sub/file.txt"), ("dir", "sub", "file.txt"))
        self.assertEqual(safe_parts("dir\\win\\file.txt"), ("dir", "win", "file.txt"))
        self.assertEqual(safe_parts("./a//b.txt"), ("a", "b.txt"))

    def test_zip_slip_is_rejected(self):
        arc = self.tmp / "evil.zip"
        with zipfile.ZipFile(arc, "w") as zf:
            zf.writestr("../../escaped.txt", b"nope")
            zf.writestr("ok.txt", b"fine")
        dest = self.tmp / "jail" / "out"
        with self.assertRaises(UnsafePathError):
            extract_archive(arc, dest, mode="keep", free_fn=lambda: 1 << 50, quiet=True)
        self.assertFalse((self.tmp / "escaped.txt").exists())
        self.assertFalse((self.tmp / "jail" / "escaped.txt").exists())
        self.assertEqual(arc.stat().st_size > 0, True)  # archive untouched

    def test_backslash_and_absolute_paths_rejected(self):
        for bad in ("..\\..\\win.txt", "/etc/passwd", "C:\\game\\x.dll"):
            arc = self.tmp / f"bad{abs(hash(bad))}.zip"
            with zipfile.ZipFile(arc, "w") as zf:
                zf.writestr("good.txt", b"ok")
                zi = zipfile.ZipInfo(bad)
                zf.writestr(zi, b"x")
            with self.assertRaises(UnsafePathError, msg=bad):
                extract_archive(
                    arc, self.tmp / f"out{abs(hash(bad))}", mode="keep",
                    free_fn=lambda: 1 << 50, quiet=True,
                )

    def test_duplicate_names_rejected(self):
        arc = self.tmp / "dup.zip"
        with zipfile.ZipFile(arc, "w") as zf:
            zf.writestr("same.txt", b"1")
            zf.writestr("same.txt", b"2")
        with self.assertRaises(ArchiveError):
            extract_archive(arc, self.tmp / "o", mode="keep", free_fn=lambda: 1 << 50, quiet=True)

    def test_crc_mismatch_keeps_archive_intact(self):
        arc = make_zip(self.tmp / "crc.zip", [
            ("aaa.bin", rand_bytes(1024 * 1024, 21)),
            ("zzz.bin", rand_bytes(1024 * 1024, 22)),
        ])
        idx = build_index(arc)
        last = max(idx.entries, key=lambda e: e.hoff)  # first entry extracted in reverse mode
        with open(arc, "r+b") as f:
            f.seek(last.data_start + 5000)
            b = f.read(1)
            f.seek(last.data_start + 5000)
            f.write(bytes([b[0] ^ 0xFF]))
        size_before = arc.stat().st_size
        dest = self.tmp / "o-crc"
        with self.assertRaises(IntegrityError):
            extract_archive(
                arc, dest, mode="reverse", chunk_size=64 * 1024, reserve=RESERVE,
                free_fn=lambda: 1 << 50, quiet=True,
            )
        # whichever entry failed, no archive bytes were reclaimed for it
        self.assertGreaterEqual(arc.stat().st_size, size_before - 0)
        self.assertEqual(list(dest.rglob("*.part")), [])
        self.assertFalse((dest / last.name).exists())

    def test_truncated_archive_fails_without_state(self):
        arc = make_zip(self.tmp / "trunc.zip", [("a.bin", rand_bytes(200_000, 3))])
        data = arc.read_bytes()[:-30]
        arc.write_bytes(data)
        with self.assertRaises(ArchiveError):
            extract_archive(arc, self.tmp / "o2", mode="keep", free_fn=lambda: 1 << 50, quiet=True)

    def test_missing_output_for_reclaimed_entry_refuses_resume(self):
        arc = make_zip(self.tmp / "res.zip", [
            ("a.bin", rand_bytes(300_000, 31)),
            ("b.bin", rand_bytes(300_000, 32)),
        ])
        dest = self.tmp / "o-res"
        disk = FakeDisk(arc.stat().st_size + 4 * 1024 * 1024, arc, dest)
        disk.collapse_part_over = 128 * 1024
        with self.assertRaises(DiskLowError):
            extract_archive(
                arc, dest, mode="reverse", chunk_size=64 * 1024, reserve=RESERVE,
                check_bytes=64 * 1024, free_fn=disk, quiet=True,
            )
        # user deletes one of the finished outputs, then tries to resume
        finished = [p for p in dest.glob("*.bin")]
        self.assertTrue(finished)
        finished[0].unlink()
        disk.collapse_part_over = None
        disk.capacity = 1 << 40
        with self.assertRaises(Exception) as cm:
            extract_archive(
                arc, dest, mode="reverse", chunk_size=64 * 1024, reserve=RESERVE,
                check_bytes=64 * 1024, free_fn=disk, quiet=True,
            )
        self.assertIn("cannot be rebuilt", str(cm.exception))


class InspectCliTests(Base):
    def test_inspect_and_plan_and_render(self):
        arc = make_zip(self.tmp / "i.zip", [
            ("a.txt", b"x" * 10_000),
            ("b.bin", rand_bytes(100_000, 5)),
        ])
        dest = self.tmp / "o"
        info = inspect_archive(arc, dest)
        self.assertEqual(info["files"], 2)
        self.assertTrue(info["layout_ok"])
        self.assertEqual(info["needed_extra"]["keep"], 110_000)
        self.assertIsNotNone(info["needed_extra"]["reverse"])
        self.assertLess(info["needed_extra"]["reverse"], info["needed_extra"]["keep"])
        text = render_inspect(info, reserve=RESERVE)
        self.assertIn("reverse-safe      : yes", text)
        self.assertIn("verdict reverse", text)

        plan = plan_job(arc, dest, mode="reverse")
        self.assertEqual(plan["files_to_extract"], 2)
        self.assertEqual(plan["needed_extra"], info["needed_extra"]["reverse"])
        self.assertEqual(self.tree_of(dest) if dest.exists() else {}, {})  # plan wrote nothing

        dry = extract_archive(arc, dest, mode="reverse", dry_run=True, reserve=RESERVE,
                              free_fn=lambda: 1 << 50)
        self.assertTrue(dry.dry_run)
        self.assertFalse(dry.would_fail)
        self.assertIn("dry run", render_summary(dry, reserve=RESERVE))
        self.assertEqual(arc.stat().st_size > 0, True)
        self.assertEqual(self.tree_of(dest) if dest.exists() else {}, {})

    def test_cli_extract_and_inspect(self):
        arc = make_zip(self.tmp / "cli.zip", [
            ("data/one.txt", b"one" * 1000),
            ("data/two.bin", rand_bytes(200_000, 9)),
        ])
        dest = self.tmp / "cli-out"
        env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
        r = subprocess.run(
            [sys.executable, "-m", "streamunzip", "inspect", str(arc), "-o", str(dest)],
            capture_output=True, text=True, env=env,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("verdict reverse", r.stdout)
        r = subprocess.run(
            [sys.executable, "-m", "streamunzip", "extract", str(arc), "-o", str(dest),
             "--chunk-size", "64K", "--reserve", "1M"],
            capture_output=True, text=True, env=env,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("archive removed", r.stdout)
        self.assertEqual(sorted(p.name for p in dest.rglob("*") if p.is_file()),
                         ["one.txt", "two.bin"])
        self.assertFalse(arc.exists())

    def test_parse_size(self):
        self.assertEqual(parse_size("512M"), 512 * 1024 ** 2)
        self.assertEqual(parse_size("1.5GiB"), int(1.5 * 1024 ** 3))
        self.assertEqual(parse_size("4096"), 4096)
        self.assertEqual(parse_size("2g"), 2 * 1024 ** 3)
        with self.assertRaises(Exception):
            parse_size("lots")


if __name__ == "__main__":
    unittest.main(verbosity=2)
