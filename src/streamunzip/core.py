"""Extraction engine: plan, guard, stream entries, verify, reclaim.

Two modes
---------
``keep``
    Extract every entry in archive order, verify size + CRC-32, leave the
    archive alone (or delete it at the very end with ``delete_source=True``).
    Works for every entry whose compression we can decode.

``reverse`` (default, the interesting one)
    Zip stores entries back to back, with the central directory at the *end*.
    We extract entries from the last one to the first; after an entry is fully
    written, fsync'ed and CRC-verified, we truncate the archive at that entry's
    local header offset.  Its compressed bytes are freed immediately, so the
    peak disk usage is roughly ``max(archive, extracted)`` instead of
    ``archive + extracted``.  Requires the archive and destination to share a
    filesystem, and entries to be stored in non-overlapping file order.

Crash safety (both modes)
-------------------------
Before any destructive step we snapshot the index to
``<archive>.streamunzip-state.json`` and append each finished entry to
``<archive>.streamunzip-done.log`` (fsync'ed) *before* truncating.  Output is
written to ``<name>.part`` and atomically renamed only after the size and
CRC-32 check pass.  Rerunning the same command resumes.
"""

from __future__ import annotations

import json
import os
import sys
import time
import zlib
from dataclasses import asdict, dataclass
from pathlib import Path

from .diskguard import DEFAULT_RESERVE, DiskGuard, DiskLowError, anchor_path, free_bytes
from .progress import Reporter, fmt_bytes, fmt_duration
from .zipindex import (
    ArchiveError,
    Entry,
    LayoutError,
    PathConflictError,
    UnsupportedMethodError,
    UnsafePathError,
    build_index,
    method_name,
    plan_targets,
    validate_layout,
)

CHUNK_DEFAULT = 4 << 20
STATE_FORMAT = "streamunzip-state/1"
_SUPPORTED_METHODS = (0, 8)  # stored, deflate


class ExtractionError(RuntimeError):
    """Generic failure while extracting."""


class ExtractionCancelled(ExtractionError):
    """Stopped on request.  Finished entries are kept; rerun to resume."""


class IntegrityError(ExtractionError):
    """Size or CRC-32 of an entry did not match the central directory."""


class StateError(ExtractionError):
    """A resume state file is inconsistent or cannot be used safely."""


# ---------------------------------------------------------------------------
# state store
# ---------------------------------------------------------------------------
def _fsync_dir(path) -> None:
    try:
        fd = os.open(os.fspath(path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _atomic_write_json(path: Path, obj) -> None:
    tmp = path.with_name(path.name + ".tmp")
    data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    _fsync_dir(path.parent)


class StateStore:
    """Index snapshot + append-only done log, stored next to the archive."""

    SUFFIX_JSON = ".streamunzip-state.json"
    SUFFIX_LOG = ".streamunzip-done.log"

    def __init__(self, archive):
        self.archive = Path(archive)
        self.json_path = Path(str(self.archive) + self.SUFFIX_JSON)
        self.log_path = Path(str(self.archive) + self.SUFFIX_LOG)

    def exists(self) -> bool:
        return self.json_path.is_file()

    def create(self, meta: dict, entries) -> None:
        data = dict(meta)
        data["format"] = STATE_FORMAT
        data["entries"] = [e.to_dict() for e in entries]
        _atomic_write_json(self.json_path, data)
        with open(self.log_path, "wb") as f:
            f.flush()
            os.fsync(f.fileno())
        _fsync_dir(self.log_path.parent)

    def load_meta(self):
        if not self.exists():
            return None
        try:
            with open(self.json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("format") != STATE_FORMAT:
            return None
        for key in ("archive", "archive_size", "dest", "mode", "entries"):
            if key not in data:
                return None
        return data

    def load_done(self) -> list:
        try:
            with open(self.log_path, "r", encoding="utf-8") as f:
                text = f.read()
        except FileNotFoundError:
            return []
        except OSError:
            return []
        out = []
        for line in text.splitlines():
            if not line.strip():
                continue
            try:
                name = json.loads(line)
            except ValueError:
                break  # torn last line (crash mid-write): ignore it and the rest
            if isinstance(name, str):
                out.append(name)
        return out

    def append_done(self, name: str) -> None:
        with open(self.log_path, "ab") as f:
            f.write((json.dumps(name, ensure_ascii=False) + "\n").encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())

    def remove(self) -> None:
        for p in (self.json_path, self.log_path, Path(str(self.json_path) + ".tmp")):
            try:
                p.unlink()
            except FileNotFoundError:
                pass
        _fsync_dir(self.json_path.parent)


# ---------------------------------------------------------------------------
# planning
# ---------------------------------------------------------------------------
@dataclass
class Job:
    archive: Path
    dest: Path
    mode: str
    entries: list
    remaining: list
    targets: dict
    store: StateStore
    state_resumed: bool
    archive_size_original: int
    layout_ok: bool
    cur_size: int
    extra: int
    files_done_before: int


def estimate_extra(mode: str, remaining, archive_bytes_now: int = 0) -> int:
    """Additional free bytes needed to finish the remaining entries.

    keep    : every remaining file is written while the archive stays intact.
    reverse : simulate the descending-offset order.  While entry *i* is in
              flight the archive still occupies at least ``data_end`` (and, for
              the first entry, the whole file including the central directory);
              after it is verified the archive shrinks to ``hoff``.  The peak of
              that curve minus what is already on disk is what we must have
              free before starting.
    """
    if mode == "keep":
        return sum(0 if e.is_dir else e.usize for e in remaining)
    peak = 0
    extracted = 0
    archive_on_disk = archive_bytes_now
    for e in remaining:
        size = 0 if e.is_dir else e.usize
        in_flight = max(e.data_end, archive_on_disk) + extracted + size
        peak = max(peak, in_flight)
        extracted += size
        archive_on_disk = e.hoff  # truncated here once the entry is verified
    return max(0, peak - archive_bytes_now)


def _prepare_job(archive, dest, mode: str, resume: bool) -> Job:
    archive = Path(archive).expanduser().resolve()
    dest = Path(dest).expanduser().resolve()
    if not archive.is_file():
        raise ArchiveError(f"archive not found or not a regular file: {archive}")
    if dest.exists() and not dest.is_dir():
        raise ExtractionError(f"destination exists and is not a directory: {dest}")

    store = StateStore(archive)
    cur_size = archive.stat().st_size

    meta = store.load_meta() if resume else None
    state_resumed = meta is not None
    entries = None
    layout_ok = False
    layout_reason = None
    archive_size = cur_size

    if meta is not None:
        if meta.get("mode") != mode:
            raise StateError(
                f"an interrupted job for {archive.name} was started in {meta.get('mode')!r} mode; "
                f"rerun with --mode {meta.get('mode')} or with --no-resume"
            )
        if meta.get("dest") != str(dest):
            raise StateError(
                f"an interrupted job for {archive.name} targets {meta.get('dest')!r}; "
                "use the same destination, or --no-resume to abandon it"
            )
        if meta.get("archive") != str(archive):
            raise StateError("state file belongs to a different archive path")
        entries = [Entry.from_dict(d) for d in meta["entries"]]
        archive_size = int(meta["archive_size"])
        layout_ok = bool(meta.get("layout_ok", False))
        if cur_size > archive_size:
            raise StateError(
                "archive is larger than when the job started (it was replaced). "
                "Remove the state files or rerun with --no-resume."
            )
        if cur_size == archive_size:
            idx = build_index(archive)
            if [e.to_dict() for e in idx.entries] != [e.to_dict() for e in entries]:
                # archive changed underneath us: the snapshot is stale
                meta = None
                state_resumed = False
                entries = None
            else:
                layout_ok, layout_reason = validate_layout(entries, idx.cd_offset, archive_size)
        else:
            if mode != "reverse":
                raise StateError(
                    "archive is truncated but the state was created in 'keep' mode; refusing to continue"
                )
            if not layout_ok:
                raise StateError("state snapshot is not layout-safe for reverse mode")

    if entries is None:
        try:
            idx = build_index(archive)
        except ArchiveError as exc:
            if store.exists():
                raise ArchiveError(
                    f"{exc} — state files for an interrupted job exist next to the archive "
                    f"({store.json_path.name}); resume with the same mode and destination"
                ) from exc
            raise
        entries = idx.entries
        archive_size = cur_size
        layout_ok, layout_reason = validate_layout(entries, idx.cd_offset, archive_size)
        state_resumed = False

    targets = plan_targets(dest, entries)
    names = {e.name for e in entries}

    done = []
    if state_resumed:
        seen = set()
        for n in store.load_done():
            if n in seen:
                continue
            if n not in names:
                raise StateError(f"done log references an entry missing from the snapshot: {n!r}")
            seen.add(n)
            done.append(n)

    if mode == "reverse":
        order = sorted(entries, key=lambda e: (e.hoff, e.data_start), reverse=True)
        k = len(done)
        if [e.name for e in order[:k]] != done:
            raise StateError("done log is not a prefix of the reverse extraction order; refusing to resume")
        for e in order[:k]:
            t = targets[e.name]
            if e.is_dir:
                if not os.path.isdir(t):
                    raise StateError(
                        f"output directory for completed entry {e.name!r} is missing: {t} "
                        "(the archive bytes for it were already reclaimed)"
                    )
            elif not (os.path.isfile(t) and os.path.getsize(t) == e.usize):
                raise StateError(
                    f"output for completed entry {e.name!r} is missing or has the wrong size: {t} "
                    "(the archive bytes for it were already reclaimed; it cannot be rebuilt)"
                )
        remaining = order[k:]
        checkpoint = order[k - 1].hoff if k > 0 else archive_size
        if cur_size > checkpoint:
            # crashed between the fsync'ed log append and the truncate: finish it
            os.truncate(archive, checkpoint)
            cur_size = checkpoint
        elif cur_size < checkpoint:
            raise StateError(
                f"archive is shorter ({cur_size} bytes) than the last checkpoint ({checkpoint} bytes); "
                "it was modified outside streamunzip"
            )
        files_done_before = sum(1 for e in order[:k] if not e.is_dir)
    else:
        order = sorted(entries, key=lambda e: (e.hoff, e.data_start))
        remaining = []
        kept = set(done)
        for e in order:
            if e.name in kept:
                t = targets[e.name]
                ok = os.path.isdir(t) if e.is_dir else (
                    os.path.isfile(t) and os.path.getsize(t) == e.usize
                )
                if ok:
                    continue
                kept.discard(e.name)  # output vanished: redo it (archive is intact in keep mode)
            remaining.append(e)
        files_done_before = sum(1 for e in order if e.name in kept and not e.is_dir)

    # ---- mode-specific feasibility checks --------------------------------
    if mode == "reverse":
        anchor = anchor_path(dest)
        if os.stat(anchor).st_dev != os.stat(archive).st_dev:
            raise ExtractionError(
                "reverse mode needs the archive and the destination on the same filesystem "
                "(freeing archive bytes does not free space on another volume); use --mode keep"
            )
        if not os.access(archive, os.W_OK):
            raise ExtractionError(
                "reverse mode rewrites the archive (truncates it), but the file is not writable; "
                "use --mode keep"
            )
        if not layout_ok:
            raise LayoutError(
                f"archive layout is not safe for reverse mode: {layout_reason}. Use --mode keep."
            )
        if not os.access(archive.parent, os.W_OK):
            raise ExtractionError(
                "cannot create the resume state file next to the archive (directory is not writable)"
            )
        for e in remaining:
            if not e.is_dir and e.method not in _SUPPORTED_METHODS:
                raise UnsupportedMethodError(
                    f"entry {e.name!r} uses {method_name(e.method)} compression; "
                    "streamunzip decodes stored and deflate only"
                )

    extra = estimate_extra(mode, remaining, cur_size)
    return Job(
        archive=archive,
        dest=dest,
        mode=mode,
        entries=entries,
        remaining=remaining,
        targets=targets,
        store=store,
        state_resumed=state_resumed,
        archive_size_original=archive_size,
        layout_ok=layout_ok,
        cur_size=cur_size,
        extra=extra,
        files_done_before=files_done_before,
    )


def plan_job(archive, dest, *, mode: str = "reverse", resume: bool = True) -> dict:
    """Return a summary dict for what a run would do, without writing anything."""
    job = _prepare_job(archive, dest, mode, resume)
    return {
        "archive": str(job.archive),
        "dest": str(job.dest),
        "mode": job.mode,
        "resumed": job.state_resumed,
        "entries_to_extract": len(job.remaining),
        "files_to_extract": sum(1 for e in job.remaining if not e.is_dir),
        "bytes_to_extract": sum(0 if e.is_dir else e.usize for e in job.remaining),
        "files_already_done": job.files_done_before,
        "needed_extra": job.extra,
        "archive_bytes_on_disk": job.cur_size,
        "layout_ok": job.layout_ok,
    }


# ---------------------------------------------------------------------------
# streaming decode
# ---------------------------------------------------------------------------
def _inflate_chunks(src, e, chunk_size):
    """Yield decompressed bytes for a raw deflate stream, bounded memory."""
    d = zlib.decompressobj(-zlib.MAX_WBITS)
    remaining = e.csize
    buf = b""
    while not d.eof:
        if not buf:
            if remaining <= 0:
                raise IntegrityError(f"truncated deflate stream in {e.name!r}")
            buf = src.read(min(chunk_size, remaining))
            if not buf:
                raise IntegrityError(f"archive ended inside the compressed data of {e.name!r}")
            remaining -= len(buf)
        out = d.decompress(buf, chunk_size)
        buf = d.unconsumed_tail
        if out:
            yield out
    # d.eof may be reached while zlib still buffers output beyond max_length
    while True:
        out = d.decompress(b"", chunk_size)
        if not out:
            break
        yield out
    tail = d.flush()
    if tail:
        yield tail


def _iter_decoded(src, e: Entry, chunk_size: int):
    if e.method == 0:
        src.seek(e.data_start)
        remaining = e.csize
        while remaining > 0:
            b = src.read(min(chunk_size, remaining))
            if not b:
                raise IntegrityError(f"archive ended inside the stored data of {e.name!r}")
            remaining -= len(b)
            yield b
        return
    if e.method == 8:
        src.seek(e.data_start)
        yield from _inflate_chunks(src, e, chunk_size)
        return
    raise UnsupportedMethodError(
        f"entry {e.name!r} uses {method_name(e.method)} compression; "
        "streamunzip decodes stored and deflate only"
    )


def _extract_one(src, e: Entry, target: str, guard: DiskGuard, chunk_size: int, rep: Reporter, cancel=None) -> None:
    tmp = f"{target}.part"
    crc = 0
    written = 0
    ok = False
    try:
        with open(tmp, "wb") as out:
            for chunk in _iter_decoded(src, e, chunk_size):
                if cancel is not None and cancel():
                    raise ExtractionCancelled(f"cancelled while extracting {e.name!r}")
                out.write(chunk)
                crc = zlib.crc32(chunk, crc)
                written += len(chunk)
                guard.account(len(chunk))
                rep.add(len(chunk))
            out.flush()
            os.fsync(out.fileno())
        guard.flushed()
        if written != e.usize:
            raise IntegrityError(
                f"size mismatch for {e.name!r}: central directory says {e.usize}, decoded {written}"
            )
        if (crc & 0xFFFFFFFF) != e.crc:
            raise IntegrityError(
                f"CRC-32 mismatch for {e.name!r}: central directory says {e.crc:08x}, "
                f"decoded {crc & 0xFFFFFFFF:08x}"
            )
        os.replace(tmp, target)
        ok = True
    finally:
        if not ok:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass


# ---------------------------------------------------------------------------
# summary
# ---------------------------------------------------------------------------
@dataclass
class Summary:
    mode: str
    files_extracted: int = 0
    files_skipped: int = 0
    bytes_extracted: int = 0
    elapsed: float = 0.0
    archive_removed: bool = False
    archive_bytes: int = 0
    min_free: int | None = None
    dry_run: bool = False
    resumed: bool = False
    reclaimed: int = 0
    needed_extra: int = 0
    free_before: int | None = None
    would_fail: bool = False
    entries_to_extract: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------
def extract_archive(
    archive,
    dest,
    *,
    mode: str = "reverse",
    delete_source: bool = False,
    reserve: int = DEFAULT_RESERVE,
    chunk_size: int = CHUNK_DEFAULT,
    check_bytes: int | None = None,
    free_fn=None,
    time_fn=None,
    resume: bool = True,
    dry_run: bool = False,
    quiet: bool = False,
    stream=None,
    on_event=None,
    cancel=None,
) -> Summary:
    """Extract ``archive`` into ``dest`` with disk-space protection.

    Raises DiskLowError (nothing unsafe is left behind; rerun to resume),
    IntegrityError (entry failed verification; archive bytes for it are still
    intact), ExtractionCancelled (``cancel()`` returned true; rerun to resume),
    LayoutError / UnsupportedMethodError / UnsafePathError /
    PathConflictError / StateError / ArchiveError.

    ``on_event`` (optional callable) receives progress dicts:
    ``start``, ``file_start``, ``progress``, ``file_done``, ``finish``.
    ``cancel`` (optional callable returning bool) is polled once per chunk.
    """
    def emit(ev: dict) -> None:
        if on_event is None:
            return
        try:
            on_event(ev)
        except Exception:
            pass  # a broken observer must never break an extraction

    if mode not in ("reverse", "keep"):
        raise ValueError("mode must be 'reverse' or 'keep'")
    if int(chunk_size) <= 0:
        raise ValueError("chunk_size must be positive")
    stream = stream or sys.stderr

    if dry_run:
        # plan against the on-disk archive as it is now; never mutate anything
        job = _prepare_job(archive, dest, mode, resume=False)
        anchor = anchor_path(dest)
        avail = int(free_fn() if free_fn is not None else free_bytes(anchor))
        would_fail = avail < job.extra + reserve
        return Summary(
            mode=mode,
            files_skipped=job.files_done_before,
            archive_bytes=job.archive_size_original,
            min_free=avail,
            dry_run=True,
            resumed=job.state_resumed,
            needed_extra=job.extra,
            free_before=avail,
            would_fail=would_fail,
            entries_to_extract=len(job.remaining),
        )

    job = _prepare_job(archive, dest, mode, resume=resume)
    job.dest.mkdir(parents=True, exist_ok=True)
    anchor = anchor_path(job.dest)

    guard_kwargs = dict(
        reserve=reserve,
        check_bytes=int(check_bytes) if check_bytes is not None else min(int(chunk_size), 4 << 20),
        free_fn=free_fn,
    )
    if time_fn is not None:
        guard_kwargs["time_fn"] = time_fn
    guard = DiskGuard(anchor, **guard_kwargs)
    # Nothing has been touched yet; fail here without leaving state files behind.
    guard.require(job.extra, what=f"starting a {mode} job")

    # Snapshot the index before anything destructive happens.
    if not job.state_resumed:
        job.store.create(
            {
                "archive": str(job.archive),
                "archive_size": job.archive_size_original,
                "dest": str(job.dest),
                "mode": job.mode,
                "layout_ok": job.layout_ok,
            },
            job.entries,
        )

    total_bytes = sum(0 if e.is_dir else e.usize for e in job.remaining)
    rep = Reporter(
        total_bytes, stream, enabled=not quiet, free_fn=guard.available,
        on_event=(lambda ev: emit(ev)) if on_event is not None else None,
    )
    total_files = sum(1 for e in job.remaining if not e.is_dir)
    files_done_now = job.files_done_before
    if not job.state_resumed:
        files_done_now = 0
    emit(
        {
            "type": "start",
            "archive": str(job.archive),
            "dest": str(job.dest),
            "mode": job.mode,
            "resumed": job.state_resumed,
            "entries": len(job.remaining),
            "files": total_files,
            "bytes": total_bytes,
            "needed_extra": job.extra,
            "free": guard.available(),
            "reserve": int(reserve),
            "files_already_done": job.files_done_before,
            "archive_bytes_on_disk": job.cur_size,
        }
    )

    start = time.monotonic()
    files_extracted = 0
    bytes_extracted = 0
    archive_removed = False
    reclaimed = 0
    archive_on_disk = job.cur_size
    file_index = 0
    files_total = job.files_done_before + total_files
    src = open(job.archive, "rb", buffering=0) if any(not e.is_dir for e in job.remaining) else None
    try:
        for e in job.remaining:
            if cancel is not None and cancel():
                raise ExtractionCancelled(f"cancelled before extracting {e.name!r}")
            target = job.targets[e.name]
            if e.is_dir:
                os.makedirs(target, exist_ok=True)
                job.store.append_done(e.name)
                if job.mode == "reverse":
                    freed = archive_on_disk - e.hoff
                    if freed > 0:
                        reclaimed += freed
                    os.truncate(job.archive, e.hoff)
                    archive_on_disk = e.hoff
                continue
            parent = os.path.dirname(target)
            if parent:
                os.makedirs(parent, exist_ok=True)
            guard.require(e.usize, what=f"extracting {e.name!r}")
            file_index += 1
            rep.set_file(e.name)
            emit(
                {
                    "type": "file_start",
                    "name": e.name,
                    "index": files_done_now + file_index,
                    "total": files_total,
                    "size": e.usize,
                    "free": guard.available(),
                }
            )
            _extract_one(src, e, target, guard, int(chunk_size), rep, cancel=cancel)
            files_extracted += 1
            bytes_extracted += e.usize
            # 1) durably record "done", 2) only then release archive bytes
            job.store.append_done(e.name)
            if job.mode == "reverse":
                freed = archive_on_disk - e.hoff
                if freed > 0:
                    reclaimed += freed
                os.truncate(job.archive, e.hoff)
                archive_on_disk = e.hoff
            free_now = guard.available()
            rep.file_done(free_bytes=free_now)
            emit(
                {
                    "type": "file_done",
                    "name": e.name,
                    "index": files_done_now + file_index,
                    "total": files_total,
                    "done": rep.done,
                    "total_bytes": total_bytes,
                    "free": free_now,
                    "reclaimed": reclaimed,
                    "archive_on_disk": archive_on_disk,
                }
            )

        # all entries verified: the archive (or its leftover prefix) is expendable
        if job.mode == "reverse" or delete_source:
            if src is not None:
                # Windows refuses to delete a file that is still open for reading
                src.close()
                src = None
            try:
                os.unlink(job.archive)
                archive_removed = True
            except FileNotFoundError:
                archive_removed = True
            _fsync_dir(job.archive.parent)
        job.store.remove()
    finally:
        if src is not None:
            src.close()
        rep.finish()

    summary = Summary(
        mode=mode,
        files_extracted=files_extracted,
        files_skipped=job.files_done_before,
        bytes_extracted=bytes_extracted,
        elapsed=time.monotonic() - start,
        archive_removed=archive_removed,
        archive_bytes=job.archive_size_original,
        min_free=guard.min_free,
        resumed=job.state_resumed,
        reclaimed=reclaimed,
        needed_extra=job.extra,
        entries_to_extract=len(job.remaining),
    )
    emit(
        {
            "type": "finish",
            "summary": summary.to_dict(),
            "archive_on_disk": archive_on_disk,
            "reclaimed": reclaimed,
        }
    )
    return summary


# ---------------------------------------------------------------------------
# inspection
# ---------------------------------------------------------------------------
def inspect_archive(archive, dest=None) -> dict:
    """Read-only report: contents, layout safety, space needed per mode."""
    archive = Path(archive).expanduser().resolve()
    idx = build_index(archive)
    entries = idx.entries
    layout_ok, layout_reason = validate_layout(entries, idx.cd_offset, idx.file_size)
    files = [e for e in entries if not e.is_dir]
    methods: dict = {}
    for e in entries:
        methods[method_name(e.method)] = methods.get(method_name(e.method), 0) + 1
    unsupported = sorted({e.name for e in files if e.method not in _SUPPORTED_METHODS})
    largest = max(files, key=lambda e: e.usize, default=None)
    order = sorted(entries, key=lambda e: (e.hoff, e.data_start), reverse=True)

    reverse_reason = None
    if not layout_ok:
        reverse_reason = layout_reason
    elif unsupported:
        reverse_reason = "unsupported compression: " + ", ".join(unsupported[:3])

    same_volume = None
    info = {
        "archive": str(archive),
        "archive_size": idx.file_size,
        "files": len(files),
        "dirs": len(entries) - len(files),
        "uncompressed": sum(e.usize for e in files),
        "compressed": sum(e.csize for e in files),
        "largest": {"name": largest.name, "size": largest.usize} if largest else None,
        "methods": methods,
        "layout_ok": layout_ok,
        "layout_reason": layout_reason,
        "unsupported": unsupported[:20],
        "unsupported_count": len(unsupported),
        "needed_extra": {
            "keep": sum(e.usize for e in files),
            "reverse": estimate_extra("reverse", order, idx.file_size)
            if reverse_reason is None
            else None,
        },
        "free_archive_volume": free_bytes(archive.parent),
        "free_dest_volume": None,
        "same_volume": None,
        "reverse_reason": reverse_reason,
    }
    if dest is not None:
        anchor = anchor_path(Path(dest).expanduser().resolve())
        info["free_dest_volume"] = free_bytes(anchor)
        same_volume = os.stat(anchor).st_dev == os.stat(archive).st_dev
        info["same_volume"] = same_volume
        if not same_volume:
            info["needed_extra"]["reverse"] = None
            info["reverse_reason"] = (
                "archive and destination are on different filesystems, "
                "so freeing archive bytes gives no space back to the destination"
            )
    return info


def render_inspect(info: dict, reserve: int = DEFAULT_RESERVE) -> str:
    lines = []
    add = lines.append
    add(f"archive           : {info['archive']}")
    add(f"size on disk      : {fmt_bytes(info['archive_size'])}")
    add(f"entries           : {info['files']} files, {info['dirs']} directories")
    ratio = (info["uncompressed"] / info["compressed"]) if info["compressed"] else 0.0
    add(
        f"uncompressed      : {fmt_bytes(info['uncompressed'])} "
        f"(compressed {fmt_bytes(info['compressed'])}, ratio {ratio:.2f}x)"
    )
    if info["largest"]:
        add(f"largest file      : {info['largest']['name']} ({fmt_bytes(info['largest']['size'])})")
    add("compression       : " + ", ".join(f"{k} x{v}" for k, v in sorted(info["methods"].items())))
    add(f"reverse-safe      : {'yes' if info['reverse_reason'] is None else 'NO — ' + info['reverse_reason']}")
    if info["unsupported_count"]:
        add(f"unsupported entries: {info['unsupported_count']} (e.g. {', '.join(info['unsupported'][:3])})")
    add(f"free (archive vol): {fmt_bytes(info['free_archive_volume'])}")
    if info["free_dest_volume"] is not None:
        add(
            f"free (dest vol)   : {fmt_bytes(info['free_dest_volume'])}  "
            f"(same filesystem: {'yes' if info['same_volume'] else 'NO'})"
        )
    free = info["free_dest_volume"] if info["free_dest_volume"] is not None else info["free_archive_volume"]
    add(f"reserve kept free : {fmt_bytes(reserve)}")
    add(f"extra space needed: keep {fmt_bytes(info['needed_extra']['keep'])}", )
    rev = info["needed_extra"]["reverse"]
    add(f"                    reverse {fmt_bytes(rev) if rev is not None else 'n/a'}")
    keep_ok = free >= info["needed_extra"]["keep"] + reserve
    keep_verdict = "OK" if keep_ok else "NOT ENOUGH SPACE"
    add(f"verdict keep      : {keep_verdict}")
    if rev is not None:
        rev_ok = free >= rev + reserve
        add(f"verdict reverse   : {'OK (recommended)' if rev_ok else 'NOT ENOUGH SPACE'}")
    else:
        add("verdict reverse   : unavailable")
    return "\n".join(lines)


def render_summary(s: Summary, reserve: int = DEFAULT_RESERVE) -> str:
    if s.dry_run:
        free = s.free_before or 0
        lines = [
            f"dry run — mode={s.mode}  entries={s.entries_to_extract}  resumed_state={s.resumed}",
            f"archive on disk   : {fmt_bytes(s.archive_bytes)}",
            f"extra space needed: {fmt_bytes(s.needed_extra)}",
            f"free right now    : {fmt_bytes(free)}  (reserve {fmt_bytes(reserve)})",
        ]
        if s.would_fail:
            lines.append(
                f"verdict           : NOT ENOUGH SPACE — short by {fmt_bytes(s.needed_extra + reserve - free)}"
            )
        else:
            lines.append(f"verdict           : OK — after finishing, free space would be about "
                         f"{fmt_bytes(max(0, free - s.needed_extra))}")
        return "\n".join(lines)

    speed = fmt_bytes(s.bytes_extracted / s.elapsed) + "/s" if s.elapsed > 0 else "n/a"
    lines = [
        f"done — {s.files_extracted} files, {fmt_bytes(s.bytes_extracted)} extracted in "
        f"{fmt_duration(s.elapsed)} ({speed}); skipped (already done): {s.files_skipped}",
    ]
    if s.reclaimed and not s.archive_removed:
        lines.append(f"reclaimed on the fly: {fmt_bytes(s.reclaimed)} of archive space freed")
    if s.archive_removed:
        lines.append(f"archive removed   : {fmt_bytes(s.archive_bytes)} reclaimed")
    else:
        lines.append(
            "archive kept      : pass --delete-source to remove it after every file is verified"
        )
    if s.min_free is not None:
        lines.append(f"lowest free space : {fmt_bytes(s.min_free)}")
    if s.resumed:
        lines.append("resumed from a previous interrupted run")
    return "\n".join(lines)
