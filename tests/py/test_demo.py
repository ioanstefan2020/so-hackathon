"""Unit tests for the one-command demo, interactive loop, and DEMO.md (task I5.3)."""

from __future__ import annotations

import http.client
import http.server
import json
import os
import signal
import socketserver
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from pitwall.contracts import validate_action, validate_finding, validate_message
from tests.helpers import ROOT

DEMO_SH = ROOT / "tools" / "demo.sh"
DEMO_MD = ROOT / "docs" / "DEMO.md"
NOISY_FIXTURE = ROOT / "tests" / "fixtures" / "samples" / "noisy-neighbor.jsonl"


def _child_pids(parent_pid: int) -> list[int]:
    """Return direct child PIDs of parent_pid by scanning /proc."""
    children: list[int] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == parent_pid:
            continue
        try:
            stat_text = (entry / "stat").read_text(encoding="utf-8", errors="replace")
            rparen = stat_text.rfind(")")
            if rparen < 0:
                continue
            fields = stat_text[rparen + 2 :].split()
            if len(fields) >= 2 and fields[0] != "Z" and int(fields[1]) == parent_pid:
                children.append(pid)
        except OSError:
            continue
    return children


def _process_group_pids(pgid: int) -> list[int]:
    """Return live non-zombie PIDs in process group pgid."""
    alive: list[int] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            stat_text = (entry / "stat").read_text(encoding="utf-8", errors="replace")
            rparen = stat_text.rfind(")")
            if rparen < 0:
                continue
            fields = stat_text[rparen + 2 :].split()
            if len(fields) >= 3 and fields[0] != "Z" and int(fields[2]) == pgid:
                alive.append(pid)
        except OSError:
            continue
    return alive


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


class _FakeNtfyServer:
    """In-thread fake ntfy server capturing POSTs and streaming reply actions."""

    def __init__(self, topic: str) -> None:
        self.topic = topic
        self.posts: list[dict[str, Any]] = []
        self._reply_cond = threading.Condition()
        self._queued_replies: list[str] = []
        self._closed = False
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else ""
                parent.posts.append(
                    {
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": body,
                    }
                )
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"id":"ok"}\n')

            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.end_headers()
                self.wfile.write(b'{"event":"open"}\n')
                self.wfile.flush()
                while not parent._closed:
                    with parent._reply_cond:
                        if not parent._queued_replies:
                            parent._reply_cond.wait(timeout=0.2)
                        items = list(parent._queued_replies)
                        parent._queued_replies.clear()
                    try:
                        for line in items:
                            self.wfile.write((line + "\n").encode("utf-8"))
                        self.wfile.flush()
                    except OSError:
                        break

            def log_message(self, format: str, *args: Any) -> None:
                return

        self.httpd = _ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def push_reply(self, action: str, finding_id: str) -> None:
        payload = json.dumps({"event": "message", "message": f"{action}:{finding_id}"})
        with self._reply_cond:
            self._queued_replies.append(payload)
            self._reply_cond.notify_all()

    def __enter__(self) -> _FakeNtfyServer:
        self.thread.start()
        return self

    def __exit__(self, *args: Any) -> None:
        self._closed = True
        with self._reply_cond:
            self._reply_cond.notify_all()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2.0)


class DemoTest(unittest.TestCase):
    def test_demo_sh_dry_run_prints_timeline_and_exits_0(self) -> None:
        self.assertTrue(DEMO_SH.is_file(), f"missing {DEMO_SH}")
        proc = subprocess.run(
            [str(DEMO_SH), "--dry-run"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = proc.stdout.lower()
        self.assertIn("noisy-neighbor", out)
        self.assertIn("20", out)
        self.assertIn("backup-job", out)
        self.assertIn("fix", out)
        self.assertIn("ctrl-c", out)

    def test_demo_sh_fixtures_auto_replays_and_improves_within_60s(self) -> None:
        self.assertTrue(DEMO_SH.is_file(), f"missing {DEMO_SH}")
        t0 = time.monotonic()
        proc = subprocess.run(
            [str(DEMO_SH), "--fixtures", "--auto", "--pace", "0.01"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        elapsed = time.monotonic() - t0
        self.assertEqual(proc.returncode, 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")
        self.assertLess(elapsed, 60.0)
        out = proc.stdout
        self.assertIn("Your price feed is", out)
        self.assertIn("backup-job", out)
        self.assertIn("Fixed. Latency is back to normal", out)
        self.assertIn("improved", out.lower())

    def test_demo_cli_fixtures_auto_json_validates_c2_c3_c4(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "pitwall",
                "demo",
                "--fixtures",
                "--auto",
                "--pace",
                "0.01",
                "--json",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["findings"], "expected at least one finding")
        self.assertTrue(data["actions"], "expected at least one action result")
        self.assertTrue(data["messages"], "expected at least one C3 message")

        for f in data["findings"]:
            self.assertEqual(validate_finding(f), [])
        for a in data["actions"]:
            self.assertEqual(validate_action(a), [])
            self.assertTrue(a["dry_run"], "fixtures mode must run fixer in dry-run")
        for m in data["messages"]:
            self.assertEqual(validate_message(m), [])

        last_action = data["actions"][-1]
        self.assertEqual(last_action["verdict"], "improved")
        last_msg = data["messages"][-1]
        self.assertEqual(last_msg["severity"], "info")
        self.assertIn("Fixed", last_msg["title"])

    def test_demo_fixtures_web_tap_apply_completes_verification(self) -> None:
        from pitwall.demo import DemoConfig, run_demo

        cfg = DemoConfig(
            fixtures=True,
            fixture_path=NOISY_FIXTURE,
            auto=False,
            pace_s=0.05,
            web_port=0,
            audience="trader",
        )
        result_box: list[Any] = []
        err_box: list[BaseException] = []
        ready_url: list[str] = []
        ready_ev = threading.Event()

        def on_web_ready(url: str) -> None:
            ready_url.append(url)
            ready_ev.set()

        def runner() -> None:
            try:
                result_box.append(run_demo(cfg, on_web_ready=on_web_ready))
            except BaseException as exc:  # noqa: BLE001
                err_box.append(exc)

        th = threading.Thread(target=runner, daemon=True)
        th.start()
        self.assertTrue(ready_ev.wait(timeout=5.0), "web server did not start")
        port = int(ready_url[0].rsplit(":", 1)[1])

        finding_id: str | None = None
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
            try:
                conn.request("GET", "/state")
                state = json.loads(conn.getresponse().read().decode("utf-8"))
            finally:
                conn.close()
            if state.get("status") == "slowing_down" and state.get("message"):
                finding_id = state["message"]["finding_id"]
                break
            time.sleep(0.05)

        self.assertIsNotNone(finding_id, "web status never reached slowing_down")
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
        try:
            payload = json.dumps({"action": "apply", "finding_id": finding_id}).encode("utf-8")
            conn.request(
                "POST",
                "/action",
                body=payload,
                headers={"Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            self.assertEqual(resp.status, 202)
        finally:
            conn.close()

        th.join(timeout=15.0)
        self.assertFalse(err_box, f"demo failed: {err_box}")
        self.assertEqual(len(result_box), 1)
        res = result_box[0]
        self.assertTrue(res.actions)
        self.assertEqual(res.actions[-1].verdict, "improved")

    def test_demo_fixtures_ntfy_reply_triggers_fix_and_pushes_verified(self) -> None:
        from pitwall.demo import DemoConfig, run_demo

        topic = "pitwall-test-demo-topic-123456"
        with _FakeNtfyServer(topic) as fake_ntfy:
            cfg = DemoConfig(
                fixtures=True,
                fixture_path=NOISY_FIXTURE,
                auto=False,
                pace_s=0.05,
                web_port=None,
                push_topic=topic,
                ntfy_server=fake_ntfy.url,
                audience="trader",
            )
            result_box: list[Any] = []
            th = threading.Thread(target=lambda: result_box.append(run_demo(cfg)), daemon=True)
            th.start()

            finding_id: str | None = None
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                alert_posts = [p for p in fake_ntfy.posts if p["path"] == f"/{topic}"]
                if alert_posts:
                    actions_hdr = alert_posts[0]["headers"].get("actions", "")
                    if "apply:" in actions_hdr:
                        finding_id = actions_hdr.split("apply:", 1)[1].split(";", 1)[0].strip()
                        break
                time.sleep(0.05)

            self.assertIsNotNone(finding_id, f"no ntfy alert posted: {fake_ntfy.posts}")
            assert finding_id is not None
            fake_ntfy.push_reply("apply", finding_id)

            th.join(timeout=15.0)
            self.assertEqual(len(result_box), 1)
            self.assertEqual(result_box[0].actions[-1].verdict, "improved")
            alert_posts = [p for p in fake_ntfy.posts if p["path"] == f"/{topic}"]
            self.assertGreaterEqual(len(alert_posts), 2)
            self.assertIn("Fixed", alert_posts[-1]["headers"].get("title", ""))

    def test_sigint_mid_demo_leaves_no_child_processes(self) -> None:
        proc = subprocess.Popen(
            [str(DEMO_SH), "--fixtures", "--auto", "--pace", "0.2"],
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        pgid = proc.pid
        try:
            time.sleep(0.6)
            self.assertIsNone(proc.poll(), "demo exited too early before SIGINT")
            proc.send_signal(signal.SIGINT)
            proc.communicate(timeout=5)
        finally:
            if proc.poll() is None:
                os.killpg(pgid, signal.SIGKILL)
                proc.wait(timeout=5)

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            leftover = _child_pids(pgid) + _process_group_pids(pgid)
            if not leftover:
                break
            time.sleep(0.05)
        leftover = _child_pids(pgid) + _process_group_pids(pgid)
        self.assertEqual(leftover, [], f"orphan processes left after SIGINT: {leftover}")

    def test_cleanup_undoes_applied_fixes_and_terminates_subprocesses(self) -> None:
        from pitwall.demo import DemoCleanup
        from pitwall.fixer import ActionResult

        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        undone: list[str] = []

        def fake_undo(token: str) -> ActionResult:
            undone.append(token)
            return ActionResult("fid", "pin_cpu", "undone", undo_token=token, detail="undone")

        cleaner = DemoCleanup(undo_fn=fake_undo)
        cleaner.register_process(child)
        cleaner.register_undo_token("pin_cpu:100:0-3")
        cleaner.register_undo_token("renice:200:0")
        cleaner.cleanup()

        self.assertIsNotNone(child.poll(), "child process was not terminated")
        self.assertEqual(undone, ["renice:200:0", "pin_cpu:100:0-3"])

    def test_bad_args_and_missing_fixture_exit_nonzero(self) -> None:
        bad_flag = subprocess.run(
            [str(DEMO_SH), "--not-a-real-flag"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertNotEqual(bad_flag.returncode, 0)

        missing_fix = subprocess.run(
            [str(DEMO_SH), "--fixtures", "--fixture", "/nonexistent/nope.jsonl"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(missing_fix.returncode, 2)

    def test_watch_auto_fix_flag_accepted_and_does_not_crash(self) -> None:
        sample_lines = NOISY_FIXTURE.read_text(encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, "-m", "pitwall", "watch", "--stdin", "--auto-fix", "--json"],
            cwd=ROOT,
            input=sample_lines,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["status"], "degraded")

    def test_docs_demo_md_has_run_of_show_checklist_and_plan_b(self) -> None:
        self.assertTrue(DEMO_MD.is_file(), f"missing {DEMO_MD}")
        text = DEMO_MD.read_text(encoding="utf-8").lower()
        self.assertIn("checklist", text)
        self.assertIn("plan b", text)
        self.assertIn("--auto", text)
        self.assertIn("wi-fi", text)

    def test_cpu_contention_attributes_culprit_when_slice_history_truncated(self) -> None:
        from pitwall.baseline import RobustBaseline
        from pitwall.detectors.cpu_contention import detect
        from pitwall.engine import EngineContext
        from pitwall.model import Sample
        from pitwall.reader import read_file
        from pitwall.window import PidWindow

        calm_samples = [
            r for r in read_file(ROOT / "tests" / "fixtures" / "samples" / "calm.jsonl") if isinstance(r, Sample)
        ]
        baseline = RobustBaseline()
        win = PidWindow(4242)
        for s in calm_samples[:40]:
            win.append(s)
            baseline.update(s)

        # Simulate long waits (>16 BPF slices) where wait_culprits captures only the tail (~40ms of 480ms),
        # but 100% of captured wait belongs to backup-job.
        base_dict = dict(calm_samples[0].raw)
        for i in range(3):
            row = dict(base_dict)
            row["timestamp"] = 1765300100 + i
            row["ts_ms"] = (1765300100 + i) * 1000
            row["runnable_delay_ms"] = 480.0
            row["off_cpu_runnable_ms"] = 480.0
            row["wait_culprits"] = [{"pid": 858448, "comm": "backup-job", "cpu": 15, "wait_ms": 40.0}]
            row["msg"] = {"count": 1000, "p50_us": 2000, "p99_us": 5000, "max_us": 8000, "stale_ratio": 0.5}
            s = Sample.from_dict(row)
            win.append(s)
            baseline.update(s)

        findings = detect(win, baseline, EngineContext())
        self.assertEqual(len(findings), 1)
        f = findings[0]
        self.assertIsNotNone(f.culprit)
        assert f.culprit is not None
        self.assertEqual(f.culprit.comm, "backup-job")
        self.assertEqual(f.fix.action, "pin_cpu")
        self.assertGreaterEqual(f.confidence, 0.7)


if __name__ == "__main__":
    unittest.main()
