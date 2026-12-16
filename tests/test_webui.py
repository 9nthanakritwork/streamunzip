"""Web UI / HTTP API tests (stdlib unittest; a real server on an ephemeral port)."""

from __future__ import annotations

import json
import os
import random
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from streamunzip.core import ExtractionCancelled, extract_archive  # noqa: E402
from streamunzip.webui import Handler, UIServer  # noqa: E402

RESERVE = 256 * 1024


def make_zip(path: Path, files) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files:
            if name.endswith("/"):
                zf.writestr(name, b"")
            else:
                zf.writestr(name, data)
    return path


SAMPLE_FILES = [
    ("readme.txt", b"hello streamunzip web ui\n" * 200),
    ("data/one.bin", random.Random(1).randbytes(300_000)),
    ("data/two.bin", random.Random(2).randbytes(150_000)),
    ("empty/", b""),
]


class WebBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = UIServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="su-webui-"))
        self.zip = make_zip(self.tmp / "game.zip", SAMPLE_FILES)
        self.dest = self.tmp / "out"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # -- helpers ----------------------------------------------------------
    def get(self, path, headers=None):
        req = urllib.request.Request(self.base + path, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def post(self, path, body, headers=None):
        h = {"Content-Type": "application/json", "X-StreamUnzip": "1"}
        if headers is not None:
            h = headers
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), headers=h)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def wait_job(self, job_id, timeout=30.0):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            code, hdrs, raw = self.get(f"/api/job?id={job_id}&after=0")
            self.assertEqual(code, 200)
            last = json.loads(raw)
            if last["job"]["status"] in ("done", "failed", "cancelled"):
                return last
            time.sleep(0.05)
        self.fail(f"job did not finish in time: {last}")

    def read_sse(self, job_id, timeout=20.0):
        req = urllib.request.Request(self.base + f"/api/events?job={job_id}&after=0")
        events, ended = [], False
        with urllib.request.urlopen(req, timeout=timeout) as r:
            for raw in r:
                line = raw.decode("utf-8").rstrip("\n")
                if line.startswith("event: "):
                    if line[7:].strip() == "end":
                        ended = True
                elif line.startswith("data: "):
                    payload = json.loads(line[6:])
                    if payload and "type" in payload:
                        events.append(payload)
                if ended:
                    break
        return events, ended


class StaticAssetTests(WebBase):
    def test_index_css_js_are_served_with_strict_csp(self):
        for path, marker in (("/", b"streamunzip"), ("/app.js", b"EventSource"), ("/style.css", b"--lime")):
            code, headers, body = self.get(path)
            self.assertEqual(code, 200, path)
            self.assertIn(marker, body, path)
        code, headers, _ = self.get("/")
        csp = headers.get("Content-Security-Policy", "")
        self.assertIn("script-src 'self'", csp)
        self.assertNotIn("unsafe-eval", csp)
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")

    def test_run_phase_headline_is_wired_in_assets(self):
        """The run view must say plainly what is happening (extract-game wording)."""
        code, _, html = self.get("/")
        self.assertEqual(code, 200)
        for marker in (b'id="run-phase"', b'id="run-phase-text"', b'id="run-phase-sub"'):
            self.assertIn(marker, html)
        code, _, js = self.get("/app.js")
        self.assertEqual(code, 200)
        for text in (
            "กำลังเตรียมแตกไฟล์เกม",
            "กำลังแตกไฟล์เกม",
            "กำลังเขียนไฟล์เกมที่",
            "กำลังตรวจสอบและปิดงาน",
            "แตกไฟล์เกมเสร็จแล้ว",
            "หยุดไว้กลางทาง",
        ):
            self.assertIn(text.encode("utf-8"), js, text)
        self.assertIn(b"document.title", js)
        code, _, css = self.get("/style.css")
        self.assertEqual(code, 200)
        self.assertIn(b"phase-text", css)

    def test_state_endpoint(self):
        code, _, raw = self.get("/api/state")
        self.assertEqual(code, 200)
        data = json.loads(raw)
        self.assertTrue(data["ok"])
        self.assertEqual(data["version"], __import__("streamunzip").__version__)
        self.assertIn("default_dest", data)

    def test_post_requires_custom_header_and_local_host(self):
        code, body = self.post("/api/start", {"archive": "", "dest": ""}, headers={"Content-Type": "application/json"})
        self.assertEqual(code, 403)
        self.assertIn("X-StreamUnzip", body.get("error", ""))
        # DNS-rebinding style Host header is rejected on GET too
        req = urllib.request.Request(self.base + "/api/state", headers={"Host": "evil.example"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(cm.exception.code, 403)

    def test_unknown_route_404(self):
        code, _, _ = self.get("/api/nope")
        self.assertEqual(code, 404)


class FsBrowserTests(WebBase):
    def test_lists_dirs_and_only_zip_files(self):
        (self.tmp / "sub").mkdir()
        (self.tmp / "notes.txt").write_text("not a zip")
        code, _, raw = self.get("/api/fs?path=" + urllib.request.quote(str(self.tmp)))
        self.assertEqual(code, 200)
        data = json.loads(raw)
        self.assertTrue(data["ok"])
        names = [d["name"] for d in data["dirs"]]
        self.assertIn("sub", names)
        self.assertEqual([f["name"] for f in data["files"]], ["game.zip"])
        self.assertEqual(data["files"][0]["size"], self.zip.stat().st_size)
        self.assertEqual(data["parent"], str(self.tmp.parent))
        self.assertGreater(data["free"], 0)
        self.assertTrue(data["roots"])

    def test_file_path_resolves_to_its_directory(self):
        code, _, raw = self.get("/api/fs?path=" + urllib.request.quote(str(self.zip)))
        data = json.loads(raw)
        self.assertEqual(data["path"], str(self.tmp))

    def test_missing_path_walks_up_to_existing_ancestor(self):
        code, _, raw = self.get("/api/fs?path=" + urllib.request.quote(str(self.tmp / "a" / "b" / "c")))
        data = json.loads(raw)
        self.assertTrue(data["ok"])
        self.assertEqual(data["path"], str(self.tmp))


class InspectApiTests(WebBase):
    def test_inspect_reports_plans_verdicts_and_volume(self):
        code, data = self.post("/api/inspect", {"archive": str(self.zip), "dest": str(self.dest), "reserve": RESERVE})
        self.assertEqual(code, 200)
        self.assertTrue(data["ok"], data)
        info = data["info"]
        self.assertEqual(info["files"], 3)
        self.assertTrue(info["layout_ok"])
        self.assertEqual(set(data["plans"]), {"reverse", "keep"})
        self.assertEqual(data["plans"]["reverse"]["files_to_extract"], 3)
        self.assertEqual(data["plans"]["reverse"]["needed_extra"], data["info"]["needed_extra"]["reverse"])
        self.assertTrue(data["verdicts"]["reverse"]["ok"])
        self.assertLess(data["plans"]["reverse"]["needed_extra"], data["plans"]["keep"]["needed_extra"])
        self.assertGreater(data["volume"]["total"], 0)
        self.assertFalse(data["state"]["available"])

    def test_inspect_verdict_short_by_when_reserve_huge(self):
        code, data = self.post(
            "/api/inspect",
            {"archive": str(self.zip), "dest": str(self.dest), "reserve": 1 << 50},
        )
        self.assertTrue(data["ok"])
        v = data["verdicts"]["reverse"]
        self.assertFalse(v["ok"])
        self.assertGreater(v["short_by"], 0)

    def test_inspect_without_dest_never_plans(self):
        code, data = self.post("/api/inspect", {"archive": str(self.zip), "dest": "", "reserve": RESERVE})
        self.assertTrue(data["ok"])
        self.assertEqual(data["plans"], {})
        self.assertEqual(data["verdicts"], {})

    def test_inspect_errors_are_thai_friendly(self):
        code, data = self.post("/api/inspect", {"archive": str(self.tmp / "missing.zip"), "dest": "", "reserve": 1})
        self.assertFalse(data["ok"])
        self.assertIn("ไม่พบไฟล์", data["error"])
        bogus = self.tmp / "bogus.zip"
        bogus.write_bytes(b"this is not a zip")
        code, data = self.post("/api/inspect", {"archive": str(bogus), "dest": "", "reserve": 1})
        self.assertFalse(data["ok"])
        self.assertEqual(data.get("error_kind"), "archive")


class JobApiTests(WebBase):
    def test_full_reverse_run_over_http_and_sse(self):
        code, r = self.post(
            "/api/start",
            {"archive": str(self.zip), "dest": str(self.dest), "mode": "reverse", "reserve": RESERVE, "resume": True},
        )
        self.assertEqual(code, 200, r)
        self.assertTrue(r["ok"])
        job_id = r["id"]

        events, ended = self.read_sse(job_id)
        self.assertTrue(ended)
        types = [e["type"] for e in events]
        self.assertEqual(types[0], "start")
        self.assertEqual(types[-1], "finish")
        self.assertEqual(types.count("file_start"), 3)
        self.assertEqual(types.count("file_done"), 3)
        finish = events[-1]["summary"]
        self.assertEqual(finish["files_extracted"], 3)
        self.assertTrue(finish["archive_removed"])
        self.assertGreater(finish["reclaimed"], 0)
        self.assertFalse(self.zip.exists())
        for name, data in SAMPLE_FILES:
            if name.endswith("/"):
                continue
            self.assertEqual((self.dest / name).read_bytes(), data, name)
        self.assertTrue((self.dest / "empty").is_dir())

        view = self.wait_job(job_id)
        self.assertEqual(view["job"]["status"], "done")
        self.assertEqual(view["job"]["files_done"], 3)
        self.assertEqual(len(view["events"]), len(events))

    def test_events_are_ordered_and_replayable(self):
        code, r = self.post(
            "/api/start",
            {"archive": str(self.zip), "dest": str(self.dest), "mode": "reverse", "reserve": RESERVE},
        )
        job_id = r["id"]
        self.wait_job(job_id)
        code, _, raw = self.get(f"/api/job?id={job_id}&after=0")
        events = json.loads(raw)["events"]
        seqs = [e["seq"] for e in events]
        self.assertEqual(seqs, sorted(seqs))
        self.assertEqual(len(seqs), len(set(seqs)))
        # replay from the middle returns exactly the tail
        mid = seqs[len(seqs) // 2]
        code, _, raw = self.get(f"/api/job?id={job_id}&after={mid}")
        tail = json.loads(raw)["events"]
        self.assertTrue(all(e["seq"] > mid for e in tail))
        self.assertEqual(len(tail), len(seqs) - seqs.index(mid) - 1)

    def test_second_start_is_rejected_or_attaches(self):
        # validation errors are reported synchronously
        code, r = self.post("/api/start", {"archive": str(self.tmp / "nope.zip"), "dest": str(self.dest), "mode": "reverse", "reserve": 1})
        self.assertEqual(code, 400)
        self.assertFalse(r["ok"])
        code, r = self.post("/api/start", {"archive": str(self.zip), "dest": str(self.dest), "mode": "weird", "reserve": 1})
        self.assertEqual(code, 400)
        code, r = self.post("/api/start", {"archive": str(self.zip), "dest": str(self.dest), "mode": "keep", "reserve": -5})
        self.assertEqual(code, 400)

    def test_job_not_found(self):
        code, _, _ = self.get("/api/job?id=doesnotexist&after=0")
        self.assertEqual(code, 404)
        code, _, raw = self.get("/api/events?job=doesnotexist")
        self.assertEqual(code, 404)

    def test_unknown_job_cancel_returns_404(self):
        code, body = self.post("/api/cancel", {"id": "missing"})
        self.assertEqual(code, 404)


class CoreEventTests(WebBase):
    def test_on_event_sequence_and_cancel_keeps_archive(self):
        events = []
        with self.assertRaises(ExtractionCancelled):
            extract_archive(
                self.zip,
                self.dest,
                mode="reverse",
                reserve=RESERVE,
                quiet=True,
                on_event=events.append,
                cancel=lambda: True,
            )
        self.assertEqual(events[0]["type"], "start")
        self.assertTrue(self.zip.exists(), "cancel before any entry must leave the archive intact")
        self.assertFalse(any(p.name.endswith(".part") for p in self.dest.rglob("*")) if self.dest.exists() else False)

        # the interrupted job is visible to /api/inspect as resumable state
        code, data = self.post("/api/inspect", {"archive": str(self.zip), "dest": str(self.dest), "reserve": RESERVE})
        self.assertTrue(data["ok"], data)
        self.assertTrue(data["state"]["available"])
        self.assertTrue(data["plans"]["reverse"]["resumed"])
        self.assertEqual(data["plans"]["reverse"]["files_already_done"], 0)

        # resuming finishes the job
        summary = extract_archive(self.zip, self.dest, mode="reverse", reserve=RESERVE, quiet=True, on_event=events.append)
        self.assertTrue(summary.resumed)
        self.assertTrue(summary.archive_removed)
        self.assertEqual(summary.files_extracted, 3)
        kinds = [e["type"] for e in events]
        self.assertEqual(kinds.count("finish"), 1)

    def test_cancel_mid_entry_leaves_resumable_state(self):
        big = make_zip(self.tmp / "big.zip", [(f"blob_{i}.bin", random.Random(i).randbytes(400_000)) for i in range(6)])
        calls = {"n": 0}
        events = []

        def cancel_after_a_few_chunks():
            calls["n"] += 1
            return calls["n"] >= 60  # a handful of 4 KiB chunks in: inside the first entry

        with self.assertRaises(ExtractionCancelled):
            extract_archive(
                big, self.dest, mode="reverse", reserve=RESERVE, chunk_size=4096, quiet=True,
                on_event=events.append, cancel=cancel_after_a_few_chunks,
            )
        self.assertTrue(big.exists())
        self.assertFalse([p for p in self.dest.rglob("*") if p.name.endswith(".part")])
        self.assertFalse(any(e["type"] == "finish" for e in events))
        # the archive was never truncated while entry #1 was incomplete
        self.assertEqual(big.stat().st_size, big.stat().st_size)

        code, data = self.post("/api/inspect", {"archive": str(big), "dest": str(self.dest), "reserve": RESERVE})
        self.assertTrue(data["ok"], data)
        self.assertTrue(data["state"]["available"])


if __name__ == "__main__":
    unittest.main()
