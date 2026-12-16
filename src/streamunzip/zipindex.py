"""Zip index: a read-only snapshot of what is inside an archive.

Python's ``zipfile`` parses the End Of Central Directory (including Zip64) for
us; we only add the facts needed for *raw, chunked, resumable* extraction:

* where each entry's compressed bytes actually start (``data_start``) and end
  (``data_end``), so we can read/verify an entry without ``zipfile`` holding any
  state in memory and without needing the central directory afterwards;
* the archive layout check that makes reverse-order truncation safe.
"""

from __future__ import annotations

import os
import re
import stat
import struct
import sys
import zipfile
from dataclasses import asdict, dataclass

LOCAL_SIG = b"PK\x03\x04"
_DRIVE_RE = re.compile(r"^[A-Za-z]:")

METHOD_NAMES = {
    0: "stored",
    8: "deflate",
    12: "bzip2",
    14: "lzma",
    93: "zstd",
    99: "aes",
}


class ArchiveError(RuntimeError):
    """The file is not a zip archive we can work with."""


class LayoutError(ArchiveError):
    """The archive's byte layout is unsafe for reverse-order reclaiming."""


class UnsafePathError(ArchiveError):
    """An entry name would escape the destination directory (zip-slip)."""


class PathConflictError(ArchiveError):
    """Two entries map to the same output path, or a file is used as a directory."""


class UnsupportedMethodError(ArchiveError):
    """Compression method we cannot decode with the Python standard library."""


def method_name(method: int) -> str:
    return METHOD_NAMES.get(method, f"method-{method}")


@dataclass(frozen=True)
class Entry:
    name: str
    is_dir: bool
    is_symlink: bool
    hoff: int          # local file header offset
    data_start: int    # first byte of compressed data
    csize: int         # compressed size (from central directory)
    usize: int         # uncompressed size
    crc: int           # CRC-32 of uncompressed data
    method: int        # compression method
    flags: int         # general purpose bit flags

    @property
    def data_end(self) -> int:
        return self.data_start + self.csize

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Entry":
        try:
            return cls(
                name=str(d["name"]),
                is_dir=bool(d["is_dir"]),
                is_symlink=bool(d["is_symlink"]),
                hoff=int(d["hoff"]),
                data_start=int(d["data_start"]),
                csize=int(d["csize"]),
                usize=int(d["usize"]),
                crc=int(d["crc"]) & 0xFFFFFFFF,
                method=int(d["method"]),
                flags=int(d["flags"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ArchiveError(f"malformed state entry: {exc}") from exc


@dataclass
class Index:
    path: str
    file_size: int
    cd_offset: int          # where the central directory starts
    entries: list


def build_index(archive) -> Index:
    """Read the central directory and every local header (read-only)."""
    archive = os.fspath(archive)
    file_size = os.path.getsize(archive)
    try:
        zf = zipfile.ZipFile(archive, "r")
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise ArchiveError(f"cannot read zip central directory: {exc}") from exc

    entries = []
    with zf:
        cd_offset = int(zf.start_dir)
        with open(archive, "rb") as fp:
            for zi in zf.infolist():
                flags = int(zi.flag_bits)
                if flags & 0x1 or flags & 0x40:
                    raise ArchiveError(
                        f"entry {zi.filename!r} is encrypted; password-protected archives are not supported"
                    )
                hoff = int(zi.header_offset)
                fp.seek(hoff)
                raw = fp.read(30)
                if len(raw) < 30 or raw[:4] != LOCAL_SIG:
                    raise LayoutError(
                        f"missing local file header for {zi.filename!r} at offset {hoff}"
                    )
                _sig, _ver, _flags, method, _t, _d, _crc, _cs, _us, nlen, elen = struct.unpack(
                    "<4sHHHHHIIIHH", raw
                )
                if method != zi.compress_type:
                    raise LayoutError(
                        f"local header compression method ({method}) disagrees with central "
                        f"directory ({zi.compress_type}) for {zi.filename!r}"
                    )
                mode = (int(zi.external_attr) >> 16) & 0xFFFF
                is_symlink = int(zi.create_system) == 3 and stat.S_ISLNK(mode)
                entries.append(
                    Entry(
                        name=zi.filename,
                        is_dir=zi.is_dir(),
                        is_symlink=is_symlink,
                        hoff=hoff,
                        data_start=hoff + 30 + nlen + elen,
                        csize=int(zi.compress_size),
                        usize=int(zi.file_size),
                        crc=int(zi.CRC) & 0xFFFFFFFF,
                        method=int(zi.compress_type),
                        flags=flags,
                    )
                )
    return Index(path=os.path.abspath(archive), file_size=file_size, cd_offset=cd_offset, entries=entries)


def validate_layout(entries, cd_offset: int, archive_size: int) -> tuple:
    """Check that entries sit strictly in file order without overlapping.

    Reverse-order reclaim truncates the archive at ``entry.hoff`` after that
    entry is verified.  That is only safe if every entry located before
    ``entry.hoff`` ends at or before ``entry.hoff`` (no shared/overlapping
    ranges).  Returns ``(ok, reason)``.
    """
    ordered = sorted(entries, key=lambda e: (e.hoff, e.data_start))
    prev_end = 0
    for e in ordered:
        if e.hoff < prev_end:
            return False, (
                f"entry {e.name!r} starts at offset {e.hoff}, inside the previous entry "
                f"(which ends at {prev_end}); entries overlap or are out of order"
            )
        if e.data_start < e.hoff + 30:
            return False, f"entry {e.name!r} has an invalid data offset"
        if e.data_end > cd_offset or e.data_end > archive_size:
            return False, f"entry {e.name!r} extends past the end of the central directory"
        if e.csize < 0 or e.usize < 0:
            return False, f"entry {e.name!r} has a negative size"
        prev_end = e.data_end
    return True, None


def safe_parts(name: str) -> tuple:
    """Split a zip entry name into safe relative path components.

    Rejects absolute paths, drive letters, NUL bytes and any '..' component
    (the classic "zip slip" escape).  Backslashes are treated as separators so
    Windows-made archives get the same protection.
    """
    if "\x00" in name:
        raise UnsafePathError(f"entry name contains a NUL byte: {name!r}")
    n = name.replace("\\", "/")
    if n.startswith("/"):
        raise UnsafePathError(f"absolute entry path: {name!r}")
    parts = [p for p in n.split("/") if p not in ("", ".")]
    if not parts:
        raise UnsafePathError(f"empty entry path: {name!r}")
    if _DRIVE_RE.match(parts[0]):
        raise UnsafePathError(f"entry path has a drive prefix: {name!r}")
    for p in parts:
        if p == "..":
            raise UnsafePathError(f"entry path escapes the destination: {name!r}")
        if ":" in p and sys.platform == "win32":
            raise UnsafePathError(f"entry path has a reserved character: {name!r}")
    return tuple(parts)


def plan_targets(dest, entries) -> dict:
    """Map every entry to an output Path, rejecting unsafe or colliding names."""
    dest = os.path.abspath(os.fspath(dest))
    ci = sys.platform in ("darwin", "win32")

    def key(parts):
        return tuple(p.casefold() for p in parts) if ci else tuple(parts)

    targets = {}
    first = {}
    file_keys = set()
    for e in entries:
        parts = safe_parts(e.name)
        k = key(parts)
        if k in first:
            raise PathConflictError(
                f"entries {first[k]!r} and {e.name!r} map to the same output path"
                + (" (filesystem is case-insensitive)" if ci and first[k] != e.name else "")
            )
        first[k] = e.name
        if e.is_symlink:
            raise UnsafePathError(f"symlink entries are not extracted: {e.name!r}")
        if not e.is_dir:
            file_keys.add(k)
        targets[e.name] = os.path.join(dest, *parts)

    for k in file_keys:
        for i in range(1, len(k)):
            if k[:i] in file_keys:
                raise PathConflictError(
                    f"{first[k]!r} needs directory {first.get(k[:i], '/'.join(k[:i]))!r} but another entry is a file there"
                )
    return targets
