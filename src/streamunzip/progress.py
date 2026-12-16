"""Tiny zero-dependency progress reporter (stderr, carriage-return refresh)."""

from __future__ import annotations

import shutil
import time

_UNITS = ("B", "KiB", "MiB", "GiB", "TiB", "PiB")


def fmt_bytes(n) -> str:
    if n is None:
        return "?"
    n = float(n)
    sign = "-" if n < 0 else ""
    n = abs(n)
    for unit in _UNITS:
        if n < 1024 or unit == _UNITS[-1]:
            if unit == "B":
                return f"{sign}{int(n)} B"
            return f"{sign}{n:.1f} {unit}"
        n /= 1024
    return f"{sign}{n:.1f} {_UNITS[-1]}"


def fmt_duration(seconds: float) -> str:
    if seconds is None or seconds != seconds or seconds < 0:
        return "?"
    s = int(seconds + 0.5)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m{s % 60:02d}s"
    return f"{s // 3600}h{(s % 3600) // 60:02d}m"


class Reporter:
    def __init__(
        self, total_bytes: int, stream, enabled: bool = True, tty=None, free_fn=None, on_event=None
    ):
        self.total = max(int(total_bytes), 1)
        self.done = 0
        self.stream = stream
        self.enabled = bool(enabled)
        self.tty = bool(getattr(stream, "isatty", lambda: False)()) if tty is None else bool(tty)
        self.free_fn = free_fn
        self.start = time.monotonic()
        self._last_render = 0.0
        self._current = ""
        self._live = False
        self._on_event = on_event
        self._last_event = 0.0

    # -- events ----------------------------------------------------------
    def set_file(self, name: str) -> None:
        self._current = name

    def add(self, n: int, *, force: bool = False) -> None:
        self.done += n
        now = time.monotonic()
        if self._on_event is not None and (force or now - self._last_event >= 0.1):
            self._last_event = now
            self._on_event(
                {
                    "type": "progress",
                    "done": self.done,
                    "total": self.total,
                    "free": self._free(),
                    "name": self._current,
                }
            )
        if not self.enabled or not self.tty:
            return
        now = time.monotonic()
        if force or now - self._last_render >= 0.2:
            self._render(now)

    def file_done(self, free_bytes=None) -> None:
        if not self.enabled:
            return
        if self.tty:
            self._render(time.monotonic())
            return
        # non-tty: one line per completed entry, no carriage returns
        elapsed = max(time.monotonic() - self.start, 1e-9)
        speed = self.done / elapsed
        line = (
            f"[{100.0 * min(self.done / self.total, 1.0):5.1f}%] "
            f"{fmt_bytes(self.done)} / {fmt_bytes(self.total)}  {fmt_bytes(speed)}/s"
        )
        if free_bytes is not None:
            line += f"  free {fmt_bytes(free_bytes)}"
        line += f"  {self._current}"
        self.stream.write(line + "\n")
        self.stream.flush()

    def finish(self) -> None:
        if self.enabled and self.tty and self._live:
            self.stream.write("\n")
            self.stream.flush()
        self._live = False

    # -- rendering -------------------------------------------------------
    def _free(self):
        if self.free_fn is None:
            return None
        try:
            return self.free_fn()
        except Exception:
            return None

    def _render(self, now: float) -> None:
        elapsed = max(now - self.start, 1e-9)
        speed = self.done / elapsed
        frac = min(self.done / self.total, 1.0)
        eta = (self.total - self.done) / speed if speed > 0 and self.done < self.total else 0.0
        free = self._free()
        line = f"[{frac * 100:5.1f}%] {fmt_bytes(self.done)} / {fmt_bytes(self.total)}  {fmt_bytes(speed)}/s  eta {fmt_duration(eta)}"
        if free is not None:
            line += f"  free {fmt_bytes(free)}"
        if self._current:
            line += f"  {self._current}"
        cols = shutil.get_terminal_size((100, 24)).columns
        if len(line) > cols - 1:
            line = line[: cols - 4] + "..."
        self.stream.write("\r" + line + "\x1b[K")
        self.stream.flush()
        self._last_render = now
        self._live = True
