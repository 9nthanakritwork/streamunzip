#!/usr/bin/env python3
"""Build a single-file executable for the current OS with PyInstaller.

    python packaging/build.py            # -> dist/streamunzip(.exe)
    python packaging/build.py --name streamunzip --clean

Run it with a Python that has PyInstaller installed (``pip install pyinstaller``).
The result is a console program: double-clicking it opens the web UI in the
default browser; from a terminal it is the normal ``streamunzip`` CLI
(``extract``, ``inspect``, ``ui``).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    ap = argparse.ArgumentParser(description="Build streamunzip as a one-file executable")
    ap.add_argument("--name", default="streamunzip", help="output file name (without extension)")
    ap.add_argument("--dist", default=str(ROOT / "dist"), help="output directory")
    ap.add_argument("--work", default=str(ROOT / "build"), help="temporary build directory")
    ap.add_argument("--clean", action="store_true", help="wipe the PyInstaller cache first")
    args = ap.parse_args()

    web = ROOT / "src" / "streamunzip" / "web"
    entry = ROOT / "packaging" / "entry.py"
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--onefile", "--console", "--noupx",
        "--name", args.name,
        "--distpath", args.dist,
        "--workpath", args.work,
        "--specpath", args.work,
        "--paths", str(ROOT / "src"),
        "--add-data", f"{web}{os.pathsep}streamunzip{os.sep}web",
        "--exclude-module", "tkinter",
        "--exclude-module", "unittest",
        "--exclude-module", "pydoc",
        "--exclude-module", "doctest",
        "--exclude-module", "test",
        "--exclude-module", "setuptools",
        "--exclude-module", "pip",
    ]
    if args.clean:
        cmd.append("--clean")
    cmd.append(str(entry))

    print(" ".join(cmd))
    return subprocess.call(cmd, cwd=str(ROOT))


if __name__ == "__main__":
    sys.exit(main())
