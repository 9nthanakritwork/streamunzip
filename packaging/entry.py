"""PyInstaller entry point: same CLI as ``python -m streamunzip``."""

import sys

from streamunzip.cli import main

if __name__ == "__main__":
    sys.exit(main())
