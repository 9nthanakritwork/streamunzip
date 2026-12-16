"""Local web UI for streamunzip (stdlib only, bound to 127.0.0.1).

One page, one process: the browser talks to this server over localhost only.

    GET  /                     the single-page UI
    GET  /api/state            environment + recent jobs
    GET  /api/fs?path=...      server-side file browser (directories + .zip files)
    POST /api/inspect          read-only report for an archive/destination pair
    POST /api/start            start an extraction job
    GET  /api/events?job=&after=   Server-Sent Events: live progress
    GET  /api/job?id=&after=   JSON polling fallback for the same event stream
    POST /api/cancel           stop the running job after the current chunk
    POST /api/reveal           open a folder in the OS file manager
    POST /api/shutdown         quit the UI server (and the .exe)
"""

from __future__ import annotations

import json
import os
import stat as _stat
import string
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import __version__
from .core import (
    CHUNK_DEFAULT,
    ArchiveError,
    ExtractionCancelled,
    ExtractionError,
    IntegrityError,
    LayoutError,
    PathConflictError,
    StateError,
    UnsupportedMethodError,
    UnsafePathError,
    _prepare_job,
    extract_archive,
    inspect_archive,
)
from .diskguard import DEFAULT_RESERVE, DiskLowError, anchor_path, free_bytes, volume_space

WEB_DIR = Path(__file__).resolve().parent / "web"
TERMINAL = ("done", "failed", "cancelled")
MAX_EVENTS = 20000
MAX_BODY = 256 * 1024
MAX_RESERVE = 1 << 40  # 1 TiB sanity ceiling


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _expand(path: str) -> str:
    p = os.path.expanduser(str(path or "").strip())
    if not p:
        return ""
    # Windows users often paste quoted paths such as "C:\Games\a.zip"
    if len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'":
        p = p[1:-1]
    return os.path.abspath(p)


def _default_dest() -> str:
    return os.path.join(os.path.expanduser("~"), "streamunzip-out")


def _roots() -> list:
    home = os.path.expanduser("~")
    if os.name == "nt":
        out = [{"name": "Home", "path": home}]
        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            try:
                if os.path.exists(root):
                    out.append({"name": root, "path": root})
            except OSError:
                pass
        return out
    return [{"name": "Home", "path": home}, {"name": "/", "path": "/"}]


def _error_kind(exc: BaseException) -> str:
    if isinstance(exc, DiskLowError):
        return "disk"
    if isinstance(exc, IntegrityError):
        return "integrity"
    if isinstance(exc, StateError):
        return "state"
    if isinstance(
        exc, (UnsafePathError, PathConflictError, LayoutError, UnsupportedMethodError, ArchiveError)
    ):
        return "archive"
    if isinstance(exc, ExtractionError):
        return "extract"
    if isinstance(exc, OSError):
        return "io"
    return "unknown"


def _error_hint(kind: str) -> str:
    return {
        "disk": "พื้นที่ว่างไม่พอ — เพิ่มพื้นที่หรือลด Reserve แล้วกดเริ่มอีกครั้ง ไฟล์ที่ตรวจแล้วจะถูกข้าม",
        "integrity": "ไฟล์ใน archive ไม่ตรงกับที่บันทึกไว้ (CRC/ขนาด) — ไฟล์ที่เสียถูกทิ้งแล้ว และ archive ส่วนนั้นยังไม่ถูกลบ ลองโหมด Keep เพื่อกู้ไฟล์ที่เหลือ",
        "state": "ไฟล์สถานะของงานเดิมไม่สอดคล้อง — ใช้โหมด/ปลายทางเดิมเพื่อทำงานต่อ หรือล้างสถานะเพื่อเริ่มใหม่",
        "archive": "archive ไม่ผ่านการตรวจสอบ (path ไม่ปลอดภัย, ไฟล์ทับกัน, การบีบอัดไม่รองรับ หรือยังมีไฟล์ใช้งานค้างอยู่)",
        "extract": "การแตกไฟล์หยุดกลางทาง — รันอีกครั้งเพื่อทำงานต่อจากไฟล์ที่เสร็จแล้ว",
        "io": "อุปกรณ์หรือระบบไฟล์มีปัญหา — ตรวจพื้นที่ว่าง/สิทธิ์การเขียน แล้วลองอีกครั้ง",
        "unknown": "เกิดข้อผิดพลาดที่ไม่คาดคิด",
    }.get(kind, "")


# ---------------------------------------------------------------------------
# jobs
# ---------------------------------------------------------------------------
class Job:
    def __init__(self, params: dict):
        self.id = uuid.uuid4().hex[:12]
        self.params = params
        self.status = "running"
        self.seq = 0
        self.events: list = []
        self.cond = threading.Condition()
        self.cancel_event = threading.Event()
        self.started_at = time.time()
        self.finished_at = None
        self.snapshot = {
            "id": self.id,
            "status": "running",
            "archive": params.get("archive", ""),
            "dest": params.get("dest", ""),
            "mode": params.get("mode", "reverse"),
            "delete_source": bool(params.get("delete_source")),
            "reserve": params.get("reserve", DEFAULT_RESERVE),
            "resumed": False,
            "entries": 0,
            "files_total": 0,
            "files_done": 0,
            "bytes_written": 0,
            "total_bytes": 0,
            "current": "",
            "current_size": 0,
            "free": None,
            "free_start": None,
            "min_free": None,
            "reclaimed": 0,
            "archive_on_disk": None,
            "needed_extra": 0,
            "started_at": self.started_at,
            "finished_at": None,
            "error": None,
            "error_kind": None,
            "hint": None,
            "summary": None,
            "files_skipped": 0,
        }

    # -- events -----------------------------------------------------------
    def push(self, ev: dict) -> None:
        """Apply one engine event to the snapshot and wake SSE listeners."""
        with self.cond:
            self.seq += 1
            ev = dict(ev)
            ev["seq"] = self.seq
            ev["t"] = time.time()
            self._apply(ev)
            self.events.append(ev)
            if len(self.events) > MAX_EVENTS:
                del self.events[: len(self.events) - MAX_EVENTS]
            self.cond.notify_all()

    def _apply(self, ev: dict) -> None:
        s = self.snapshot
        kind = ev.get("type")
        if kind == "start":
            s.update(
                resumed=bool(ev.get("resumed")),
                entries=int(ev.get("entries", 0)),
                files_total=int(ev.get("files", 0)),
                files_done=int(ev.get("files_already_done", 0)),
                bytes_written=0,
                total_bytes=int(ev.get("bytes", 0)),
                needed_extra=int(ev.get("needed_extra", 0)),
                free=ev.get("free"),
                free_start=ev.get("free"),
                min_free=ev.get("free"),
                archive_on_disk=ev.get("archive_bytes_on_disk"),
                reserve=int(ev.get("reserve", s["reserve"])),
                files_skipped=int(ev.get("files_already_done", 0)),
                started_at=time.time(),
            )
        elif kind == "file_start":
            s["current"] = ev.get("name", "")
            s["current_size"] = ev.get("size", 0)
            if ev.get("free") is not None:
                s["free"] = ev["free"]
        elif kind == "progress":
            s["bytes_written"] = int(ev.get("done", 0))
            if ev.get("total"):
                s["total_bytes"] = int(ev["total"])
            if ev.get("free") is not None:
                s["free"] = ev["free"]
                s["min_free"] = ev["free"] if s["min_free"] is None else min(s["min_free"], ev["free"])
        elif kind == "file_done":
            s["files_done"] = int(ev.get("index", s["files_done"]))
            s["bytes_written"] = int(ev.get("done", s["bytes_written"]))
            s["current"] = ""
            s["current_size"] = 0
            if ev.get("free") is not None:
                s["free"] = ev["free"]
                s["min_free"] = ev["free"] if s["min_free"] is None else min(s["min_free"], ev["free"])
            if ev.get("reclaimed") is not None:
                s["reclaimed"] = int(ev["reclaimed"])
            if ev.get("archive_on_disk") is not None:
                s["archive_on_disk"] = int(ev["archive_on_disk"])
        elif kind == "finish":
            summary = ev.get("summary") or {}
            s["summary"] = summary
            s["status"] = "done"
            s["files_done"] = int(summary.get("files_extracted", 0)) + int(
                summary.get("files_skipped", 0)
            )
            s["bytes_written"] = int(summary.get("bytes_extracted", 0))
            s["files_skipped"] = int(summary.get("files_skipped", 0))
            s["reclaimed"] = int(summary.get("reclaimed", ev.get("reclaimed", s["reclaimed"])))
            if summary.get("min_free") is not None:
                s["min_free"] = summary["min_free"]
            if ev.get("archive_on_disk") is not None:
                s["archive_on_disk"] = int(ev["archive_on_disk"])
            s["current"] = ""
            s["finished_at"] = time.time()
            self.status = "done"
            self.finished_at = s["finished_at"]
        elif kind == "error":
            s["error"] = ev.get("message", "")
            s["error_kind"] = ev.get("kind", "unknown")
            s["hint"] = ev.get("hint", "")
            s["status"] = ev.get("status", "failed")
            s["finished_at"] = time.time()
            self.status = s["status"]
            self.finished_at = s["finished_at"]

    def fail(self, status: str, exc: BaseException) -> None:
        if self.status != "running":
            return
        kind = _error_kind(exc) if status == "failed" else "cancelled"
        ev = {
            "type": "error",
            "status": status,
            "kind": kind,
            "title": type(exc).__name__,
            "message": str(exc),
            "hint": _error_hint(kind) if status == "failed" else "งานถูกหยุดไว้ — กดเริ่มอีกครั้งเพื่อทำงานต่อจากไฟล์ที่เสร็จแล้ว",
        }
        if isinstance(exc, DiskLowError):
            ev.update(available=exc.available, required=exc.required, reserve=exc.reserve)
        self.push(ev)

    # -- reads ------------------------------------------------------------
    def view(self) -> dict:
        with self.cond:
            return dict(self.snapshot)

    def events_after(self, after: int) -> list:
        with self.cond:
            return [e for e in self.events if e["seq"] > after]


class JobManager:
    def __init__(self):
        self.lock = threading.Lock()
        self.jobs: dict = {}
        self.order: list = []

    def active(self):
        for jid in self.order:
            job = self.jobs[jid]
            if job.status == "running":
                return job
        return None

    def get(self, jid: str):
        return self.jobs.get(jid)

    def start(self, params: dict) -> Job:
        with self.lock:
            if self.active() is not None:
                raise RuntimeError("a job is already running")
            job = Job(params)
            self.jobs[job.id] = job
            self.order.insert(0, job.id)

            def run():
                try:
                    extract_archive(
                        params["archive"],
                        params["dest"],
                        mode=params["mode"],
                        delete_source=bool(params.get("delete_source")),
                        reserve=int(params["reserve"]),
                        chunk_size=int(params.get("chunk_size", CHUNK_DEFAULT)),
                        resume=bool(params.get("resume", True)),
                        quiet=True,
                        stream=open(os.devnull, "w"),
                        on_event=job.push,
                        cancel=job.cancel_event.is_set,
                    )
                except ExtractionCancelled as exc:
                    job.fail("cancelled", exc)
                except Exception as exc:  # noqa: BLE001 - every failure becomes an event
                    job.fail("failed", exc)
                finally:
                    if job.status == "running":  # engine returned without a finish event
                        job.push(
                            {
                                "type": "error",
                                "status": "failed",
                                "kind": "unknown",
                                "message": "extraction stopped without a result",
                                "hint": _error_hint("unknown"),
                            }
                        )

            threading.Thread(target=run, name=f"extract-{job.id}", daemon=True).start()
            return job

    def list_views(self, limit: int = 30) -> list:
        return [self.jobs[j].view() for j in self.order[:limit]]


JOBS = JobManager()


# ---------------------------------------------------------------------------
# inspection / planning
# ---------------------------------------------------------------------------
def _state_info(archive: str) -> dict:
    from .core import StateStore

    store = StateStore(archive)
    out = {"available": False}
    meta = store.load_meta()
    if meta is not None:
        out = {
            "available": True,
            "mode": meta.get("mode"),
            "dest": meta.get("dest"),
            "files_done": len(store.load_done()),
            "archive_size_original": meta.get("archive_size"),
        }
    elif store.exists():
        out = {"available": True, "corrupt": True, "files_done": 0}
    return out


def _info_from_state(archive: str, dest: str) -> dict | None:
    """Rebuild the inspect report from a resume snapshot.

    A reverse job truncates the archive as it goes, so the central directory can
    already be gone while the job is only half done.  The state file written
    before the first destructive step still has every entry.
    """
    from .core import StateStore, estimate_extra
    from .diskguard import anchor_path
    from .zipindex import Entry, method_name

    store = StateStore(archive)
    meta = store.load_meta()
    if meta is None:
        return None
    try:
        entries = [Entry.from_dict(d) for d in meta.get("entries", [])]
        archive_size = int(meta.get("archive_size", 0))
    except (ArchiveError, TypeError, ValueError):
        return None
    files = [e for e in entries if not e.is_dir]
    methods: dict = {}
    for e in entries:
        key = method_name(e.method)
        methods[key] = methods.get(key, 0) + 1
    unsupported = sorted({e.name for e in files if e.method not in (0, 8)})
    largest = max(files, key=lambda e: e.usize, default=None)
    order = sorted(entries, key=lambda e: (e.hoff, e.data_start), reverse=True)
    done = set(store.load_done())
    remaining = [e for e in order if e.name not in done]
    layout_ok = bool(meta.get("layout_ok", False))
    cur_size = os.path.getsize(archive)
    reverse_reason = None
    if not layout_ok:
        reverse_reason = "the archive layout was not safe for reverse mode"
    elif unsupported:
        reverse_reason = "unsupported compression: " + ", ".join(unsupported[:3])
    info = {
        "archive": archive,
        "archive_size": archive_size,
        "files": len(files),
        "dirs": len(entries) - len(files),
        "uncompressed": sum(e.usize for e in files),
        "compressed": sum(e.csize for e in files),
        "largest": {"name": largest.name, "size": largest.usize} if largest else None,
        "methods": methods,
        "layout_ok": layout_ok,
        "layout_reason": None,
        "unsupported": unsupported[:20],
        "unsupported_count": len(unsupported),
        "needed_extra": {
            "keep": sum(e.usize for e in files),
            "reverse": estimate_extra("reverse", remaining, cur_size) if reverse_reason is None else None,
        },
        "free_archive_volume": free_bytes(Path(archive).parent),
        "free_dest_volume": None,
        "same_volume": None,
        "reverse_reason": reverse_reason,
        "from_state": True,
    }
    if dest:
        anchor = anchor_path(Path(dest))
        info["free_dest_volume"] = free_bytes(anchor)
        same = os.stat(anchor).st_dev == os.stat(archive).st_dev
        info["same_volume"] = same
        if not same:
            info["needed_extra"]["reverse"] = None
            info["reverse_reason"] = (
                "archive and destination are on different filesystems, "
                "so freeing archive bytes gives no space back to the destination"
            )
    return info


def _plan(archive: str, dest: str, mode: str) -> dict:
    try:
        job = _prepare_job(archive, dest, mode, resume=True)
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc), "error_kind": _error_kind(exc), "hint": _error_hint(_error_kind(exc))}
    return {
        "entries_to_extract": len(job.remaining),
        "files_to_extract": sum(1 for e in job.remaining if not e.is_dir),
        "bytes_to_extract": sum(0 if e.is_dir else e.usize for e in job.remaining),
        "needed_extra": job.extra,
        "resumed": job.state_resumed,
        "files_already_done": job.files_done_before,
        "archive_bytes_on_disk": job.cur_size,
    }


def _inspect(body: dict) -> dict:
    archive = _expand(body.get("archive", ""))
    dest = _expand(body.get("dest", ""))
    reserve = int(body.get("reserve", DEFAULT_RESERVE))
    reserve = max(0, min(reserve, MAX_RESERVE))
    if not archive:
        return {"ok": False, "error": "ยังไม่ได้เลือกไฟล์ .zip"}
    if not os.path.isfile(archive):
        return {"ok": False, "error": f"ไม่พบไฟล์: {archive}", "error_kind": "io"}
    try:
        info = inspect_archive(archive, dest or None)
    except Exception as exc:  # noqa: BLE001
        info = _info_from_state(archive, dest) if os.path.isfile(archive) else None
        if info is None:
            kind = _error_kind(exc)
            return {"ok": False, "error": str(exc), "error_kind": kind, "hint": _error_hint(kind)}

    free = info["free_dest_volume"] if info["free_dest_volume"] is not None else info["free_archive_volume"]
    vol_anchor = anchor_path(dest) if dest else str(Path(archive).parent)
    volume = None
    try:
        total, avail = volume_space(vol_anchor)
        volume = {"total": total, "free": avail, "used": max(0, total - avail)}
    except (OSError, AttributeError):
        volume = None
    plans = {}
    verdicts = {}
    if dest:
        for mode in ("reverse", "keep"):
            plan = _plan(archive, dest, mode)
            plans[mode] = plan
            if "error" in plan:
                verdicts[mode] = {"ok": False, "short_by": None, "unavailable": True}
            else:
                short = plan["needed_extra"] + reserve - free
                verdicts[mode] = {"ok": short <= 0, "short_by": max(0, short), "unavailable": False}
                plan["free_after"] = max(0, free - plan["needed_extra"]) if verdicts[mode]["ok"] else None
    return {
        "ok": True,
        "info": info,
        "plans": plans,
        "verdicts": verdicts,
        "reserve": reserve,
        "free": free,
        "volume": volume,
        "state": _state_info(archive),
        "dest": dest,
    }


def _fs_listing(path: str) -> dict:
    home = os.path.expanduser("~")
    raw = str(path or "").strip()
    p = os.path.abspath(os.path.expanduser(raw)) if raw else home
    if os.path.isfile(p):
        p = os.path.dirname(p)
    if not os.path.isdir(p):
        # walk up to the nearest existing directory
        cur = p
        while cur and not os.path.isdir(cur):
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
        if not cur or not os.path.isdir(cur):
            return {"ok": False, "error": f"ไม่พบโฟลเดอร์: {path}"}
        p = cur
    dirs, files = [], []
    try:
        with os.scandir(p) as it:
            for de in it:
                name = de.name
                if name.startswith("."):
                    continue
                try:
                    if de.is_dir(follow_symlinks=False):
                        dirs.append({"name": name, "path": de.path})
                    elif de.is_file() and name.lower().endswith(".zip"):
                        files.append({"name": name, "path": de.path, "size": de.stat().st_size})
                except OSError:
                    continue
    except OSError as exc:
        return {"ok": False, "error": f"อ่านโฟลเดอร์ไม่ได้: {exc}", "path": p}
    dirs.sort(key=lambda d: d["name"].casefold())
    files.sort(key=lambda d: d["name"].casefold())
    parent = os.path.dirname(p)
    try:
        free = free_bytes(p)
    except OSError:
        free = None
    return {
        "ok": True,
        "path": p,
        "parent": parent if parent != p else None,
        "sep": os.sep,
        "home": home,
        "free": free,
        "dirs": dirs,
        "files": files,
        "roots": _roots(),
    }


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = f"streamunzip/{__version__}"
    protocol_version = "HTTP/1.1"

    # -- plumbing ---------------------------------------------------------
    def log_message(self, fmt, *args):  # silence the default stderr access log
        pass

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0].strip("[]").lower()
        return host in ("127.0.0.1", "localhost", "::1")

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send(code, data, "application/json; charset=utf-8")

    def _read_body(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > MAX_BODY:
            return {}
        raw = self.rfile.read(n)
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}
        return obj if isinstance(obj, dict) else {}

    # -- GET --------------------------------------------------------------
    def do_GET(self):  # noqa: N802
        if not self._host_ok():
            self._json({"error": "forbidden host"}, 403)
            return
        url = urlparse(self.path)
        path = url.path
        q = parse_qs(url.query)
        one = lambda k, d="": (q.get(k) or [d])[0]  # noqa: E731
        if path in ("/", "/index.html"):
            self._serve_static("index.html", "text/html; charset=utf-8", csp=True)
        elif path == "/style.css":
            self._serve_static("style.css", "text/css; charset=utf-8")
        elif path == "/app.js":
            self._serve_static("app.js", "text/javascript; charset=utf-8")
        elif path == "/api/state":
            self._json(self._state())
        elif path == "/api/fs":
            self._json(_fs_listing(one("path", "")))
        elif path == "/api/job":
            self._api_job(one("id"), one("after", "0"))
        elif path == "/api/events":
            self._api_events(one("job"), one("after", "0"))
        elif path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
        else:
            self._json({"error": "not found"}, 404)

    def _serve_static(self, name: str, ctype: str, csp: bool = False) -> None:
        try:
            data = (WEB_DIR / name).read_bytes()
        except OSError:
            self._json({"error": f"UI asset missing (web/{name})"}, 500)
            return
        extra = {"X-Frame-Options": "DENY"}
        if csp:
            extra["Content-Security-Policy"] = (
                "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; "
                "img-src 'self' data:; connect-src 'self'; "
                "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
            )
        self._send(200, data, ctype, extra)

    def _state(self) -> dict:
        active = JOBS.active()
        return {
            "ok": True,
            "version": __version__,
            "platform": sys.platform,
            "frozen": bool(getattr(sys, "frozen", False)),
            "home": os.path.expanduser("~"),
            "default_dest": _default_dest(),
            "default_reserve": DEFAULT_RESERVE,
            "chunk_default": CHUNK_DEFAULT,
            "jobs": JOBS.list_views(),
            "active": active.id if active else None,
        }

    def _api_job(self, jid: str, after: str) -> None:
        job = JOBS.get(jid)
        if job is None:
            self._json({"error": "job not found"}, 404)
            return
        try:
            cursor = int(after)
        except ValueError:
            cursor = 0
        view = job.view()
        self._json({"ok": True, "job": view, "events": job.events_after(cursor)})

    def _api_events(self, jid: str, after: str) -> None:
        job = JOBS.get(jid)
        if job is None:
            self._json({"error": "job not found"}, 404)
            return
        try:
            cursor = int(after)
        except ValueError:
            cursor = 0
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        try:
            while True:
                with job.cond:
                    pending = [e for e in job.events if e["seq"] > cursor]
                    status = job.status
                    if not pending and status not in TERMINAL:
                        job.cond.wait(5.0)
                        pending = [e for e in job.events if e["seq"] > cursor]
                        status = job.status
                for ev in pending:
                    cursor = ev["seq"]
                    payload = json.dumps(ev, ensure_ascii=False, separators=(",", ":"))
                    self.wfile.write(f"id: {cursor}\ndata: {payload}\n\n".encode("utf-8"))
                if pending:
                    self.wfile.flush()
                    continue
                if status in TERMINAL:
                    self.wfile.write(
                        f'event: end\ndata: {{"status": "{status}"}}\n\n'.encode("utf-8")
                    )
                    self.wfile.flush()
                    break
                self.wfile.write(b": keep-alive\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    # -- POST -------------------------------------------------------------
    def do_POST(self):  # noqa: N802
        if not self._host_ok():
            self._json({"error": "forbidden host"}, 403)
            return
        if self.headers.get("X-StreamUnzip") != "1":
            self._json({"error": "missing X-StreamUnzip header"}, 403)
            return
        path = urlparse(self.path).path
        body = self._read_body()
        if path == "/api/inspect":
            self._json(_inspect(body))
        elif path == "/api/fs":
            self._json(_fs_listing(body.get("path", "")))
        elif path == "/api/start":
            self._api_start(body)
        elif path == "/api/cancel":
            job = JOBS.get(str(body.get("id", "")))
            if job is None:
                self._json({"ok": False, "error": "ไม่พบงาน"}, 404)
                return
            job.cancel_event.set()
            self._json({"ok": True})
        elif path == "/api/reveal":
            self._api_reveal(body)
        elif path == "/api/shutdown":
            self._json({"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
        else:
            self._json({"error": "not found"}, 404)

    def _api_start(self, body: dict) -> None:
        active = JOBS.active()
        if active is not None:
            self._json({"ok": False, "error": "มีงานกำลังทำงานอยู่", "active": active.id}, 409)
            return
        archive = _expand(body.get("archive", ""))
        dest = _expand(body.get("dest", ""))
        mode = body.get("mode", "reverse")
        if mode not in ("reverse", "keep"):
            self._json({"ok": False, "error": "โหมดไม่ถูกต้อง"}, 400)
            return
        if not archive or not os.path.isfile(archive):
            self._json({"ok": False, "error": f"ไม่พบไฟล์: {archive or '(ว่าง)'}"}, 400)
            return
        if not dest:
            self._json({"ok": False, "error": "ยังไม่ได้ระบุโฟลเดอร์ปลายทาง"}, 400)
            return
        try:
            reserve = int(body.get("reserve", DEFAULT_RESERVE))
            chunk = int(body.get("chunk_size", CHUNK_DEFAULT))
        except (TypeError, ValueError):
            self._json({"ok": False, "error": "ค่า reserve / chunk-size ไม่ถูกต้อง"}, 400)
            return
        if reserve < 0 or reserve > MAX_RESERVE:
            self._json({"ok": False, "error": "ค่า reserve อยู่นอกช่วงที่รองรับ"}, 400)
            return
        if chunk < 4096 or chunk > (64 << 20):
            self._json({"ok": False, "error": "chunk-size ต้องอยู่ระหว่าง 4K ถึง 64M"}, 400)
            return
        job = JOBS.start(
            {
                "archive": archive,
                "dest": dest,
                "mode": mode,
                "delete_source": bool(body.get("delete_source")) and mode == "keep",
                "reserve": reserve,
                "chunk_size": chunk,
                "resume": bool(body.get("resume", True)),
            }
        )
        self._json({"ok": True, "id": job.id, "job": job.view()})

    def _api_reveal(self, body: dict) -> None:
        raw = _expand(body.get("path", ""))
        if not raw:
            self._json({"ok": False, "error": "ไม่มีพาธ"}, 400)
            return
        target = raw
        while target and not os.path.exists(target):
            parent = os.path.dirname(target)
            if parent == target:
                break
            target = parent
        if not target or not os.path.exists(target):
            self._json({"ok": False, "error": "ไม่พบโฟลเดอร์"}, 404)
            return
        if os.path.isfile(target):
            target = os.path.dirname(target)
        try:
            if sys.platform == "win32":
                os.startfile(target)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                subprocess.Popen(["xdg-open", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as exc:  # noqa: BLE001
            self._json({"ok": False, "error": str(exc)})
            return
        self._json({"ok": True, "path": target})


class UIServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_server(host: str = "127.0.0.1", port: int = 8765, tries: int = 20) -> UIServer:
    last = None
    for i in range(tries):
        try:
            return UIServer((host, port + i), Handler)
        except OSError as exc:
            last = exc
    raise last  # type: ignore[misc]


def run_ui(port: int = 8765, open_browser: bool = True, host: str = "127.0.0.1") -> int:
    """Serve the UI until interrupted (Ctrl+C) or POST /api/shutdown."""
    try:
        server = make_server(host, int(port))
    except OSError as exc:
        print(f"error: cannot listen on {host}:{port}: {exc}", file=sys.stderr)
        return 1
    url = f"http://{host}:{server.server_address[1]}/"
    banner = f"streamunzip UI  ·  {url}"
    try:
        print(banner)
        print("เปิดหน้านี้ค้างไว้ได้เลย — ปิดแท็บหรือกด Ctrl+C เพื่อออก")
    except UnicodeEncodeError:
        # legacy Windows code pages (cp437/cp1252) cannot print Thai: stay ASCII
        print(banner)
        print("Keep this page open in your browser. Press Ctrl+C here to quit.")
    try:
        sys.stdout.flush()
    except (OSError, ValueError):
        pass
    if open_browser:
        threading.Timer(0.3, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\nbye")
    finally:
        server.server_close()
    return 0
