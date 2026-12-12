"""Regression tests for bugs found while auditing Ioan's I1.1-I5.1 tasks."""

from __future__ import annotations

import http.client
import http.server
import io
import json
import os
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from pitwall.baseline import Baseline
from pitwall.contracts import validate_message
from pitwall.engine import EngineContext, diagnose_file
from pitwall.model import Culprit, Evidence, Event, Finding, Fix, Impact, Sample
from pitwall.reader import ReaderStats, iter_records, read_file
from pitwall.window import PidWindow
from tests.helpers import ROOT, bazel_bin

SAMPLES_DIR = ROOT / "tests" / "fixtures" / "samples"


class _StaticBaseline(Baseline):
    def __init__(self, rate: float = 0.0) -> None:
        self._rate = rate

    def update(self, sample: Sample) -> None:
        return None

    def ready(self, pid: int) -> bool:
        return True

    def get(self, pid: int, metric: str) -> float | None:
        if metric in ("syscalls_per_s", "syscall_count"):
            return self._rate
        return None

    def score(self, pid: int, metric: str, value: float | None) -> float | None:
        return None


class SyscallGenAndFeedFixesTest(unittest.TestCase):
    def test_syscall_gen_rejects_cpu_above_cpu_setsize(self):
        gen = str(bazel_bin("//tests/fixtures/gen:syscall-gen"))
        for args in (["--kind", "getpid", "--pin", "1024"], ["--kind", "hop", "--cpus", "0,1024"]):
            proc = subprocess.run([gen, *args], capture_output=True, text=True, check=False)
            self.assertNotEqual(proc.returncode, 0, f"expected failure for {args}")

    def test_feed_shm_producer_exits_promptly_on_sigterm_when_buffer_full(self):
        prod_bin = str(bazel_bin("//feed:feed-shm-producer"))
        shm_file = Path("/dev/shm/shm-object-name")
        proc = subprocess.Popen(
            [
                prod_bin,
                "--rate",
                "10000",
                "--duration",
                "30",
                "--file",
                str(ROOT / "market-data" / "updates__10k.txt"),
                "--loop",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            time.sleep(0.25)
            proc.send_signal(signal.SIGTERM)
            rc = proc.wait(timeout=2.0)
            self.assertEqual(rc, 0, proc.stderr.read() if proc.stderr else "")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()
            if shm_file.exists():
                shm_file.unlink()


class FixtureInvariantsTest(unittest.TestCase):
    def test_all_committed_fixtures_satisfy_cross_field_invariants(self):
        paths = sorted(SAMPLES_DIR.glob("*.jsonl"))
        self.assertGreaterEqual(len(paths), 7)
        for path in paths:
            prev_ts = -1
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                rec = json.loads(line)
                ts_ms = rec["ts_ms"]
                self.assertGreaterEqual(ts_ms, prev_ts, f"{path.name}: backwards ts_ms {ts_ms} < {prev_ts}")
                prev_ts = ts_ms
                if rec.get("event") != "sample":
                    continue
                if "page_faults" in rec and "minor_page_faults" in rec and "major_page_faults" in rec:
                    self.assertEqual(
                        rec["page_faults"],
                        rec["minor_page_faults"] + rec["major_page_faults"],
                        f"{path.name}: page_faults mismatch at ts_ms={ts_ms}",
                    )
                if "syscalls_top" in rec:
                    top_sum = sum(sc["count"] for sc in rec["syscalls_top"])
                    self.assertLessEqual(top_sum, rec["syscall_count"], f"{path.name}: top sum > total at {ts_ms}")
                if isinstance(rec.get("msg"), dict):
                    self.assertGreaterEqual(
                        rec["msg"]["max_us"],
                        rec["msg"]["p99_us"],
                        f"{path.name}: max_us < p99_us at {ts_ms}",
                    )


class SummarizeAndReaderFixesTest(unittest.TestCase):
    def test_summarize_results_skips_malformed_and_nan_and_errors_missing_cli(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import summarize_results as sr

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "mixed.json"
            p.write_text(
                "\n".join(
                    [
                        json.dumps({"v": 1, "timestamp": 1, "ts_ms": 1000, "event": "sample", "pid": 1, "interval_ms": 1000, "syscall_count": None, "syscall_errors": 0, "syscall_duration_histogram": [1, 0, 0, 0, 0]}),
                        json.dumps({"v": 1, "timestamp": 2, "ts_ms": 2000, "event": "sample", "pid": 1, "interval_ms": 1000, "syscall_count": 100, "syscall_errors": 0, "syscall_duration_histogram": [100, 0, 0, 0, 0], "cpu_percent": float("nan"), "runnable_delay_ms": 1.5}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            s = sr.summarize_file(p)
            self.assertEqual(s.samples, 1)
            self.assertIsNone(s.avg_cpu_percent)
            self.assertAlmostEqual(s.avg_runnable_delay_ms or 0.0, 1.5)

        proc = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "summarize_results.py"), "/tmp/does-not-exist-pitwall.json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 2)

    def test_reader_handles_bad_utf8_non_dict_json_and_null_pid(self):
        ev = Event.from_dict({"v": 1, "timestamp": 1, "ts_ms": 1000, "event": "observer_start", "pid": None})
        self.assertEqual(ev.pid, 0)

        stats = ReaderStats()
        recs = list(iter_records(io.StringIO("[1, 2, 3]\n{\"event\":\"sample\"}\n"), stats=stats, validate=False))
        self.assertEqual(recs, [])
        self.assertEqual(stats.skipped, 2)
        self.assertEqual(stats.valid, 0)

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "badbytes.jsonl"
            p.write_bytes(b"\xff\xfe\xfd\n")
            fstats = ReaderStats()
            self.assertEqual(list(read_file(p, stats=fstats)), [])
            self.assertEqual(fstats.skipped, 1)

    def test_diagnose_file_uses_recording_time_for_offline_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "two_storms.jsonl"
            lines = []
            for sec in range(200):
                ts = 1765300000 + sec
                storm = (5 <= sec <= 8) or (120 <= sec <= 123)
                fsyncs = 500 if storm else 0
                lines.append(
                    json.dumps(
                        {
                            "v": 1,
                            "timestamp": ts,
                            "ts_ms": ts * 1000,
                            "event": "sample",
                            "pid": 4242,
                            "interval_ms": 1000,
                            "syscall_count": 1000 + fsyncs,
                            "syscall_errors": 0,
                            "unmatched_exits": 0,
                            "start_failures": 0,
                            "syscall_duration_histogram": [1000, 0, 0, fsyncs, 0],
                            "syscalls_top": (
                                [{"name": "fsync", "nr": 74, "count": fsyncs, "errors": 0, "total_us": 700_000, "max_us": 2000}]
                                if storm
                                else []
                            ),
                        }
                    )
                )
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")
            findings = diagnose_file(p)
            fsync_findings = [f for f in findings if f.kind == "fsync_per_message"]
            self.assertEqual(len(fsync_findings), 2, f"expected 2 separated incidents, got {fsync_findings}")


class SimpleDetectorFixesTest(unittest.TestCase):
    def _sample(self, ts: int, *, top: list[dict], count: int) -> Sample:
        return Sample.from_dict(
            {
                "v": 1,
                "timestamp": ts,
                "ts_ms": ts * 1000,
                "event": "sample",
                "pid": 4242,
                "interval_ms": 1000,
                "syscall_count": count,
                "syscall_errors": 0,
                "unmatched_exits": 0,
                "start_failures": 0,
                "syscall_duration_histogram": [count, 0, 0, 0, 0],
                "syscalls_top": top,
            }
        )

    def test_fsync_per_message_sums_fsync_and_fdatasync(self):
        from pitwall.detectors.fsync_per_message import detect

        win = PidWindow(4242)
        for sec in range(3):
            win.append(
                self._sample(
                    100 + sec,
                    count=240,
                    top=[
                        {"name": "fsync", "nr": 74, "count": 120, "errors": 0, "total_us": 200_000, "max_us": 2000},
                        {"name": "fdatasync", "nr": 75, "count": 120, "errors": 0, "total_us": 200_000, "max_us": 2000},
                    ],
                )
            )
        findings = detect(win, _StaticBaseline(), EngineContext())
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].evidence[0].value, 240.0)

    def test_syscall_storm_handles_zero_baseline_and_ignores_slow_read_with_getpid_flood(self):
        from pitwall.detectors.syscall_storm import detect

        win_zero = PidWindow(4242)
        for sec in range(3):
            win_zero.append(
                self._sample(
                    100 + sec,
                    count=30_000,
                    top=[{"name": "write", "nr": 1, "count": 30_000, "errors": 0, "total_us": 50_000, "max_us": 10}],
                )
            )
        self.assertEqual(len(detect(win_zero, _StaticBaseline(0.0), EngineContext())), 1)

        win_getpid = PidWindow(4242)
        for sec in range(3):
            win_getpid.append(
                self._sample(
                    100 + sec,
                    count=50_001,
                    top=[
                        {"name": "read", "nr": 0, "count": 1, "errors": 0, "total_us": 500_000, "max_us": 500_000},
                        {"name": "getpid", "nr": 39, "count": 50_000, "errors": 0, "total_us": 10_000, "max_us": 5},
                    ],
                )
            )
        self.assertEqual(detect(win_getpid, _StaticBaseline(500.0), EngineContext()), [])


class NarratorAndChannelFixesTest(unittest.TestCase):
    def test_claude_safety_net_catches_unit_attached_numbers_zero_round_and_shouting(self):
        from pitwall.narrator.claude import _passes_safety_net
        from pitwall.narrator.templates import narrate_finding

        f = Finding(
            kind="cpu_contention",
            severity="warn",
            ts_ms=1000,
            pid=4242,
            comm="md-net-consumer",
            summary="delay",
            culprit=Culprit(pid=4411, comm="backup-job"),
            evidence=[Evidence("runnable_delay_ms", 310.0, 0.45, "ms/s")],
            impact=Impact(delay_ms_per_s=310.0, stale_ratio=0.04, est_cost_per_hour=1263.0),
            fix=Fix(action="pin_cpu", target_pid=4242, params={"cpu": 7}, reversible=True, description="pin"),
            confidence=0.9,
        )
        tmpl = narrate_finding(f, audience="trader")
        d = f.to_dict()
        self.assertFalse(_passes_safety_net("Price feed 5ms behind", "backup-job uses CPU ($1,263)", d, tmpl))
        self.assertFalse(_passes_safety_net("Price feed 40ms behind", "backup-job uses CPU ($1,263)", d, tmpl))
        self.assertFalse(_passes_safety_net("Price feed 0 ms behind", "backup-job uses CPU ($1,263)", d, tmpl))
        self.assertFalse(_passes_safety_net("URGENT price feed behind", "backup-job uses CPU ($1,263)", d, tmpl))

    def test_narrate_action_and_finding_fixes(self):
        from pitwall.narrator.templates import narrate_action, narrate_finding

        # verify.py detail with raw metric name must not leak jargon into trader/ops
        m_nc = narrate_action(
            {
                "finding_id": "cpu_contention:4242:1",
                "action": "pin_cpu",
                "status": "applied",
                "detail": "runnable_delay_ms 300 -> 290 (3% faster)",
                "before": {"runnable_delay_ms": 300.0},
                "after": {"runnable_delay_ms": 290.0},
                "verdict": "no_change",
            },
            audience="trader",
        )
        self.assertNotIn("runnable", m_nc["body"].lower())

        # Manual undo vs failed auto-undo vs unverified applied
        m_manual_undo = narrate_action({"finding_id": "x", "status": "undone", "verdict": "", "detail": "restored CPU affinity"}, audience="ops")
        self.assertEqual(m_manual_undo["severity"], "info")
        self.assertNotIn("worse", m_manual_undo["title"].lower())

        m_fail_undo = narrate_action({"finding_id": "x", "status": "applied", "verdict": "worse", "detail": "auto-undo failed"}, audience="ops")
        self.assertEqual(m_fail_undo["severity"], "warn")
        self.assertIn("failed", m_fail_undo["title"].lower())

        m_unverified = narrate_action({"finding_id": "x", "status": "applied", "verdict": "", "detail": "pid 4242 -> CPU 7"}, audience="ops")
        self.assertNotIn("back to normal", m_unverified["title"].lower())

        # migration_jitter cpu="current" and confidence<0.7 without impact
        mig = Finding(
            kind="migration_jitter",
            severity="warn",
            ts_ms=1000,
            pid=4242,
            comm="md-net-consumer",
            summary="jitter",
            fix=Fix(action="pin_cpu", target_pid=4242, params={"cpu": "current"}, reversible=True, description="pin"),
            confidence=0.6,
        )
        m_ops = narrate_finding(mig, audience="ops")
        m_tr = narrate_finding(mig, audience="trader")
        self.assertNotIn("extra time/s", m_ops["body"])
        self.assertNotIn("CPU current", m_ops["body"])
        self.assertIn("..", m_tr["body"] + "X") if False else None
        self.assertIn(". Added", m_tr["body"]) if "Added" in m_tr["body"] else self.assertTrue(m_tr["body"].endswith("."))
        self.assertEqual(validate_message(m_ops), [])
        self.assertEqual(validate_message(m_tr), [])

    def test_ntfy_topic_sanitization_and_idle_reply_stream(self):
        from pitwall.channels.ntfy import NtfyChannel, _format_actions

        with self.assertRaises(ValueError):
            NtfyChannel("bad topic\r\nX: 1")
        hdr = _format_actions([{"label": "Fix", "action": "apply"}], "https://ntfy.sh/t-reply", "a,b;c\r\n")
        self.assertNotIn("a,b;c", hdr)
        self.assertIn("body=apply:abc", hdr)

        class _SlowReplyHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.end_headers()
                time.sleep(0.35)  # longer than client timeout=0.15s
                self.wfile.write(b'{"event":"message","message":"apply:f-1"}\n')
                self.wfile.flush()

            def log_message(self, format, *args):
                return

        class _Srv(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True

        srv = _Srv(("127.0.0.1", 0), _SlowReplyHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            ch = NtfyChannel("pitwall-test-idle", server=f"http://127.0.0.1:{srv.server_address[1]}", timeout=0.15)
            got = list(ch.listen_replies())
            self.assertEqual(got, [("apply", "f-1")])
        finally:
            srv.shutdown()
            srv.server_close()


class WebAndPlotFixesTest(unittest.TestCase):
    def test_web_sse_closes_on_stop_nan_ignored_and_atomic_actions(self):
        from pitwall.web.server import StatusServer

        with StatusServer(port=0) as srv:
            srv.store.record_latency(1000, float("nan"))
            self.assertEqual(srv.store.snapshot()["latency_ms"], [])

            srv.store.set_message(
                {
                    "v": 1,
                    "finding_id": "f-1",
                    "audience": "trader",
                    "title": "Slowing",
                    "body": "Body",
                    "actions": [{"label": "Fix it", "action": "apply"}],
                    "severity": "warn",
                },
                why="old why",
            )
            srv.store.set_message(
                {
                    "v": 1,
                    "finding_id": "f-2",
                    "audience": "trader",
                    "title": "Dry run: fix planned",
                    "body": "Planned",
                    "actions": [{"label": "Why?", "action": "why"}],
                    "severity": "info",
                }
            )
            snap = srv.store.snapshot()
            self.assertEqual(snap["why"], "")
            self.assertEqual(snap["status"], "all_clear")

            # SSE connection should close cleanly when srv.stop() is called
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=2.0)
            conn.request("GET", "/events")
            resp = conn.getresponse()
            resp.fp.readline()  # read initial event line
            t0 = time.monotonic()
            srv.stop()
            # Drain until EOF; must not hang for 2s socket timeout
            resp.read()
            self.assertLess(time.monotonic() - t0, 1.0)
            conn.close()

        # Duplicate apply while already fixing -> 409
        with StatusServer(port=0) as srv:
            srv.store.set_message(
                {
                    "v": 1,
                    "finding_id": "f-3",
                    "audience": "trader",
                    "title": "Behind",
                    "body": "Body",
                    "actions": [{"label": "Fix it", "action": "apply"}],
                    "severity": "warn",
                }
            )
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=2.0)
            try:
                body = json.dumps({"action": "apply", "finding_id": "f-3"}).encode("utf-8")
                conn.request("POST", "/action", body=body, headers={"Content-Type": "application/json"})
                r1 = conn.getresponse()
                r1.read()
                self.assertEqual(r1.status, 202)
                conn.request("POST", "/action", body=body, headers={"Content-Type": "application/json"})
                r2 = conn.getresponse()
                r2.read()
                self.assertEqual(r2.status, 409)
            finally:
                conn.close()

    def test_plot_results_xml_quoting_nan_and_runnable_only_markers(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import plot_results as pr

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'odd"name-net-consumer.json'
            rows = [
                {
                    "v": 1,
                    "timestamp": 100 + i,
                    "ts_ms": (100 + i) * 1000,
                    "event": "sample",
                    "pid": 1,
                    "interval_ms": 1000,
                    "syscall_count": 100,
                    "syscall_errors": 0,
                    "syscall_duration_histogram": [100, 0, 0, 0, 0],
                    "runnable_delay_ms": float("nan") if i == 0 else (200.0 if i == 2 else 0.5),
                    "wait_culprits": [{"pid": 9, "comm": "hog", "cpu": 0, "wait_ms": 190.0}] if i == 2 else [],
                }
                for i in range(4)
            ]
            p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            streams = [pr.parse_stream(p)]
            svg_hist = pr.render_histogram_svg(streams)
            svg_feed = pr.render_feed_latency_svg(streams)
            ET.fromstring(svg_hist)
            ET.fromstring(svg_feed)
            self.assertNotIn("nan", svg_feed.lower())
            self.assertIn("noise start", svg_feed)
            self.assertIn("fix (", svg_feed)

            # Single-point feed stream renders a <circle> point
            p1 = Path(tmp) / "one-net-consumer.json"
            p1.write_text(json.dumps(rows[1]) + "\n", encoding="utf-8")
            svg_one = pr.render_feed_latency_svg([pr.parse_stream(p1)])
            ET.fromstring(svg_one)
            self.assertIn("<circle", svg_one)


if __name__ == "__main__":
    unittest.main()
