"""Disk-space guard.

Three ideas make this safe on a nearly full volume:

1. *Reserve.*  We never let free space drop below ``reserve`` bytes; hitting
   exactly zero is how a desktop becomes unusable (swap, logs, metadata need
   room too).

2. *Lag compensation.*  Some filesystems report free space lazily (delayed
   allocation / dirty page cache), so ``statvfs`` can still show bytes that our
   last writes have already consumed.  At every check we compare the observed
   drop in free space with the bytes we wrote since the previous check; the
   part that is not yet reflected ("lag") is subtracted from the figure we
   trust.  On filesystems that update immediately the lag is zero, so we do not
   double-count and huge single files still fit.

3. *fsync boundaries.*  After an entry is fsync'ed, its allocation is durable
   and visible, so the lag estimate is reset there.
"""

from __future__ import annotations

import os
import time

DEFAULT_RESERVE = 512 * 1024 * 1024


class DiskLowError(RuntimeError):
    def __init__(self, message, *, available=None, required=None, reserve=None):
        super().__init__(message)
        self.available = available
        self.required = required
        self.reserve = reserve


def volume_space(path) -> tuple:
    """Return ``(total_bytes, free_bytes)`` for the volume behind ``path``.

    ``os.statvfs`` only exists on POSIX; on Windows the same numbers come from
    ``GetDiskFreeSpaceExW`` (available = what a non-privileged user may use,
    i.e. what ``os.statvfs().f_bavail`` reports on Unix).
    """
    if os.name == "nt":  # pragma: no cover - exercised on Windows / Wine only
        import ctypes

        avail = ctypes.c_ulonglong(0)
        total = ctypes.c_ulonglong(0)
        free_total = ctypes.c_ulonglong(0)
        ok = ctypes.windll.kernel32.GetDiskFreeSpaceExW(
            ctypes.c_wchar_p(os.path.abspath(os.fspath(path))),
            ctypes.byref(avail),
            ctypes.byref(total),
            ctypes.byref(free_total),
        )
        if not ok:
            raise ctypes.WinError()
        return int(total.value), int(avail.value)
    st = os.statvfs(path)
    return int(st.f_blocks) * int(st.f_frsize), int(st.f_bavail) * int(st.f_frsize)


def free_bytes(path) -> int:
    """Free bytes available to this (non-root) user on the volume behind path."""
    return volume_space(path)[1]


def anchor_path(path) -> str:
    """Return ``path`` if it exists, else its nearest existing ancestor."""
    p = os.path.abspath(os.fspath(path))
    while not os.path.exists(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return p


class DiskGuard:
    def __init__(
        self,
        path,
        *,
        reserve: int = DEFAULT_RESERVE,
        check_bytes: int = 4 << 20,
        min_interval: float = 0.25,
        free_fn=None,
        time_fn=time.monotonic,
    ):
        self.path = anchor_path(path)
        self.reserve = int(reserve)
        self.check_bytes = max(1, int(check_bytes))
        self.min_interval = float(min_interval)
        self._free_fn = free_fn or (lambda: free_bytes(self.path))
        self._time_fn = time_fn
        self._unchecked = 0        # bytes written since the last check
        self._lag = 0              # bytes written but not yet visible in statvfs
        self._last_raw = None      # free-space reading at the last check
        self._last_check = float("-inf")
        self.min_free = None

    # -- observation -----------------------------------------------------
    def _raw_free(self) -> int:
        return int(self._free_fn())

    def available(self) -> int:
        """Free bytes we are willing to trust right now."""
        avail = self._raw_free() - self._lag - self._unchecked
        return avail if avail > 0 else 0

    def _observe(self, avail: int) -> None:
        if self.min_free is None or avail < self.min_free:
            self.min_free = avail

    # -- checks ----------------------------------------------------------
    def require(self, needed: int, *, what: str = "") -> None:
        """Raise DiskLowError unless ``needed`` bytes fit above the reserve."""
        avail = self.available()
        self._observe(avail)
        if avail < needed + self.reserve:
            where = f" while {what}" if what else ""
            raise DiskLowError(
                f"disk space too low{where}: need {needed} bytes + {self.reserve} reserve, "
                f"have {avail}; stopping",
                available=avail,
                required=needed,
                reserve=self.reserve,
            )

    def _measure(self) -> int:
        """Update lag estimate from a fresh statvfs reading; return trusted free."""
        raw = self._raw_free()
        delta = self._unchecked
        if self._last_raw is None:
            lag = 0
        else:
            drop = self._last_raw - raw
            lag = delta - drop if drop >= 0 else delta
            if lag < 0 or drop > delta + self.reserve + (64 << 20):
                # free space moved up, or something else freed a lot: nothing of
                # ours is unaccounted for
                lag = 0
        self._lag = lag
        self._last_raw = raw
        self._unchecked = 0
        self._last_check = self._time_fn()
        avail = raw - lag
        return avail if avail > 0 else 0

    def check(self) -> None:
        """Force a free-space check (do not wait for the byte/time threshold)."""
        avail = self._measure()
        self._observe(avail)
        if avail < self.reserve:
            raise DiskLowError(
                f"disk space too low: free {avail} < reserve {self.reserve}; stopping",
                available=avail,
                required=0,
                reserve=self.reserve,
            )

    # -- updates from the writer -----------------------------------------
    def account(self, n: int) -> None:
        """Record ``n`` bytes written; checks about every ``check_bytes``/``min_interval``."""
        if n <= 0:
            return
        self._unchecked += n
        now = self._time_fn()
        if self._unchecked >= self.check_bytes or (now - self._last_check) >= self.min_interval:
            self.check()

    def flushed(self) -> None:
        """Call after fsync(): the file's allocation is now durable and visible."""
        raw = self._raw_free()
        self._last_raw = raw
        self._lag = 0
        self._unchecked = 0
        self._last_check = self._time_fn()
