"""Unit tests for Pitwall projector status page & SSE server (task I4.3)."""

from __future__ import annotations

import http.client
import json
import unittest
from typing import Any


def _sample_c3_msg(
    *,
    finding_id: str = "cpu_contention:4242:1765300021000",
    severity: str = "warn",
    title: str = "Your price feed is 3 ms behind",
    body: str = "`backup-job` is sharing its CPU. Traders saw stale prices 4% of the time.",
) -> dict[str, Any]:
    return {
        "v": 1,
        "finding_id": finding_id,
        "audience": "trader",
        "title": title,
        "body": body,
        "actions": [
            {"label": "Fix it", "action": "apply"},
            {"label": "Why?", "action": "why"},
            {"label": "Snooze 1h", "action": "snooze"},
        ],
        "severity": severity,
    }


def _read_first_sse_event(conn: http.client.HTTPConnection) -> tuple[int, str, dict[str, Any]]:
    resp = conn.getresponse()
    ctype = resp.getheader("Content-Type", "")
    data_lines: list[str] = []
    while True:
        raw = resp.fp.readline()
        if not raw:
            break
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if line == "":
            if data_lines:
                break
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].strip())
    payload = json.loads("\n".join(data_lines))
    return resp.status, ctype, payload


class WebStatusPageTest(unittest.TestCase):
    def test_get_root_returns_200_and_html_with_root_element(self):
        from pitwall.web.server import StatusServer

        with StatusServer(port=0) as srv:
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=2.0)
            try:
                conn.request("GET", "/")
                resp = conn.getresponse()
                body = resp.read().decode("utf-8")
                self.assertEqual(resp.status, 200)
                self.assertIn("text/html", resp.getheader("Content-Type", ""))
                self.assertIn('id="app"', body)
                self.assertIn("<svg", body)
                self.assertNotIn("cdn.", body.lower())
            finally:
                conn.close()

    def test_get_events_streams_valid_json_state(self):
        from pitwall.web.server import StatusServer

        with StatusServer(port=0) as srv:
            srv.store.record_latency(1765300001000, 0.04, metric_label="msg p99 (ms)")
            srv.store.set_message(_sample_c3_msg(), why="runnable_delay_ms 310 ms vs 0.5 ms")

            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=2.0)
            try:
                conn.request("GET", "/events")
                status, ctype, state = _read_first_sse_event(conn)
                self.assertEqual(status, 200)
                self.assertIn("text/event-stream", ctype)
                self.assertEqual(state["status"], "slowing_down")
                self.assertEqual(state["status_label"], "Slowing down")
                self.assertEqual(state["message"]["finding_id"], "cpu_contention:4242:1765300021000")
                self.assertEqual(len(state["latency_ms"]), 1)
                self.assertAlmostEqual(state["latency_ms"][0]["value_ms"], 0.04)
            finally:
                conn.close()

    def test_post_action_accepts_current_finding_and_calls_callback(self):
        from pitwall.web.server import StatusServer

        calls: list[tuple[str, str]] = []
        with StatusServer(port=0, on_action=lambda act, fid: calls.append((act, fid))) as srv:
            srv.store.set_message(_sample_c3_msg(finding_id="f-123"))

            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=2.0)
            try:
                payload = json.dumps({"action": "apply", "finding_id": "f-123"}).encode("utf-8")
                conn.request(
                    "POST",
                    "/action",
                    body=payload,
                    headers={"Content-Type": "application/json"},
                )
                resp = conn.getresponse()
                resp_body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(resp.status, 202)
                self.assertTrue(resp_body.get("accepted"))
                self.assertEqual(calls, [("apply", "f-123")])
                self.assertEqual(srv.store.snapshot()["status"], "fixing")
            finally:
                conn.close()

    def test_post_action_unknown_action_returns_400(self):
        from pitwall.web.server import StatusServer

        calls: list[tuple[str, str]] = []
        with StatusServer(port=0, on_action=lambda act, fid: calls.append((act, fid))) as srv:
            srv.store.set_message(_sample_c3_msg(finding_id="f-123"))

            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=2.0)
            try:
                payload = json.dumps({"action": "reboot_host", "finding_id": "f-123"}).encode("utf-8")
                conn.request(
                    "POST",
                    "/action",
                    body=payload,
                    headers={"Content-Type": "application/json"},
                )
                resp = conn.getresponse()
                resp.read()
                self.assertEqual(resp.status, 400)
                self.assertEqual(calls, [])
            finally:
                conn.close()

    def test_post_action_stale_finding_id_returns_409(self):
        from pitwall.web.server import StatusServer

        calls: list[tuple[str, str]] = []
        with StatusServer(port=0, on_action=lambda act, fid: calls.append((act, fid))) as srv:
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=2.0)
            try:
                # No active finding yet -> 409
                p1 = json.dumps({"action": "apply", "finding_id": "old-id"}).encode("utf-8")
                conn.request("POST", "/action", body=p1, headers={"Content-Type": "application/json"})
                r1 = conn.getresponse()
                r1.read()
                self.assertEqual(r1.status, 409)

                # Different active finding -> 409
                srv.store.set_message(_sample_c3_msg(finding_id="current-id"))
                p2 = json.dumps({"action": "apply", "finding_id": "stale-id"}).encode("utf-8")
                conn.request("POST", "/action", body=p2, headers={"Content-Type": "application/json"})
                r2 = conn.getresponse()
                r2.read()
                self.assertEqual(r2.status, 409)
                self.assertEqual(calls, [])
            finally:
                conn.close()

    def test_static_path_traversal_returns_404(self):
        from pitwall.web.server import StatusServer

        with StatusServer(port=0) as srv:
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=2.0)
            try:
                for bad_path in ("/../../etc/passwd", "/../pitwall/cli.py", "/static/../../etc/passwd"):
                    conn.request("GET", bad_path)
                    resp = conn.getresponse()
                    body = resp.read().decode("utf-8", errors="replace")
                    self.assertEqual(resp.status, 404, f"Expected 404 for {bad_path}, got {resp.status}")
                    self.assertNotIn("root:", body)
            finally:
                conn.close()

    def test_latency_sparkline_trims_to_two_minute_window_and_fixed_state(self):
        from pitwall.web.server import StatusStore

        store = StatusStore()
        store.record_latency(1_000_000, 0.05)
        store.record_latency(1_060_000, 3.10)
        store.record_latency(1_150_000, 0.04)  # 150 s after first -> trims 1_000_000

        snap = store.snapshot()
        self.assertEqual(snap["status"], "all_clear")
        self.assertEqual(snap["status_label"], "All clear")
        self.assertEqual([p["ts_ms"] for p in snap["latency_ms"]], [1_060_000, 1_150_000])

        store.set_message(_sample_c3_msg(severity="info", title="Fixed. Latency is back to normal"))
        self.assertEqual(store.snapshot()["status"], "fixed")
        self.assertEqual(store.snapshot()["status_label"], "Fixed")


if __name__ == "__main__":
    unittest.main()
