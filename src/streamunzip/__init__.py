"""streamunzip — extract huge zip archives on a tight disk.

Public API:
    extract_archive(archive, dest, **options) -> Summary
    inspect_archive(archive, dest=None) -> dict
"""

from .core import (
    CHUNK_DEFAULT,
    ExtractionError,
    IntegrityError,
    StateError,
    Summary,
    extract_archive,
    inspect_archive,
    plan_job,
)
from .diskguard import DEFAULT_RESERVE, DiskGuard, DiskLowError, free_bytes
from .zipindex import (
    ArchiveError,
    Entry,
    LayoutError,
    PathConflictError,
    UnsupportedMethodError,
    UnsafePathError,
    build_index,
)

__version__ = "0.3.0"

__all__ = [
    "__version__",
    "CHUNK_DEFAULT",
    "DEFAULT_RESERVE",
    "ArchiveError",
    "DiskGuard",
    "DiskLowError",
    "Entry",
    "ExtractionError",
    "IntegrityError",
    "LayoutError",
    "PathConflictError",
    "StateError",
    "Summary",
    "UnsupportedMethodError",
    "UnsafePathError",
    "build_index",
    "extract_archive",
    "free_bytes",
    "inspect_archive",
    "plan_job",
]
