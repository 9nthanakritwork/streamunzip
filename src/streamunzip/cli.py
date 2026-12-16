"""Command line interface: ``streamunzip ui | extract | inspect``."""

from __future__ import annotations

import argparse
import re
import sys

from . import __version__
from .core import (
    CHUNK_DEFAULT,
    ExtractionError,
    IntegrityError,
    StateError,
    extract_archive,
    inspect_archive,
    render_inspect,
    render_summary,
)
from .diskguard import DEFAULT_RESERVE, DiskLowError
from .zipindex import (
    ArchiveError,
    LayoutError,
    PathConflictError,
    UnsupportedMethodError,
    UnsafePathError,
)

_SIZE_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*(tib|tb|t|gib|gb|g|mib|mb|m|kib|kb|k|b)?$")
_UNITS = {
    None: 1, "b": 1,
    "k": 1024, "kb": 1024, "kib": 1024,
    "m": 1024 ** 2, "mb": 1024 ** 2, "mib": 1024 ** 2,
    "g": 1024 ** 3, "gb": 1024 ** 3, "gib": 1024 ** 3,
    "t": 1024 ** 4, "tb": 1024 ** 4, "tib": 1024 ** 4,
}


def parse_size(text: str) -> int:
    """Parse '512M', '1.5GiB', '4096' into bytes (binary units)."""
    s = str(text).strip().lower().replace("_", "").replace(",", "")
    m = _SIZE_RE.match(s)
    if not m:
        raise argparse.ArgumentTypeError(f"invalid size: {text!r} (try 512M, 2G, 4096)")
    value = float(m.group(1)) * _UNITS[m.group(2)]
    if value < 0:
        raise argparse.ArgumentTypeError("size must not be negative")
    return int(value)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="streamunzip",
        description=(
            "Extract huge .zip archives on a nearly full disk: chunked streaming, "
            "a hard disk-space guard, and (default) reverse-order reclaim of archive space."
        ),
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    e = sub.add_parser("extract", help="extract an archive into a destination directory")
    e.add_argument("archive", help="path to the .zip file")
    e.add_argument("-o", "--dest", required=True, help="destination directory (created if missing)")
    e.add_argument(
        "--mode", choices=["reverse", "keep"], default="reverse",
        help="reverse = free archive bytes as entries are verified (default); "
             "keep = leave the archive intact until everything is done",
    )
    e.add_argument(
        "--delete-source", action="store_true",
        help="keep mode only: delete the archive after every entry is verified",
    )
    e.add_argument("--reserve", type=parse_size, default=DEFAULT_RESERVE,
                   help="free space that must always remain (default 512M)")
    e.add_argument("--chunk-size", type=parse_size, default=CHUNK_DEFAULT,
                   help="read/write buffer per chunk (default 4M)")
    e.add_argument("--check-bytes", type=parse_size, default=None,
                   help="re-check free space after this many bytes (default: min(chunk-size, 4M))")
    e.add_argument("--dry-run", action="store_true",
                   help="print the plan and whether space would suffice; write nothing")
    e.add_argument("--no-resume", action="store_true",
                   help="ignore leftover state and start from scratch")
    e.add_argument("--quiet", action="store_true", help="no progress output")

    i = sub.add_parser("inspect", help="show contents, layout safety and space needed")
    i.add_argument("archive", help="path to the .zip file")
    i.add_argument("-o", "--dest", default=None, help="destination directory to evaluate against")
    i.add_argument("--reserve", type=parse_size, default=DEFAULT_RESERVE,
                   help="free space that must always remain (default 512M)")

    u = sub.add_parser("ui", help="open the local web UI (default when the .exe is double-clicked)")
    u.add_argument("--port", type=int, default=8765, help="port on 127.0.0.1 (default 8765; next free port is used if busy)")
    u.add_argument("--no-browser", action="store_true", help="do not open the browser automatically")
    return p


def _cmd_extract(args) -> int:
    summary = extract_archive(
        args.archive,
        args.dest,
        mode=args.mode,
        delete_source=args.delete_source,
        reserve=args.reserve,
        chunk_size=args.chunk_size,
        check_bytes=args.check_bytes,
        resume=not args.no_resume,
        dry_run=args.dry_run,
        quiet=args.quiet,
    )
    print(render_summary(summary, reserve=args.reserve))
    return 2 if summary.would_fail else 0


def _cmd_inspect(args) -> int:
    info = inspect_archive(args.archive, args.dest)
    print(render_inspect(info, reserve=args.reserve))
    return 0


def main(argv=None) -> int:
    parser = build_parser()
    if argv is None:
        argv = sys.argv[1:]
        # Double-clicking the packaged .exe passes no arguments: go straight to the UI.
        if not argv and getattr(sys, "frozen", False):
            argv = ["ui"]
    if not argv:
        parser.print_help()
        return 0
    args = parser.parse_args(argv)
    try:
        if args.cmd == "ui":
            from .webui import run_ui

            return run_ui(port=args.port, open_browser=not args.no_browser)
        if args.cmd == "extract":
            return _cmd_extract(args)
        return _cmd_inspect(args)
    except DiskLowError as exc:
        print(f"error: {exc}", file=sys.stderr)
        print(
            "hint: free some space (or pick a smaller --reserve) and run the same command again; "
            "completed files are kept and re-verified ones are skipped.",
            file=sys.stderr,
        )
        return 2
    except IntegrityError as exc:
        print(f"error: integrity check failed: {exc}", file=sys.stderr)
        print(
            "hint: the output file was discarded and the archive bytes for that entry "
            "were NOT reclaimed. The archive may be corrupted; try --mode keep to "
            "salvage the remaining entries.",
            file=sys.stderr,
        )
        return 3
    except StateError as exc:
        print(f"error: resume state problem: {exc}", file=sys.stderr)
        return 4
    except (
        UnsafePathError,
        PathConflictError,
        LayoutError,
        UnsupportedMethodError,
        ArchiveError,
        ExtractionError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 4
    except KeyboardInterrupt:
        print(
            "\ninterrupted — run the same command again to resume "
            "(partial .part files are removed automatically).",
            file=sys.stderr,
        )
        return 130
    except OSError as exc:
        print(f"error: I/O failure: {exc}", file=sys.stderr)
        print("hint: run the same command again to resume from the last verified entry.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
