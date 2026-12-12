"""Unit tests for Pitwall channels: terminal cards + ntfy push/replies (task I4.2)."""

from __future__ import annotations

import getpass
import http.server
import json
import os
import re
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.helpers import ROOT


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def _display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _sample_c3_msg(
    *,
    severity: str = "warn",
    title: str = "Your price feed is 3 ms behind",
    body: str = "`backup-job` is sharing its CPU. Traders saw stale prices 4% of the time (about $1,260/hour).",
    actions: list[dict[str, str]] | None = None,
    finding_id: str = "cpu_contention:4242:1765300021000",
    audience: str = "trader",
) -> dict[str, Any]:
    if actions is None:
        actions = [
            {"label": "Fix it", "action": "apply"},
            {"label": "Why?", "action": "why"},
            {"label": "Snooze 1h", "action": "snooze"},
        ]
    return {
        "v": 1,
        "finding_id": finding_id,
        "audience": audience,
        "title": title,
        "body": body,
        "actions": actions,
        "severity": severity,
    }


class _RecordingServer:
    """In-thread fake ntfy server recording POSTs and streaming GET /json replies."""

    def __init__(self, *, status_code: int = 200, delay_s: float = 0.0, reply_lines: list[str] | None = None):
        self.requests: list[dict[str, Any]] = []
        self.status_code = status_code
        self.delay_s = delay_s
        self.reply_lines = list(reply_lines or [])
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length) if length > 0 else b""
                parent.requests.append(
                    {
                        "method": "POST",
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": raw_body.decode("utf-8", errors="replace"),
                    }
                )
                if parent.delay_s > 0:
                    time.sleep(parent.delay_s)
                self.send_response(parent.status_code)
                self.end_headers()
                if parent.status_code == 200:
                    self.wfile.write(b'{"id":"ok"}\n')

            def do_GET(self) -> None:
                parent.requests.append(
                    {
                        "method": "GET",
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                    }
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.end_headers()
                for line in parent.reply_lines:
                    self.wfile.write((line + "\n").encode("utf-8"))
                    self.wfile.flush()

            def log_message(self, format: str, *args: Any) -> None:
                return

        self.httpd = _ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> _RecordingServer:
        self.thread.start()
        return self

    def __exit__(self, *args: Any) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2.0)


class ChannelsTest(unittest.TestCase):
    def test_push_sends_url_headers_and_body(self):
        from pitwall.channels.ntfy import NtfyChannel

        msg = _sample_c3_msg(
            severity="warn",
            title="Your price feed is 3 ms behind…",
            body="backup-job is sharing its CPU. Traders saw stale prices 4% of the time.",
        )
        with _RecordingServer() as srv:
            ch = NtfyChannel("pitwall-testtopic123456", server=srv.url, timeout=2.0)
            ok = ch.send(msg)
            self.assertTrue(ok)

            crit_msg = _sample_c3_msg(severity="critical", title="Feed stalled 250 ms")
            self.assertTrue(ch.send(crit_msg))

        self.assertEqual(len(srv.requests), 2)
        req = srv.requests[0]
        self.assertEqual(req["path"], "/pitwall-testtopic123456")
        self.assertEqual(req["body"], msg["body"])
        self.assertIn("title", req["headers"])
        self.assertIn("3 ms behind", req["headers"]["title"])
        self.assertEqual(req["headers"].get("priority"), "4")
        self.assertTrue(req["headers"].get("tags"))

        actions_hdr = req["headers"].get("actions", "")
        reply_url = f"{srv.url}/pitwall-testtopic123456-reply"
        parts = [p.strip() for p in actions_hdr.split(";")]
        self.assertEqual(len(parts), 3)
        self.assertIn(f"http, Fix it, {reply_url}", parts[0])
        self.assertIn("method=POST", parts[0])
        self.assertIn("body=apply:cpu_contention:4242:1765300021000", parts[0])
        self.assertIn("body=why:cpu_contention:4242:1765300021000", parts[1])
        self.assertIn("body=snooze:cpu_contention:4242:1765300021000", parts[2])

        # Critical severity maps to priority 5
        self.assertEqual(srv.requests[1]["headers"].get("priority"), "5")

        # Privacy: no hostname, username, or repo path leaked in headers or body
        payload_blob = json.dumps(req)
        self.assertNotIn(str(ROOT), payload_blob)
        host = socket.gethostname()
        if len(host) >= 4:
            self.assertNotIn(host, payload_blob)
        user = getpass.getuser()
        if len(user) >= 4:
            self.assertNotIn(user, payload_blob)

    def test_listen_replies_yields_events_and_skips_malformed(self):
        from pitwall.channels.ntfy import NtfyChannel

        lines = [
            json.dumps({"id": "1", "time": 1, "event": "open", "topic": "t-reply"}),
            "",
            "not valid json {{{",
            json.dumps({"id": "2", "time": 2, "event": "keepalive", "topic": "t-reply"}),
            json.dumps({"id": "3", "time": 3, "event": "message", "message": "malformed_no_colon"}),
            json.dumps({"id": "4", "time": 4, "event": "message", "message": ":missing_action"}),
            json.dumps({"id": "5", "time": 5, "event": "message", "message": "apply:"}),
            json.dumps(
                {
                    "id": "6",
                    "time": 6,
                    "event": "message",
                    "message": "apply:cpu_contention:4242:1765300021000",
                }
            ),
            json.dumps(
                {
                    "id": "7",
                    "time": 7,
                    "event": "message",
                    "message": "undo:cpu_contention:4242:1765300021000",
                }
            ),
        ]
        with _RecordingServer(reply_lines=lines) as srv:
            ch = NtfyChannel("t", server=srv.url, timeout=2.0)
            got = list(ch.listen_replies())

        self.assertEqual(
            got,
            [
                ("apply", "cpu_contention:4242:1765300021000"),
                ("undo", "cpu_contention:4242:1765300021000"),
            ],
        )
        self.assertEqual(srv.requests[0]["path"], "/t-reply/json")

    def test_server_down_timeout_and_http_error_return_false_and_log(self):
        from pitwall.channels.ntfy import NtfyChannel

        msg = _sample_c3_msg()

        # Find an unused closed port
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        closed_port = sock.getsockname()[1]
        sock.close()

        down_ch = NtfyChannel("pitwall-down", server=f"http://127.0.0.1:{closed_port}", timeout=0.5)
        with self.assertLogs("pitwall.channels.ntfy", level="WARNING"):
            self.assertFalse(down_ch.send(msg))
        self.assertEqual(list(down_ch.listen_replies()), [])

        # Timeout
        with _RecordingServer(delay_s=0.5) as slow_srv:
            slow_ch = NtfyChannel("pitwall-slow", server=slow_srv.url, timeout=0.1)
            with self.assertLogs("pitwall.channels.ntfy", level="WARNING"):
                self.assertFalse(slow_ch.send(msg))

        # HTTP 500
        with _RecordingServer(status_code=500) as err_srv:
            err_ch = NtfyChannel("pitwall-err", server=err_srv.url, timeout=1.0)
            with self.assertLogs("pitwall.channels.ntfy", level="WARNING"):
                self.assertFalse(err_ch.send(msg))

    def test_terminal_card_snapshots_no_color_wrapping_and_unicode(self):
        from pitwall.channels.terminal import render_card

        warn_msg = _sample_c3_msg(severity="warn")
        crit_msg = _sample_c3_msg(
            severity="critical",
            title="Your price feed is 250 ms behind",
            body="`backup-job` is pinning CPU 3. Traders saw stale prices 18% of the time.",
        )
        fixed_msg = _sample_c3_msg(
            severity="info",
            title="Fixed. Latency is back to normal",
            body="Fixed. latency 3.10 ms -> 0.04 ms (78x faster). Undo anytime.",
            actions=[{"label": "Undo", "action": "undo"}],
        )

        with patch.dict(os.environ, {"NO_COLOR": "1"}):
            warn_card = render_card(warn_msg, width=64)
            crit_card = render_card(crit_msg, width=64)
            fixed_card = render_card(fixed_msg, width=64)

        for card in (warn_card, crit_card, fixed_card):
            self.assertNotIn("\x1b[", card)
            lines = card.splitlines()
            self.assertGreaterEqual(len(lines), 5)
            # Box borders align at the exact card width
            widths = {_display_width(line) for line in lines}
            self.assertEqual(widths, {64}, f"Misaligned card widths {widths}:\n{card}")

        self.assertIn("WARN", warn_card)
        self.assertIn("Your price feed is 3 ms behind", warn_card)
        self.assertIn("[Fix it]", warn_card)
        self.assertIn("[Why?]", warn_card)
        self.assertIn("[Snooze 1h]", warn_card)

        self.assertIn("CRITICAL", crit_card)
        self.assertIn("250 ms behind", crit_card)

        self.assertIn("INFO", fixed_card)
        self.assertIn("Fixed. Latency is back to normal", fixed_card)
        self.assertIn("[Undo]", fixed_card)

        # Color enabled differentiates severities with ANSI codes
        colored_warn = render_card(warn_msg, color=True, width=64)
        colored_crit = render_card(crit_msg, color=True, width=64)
        colored_fixed = render_card(fixed_msg, color=True, width=64)
        self.assertIn("\x1b[", colored_warn)
        self.assertIn("\x1b[", colored_crit)
        self.assertIn("\x1b[", colored_fixed)
        self.assertNotEqual(colored_warn.splitlines()[0], colored_crit.splitlines()[0])

        # Very long words wrap cleanly without overflowing box width
        long_word = "supercalifragilisticexpialidocious" * 3
        long_msg = _sample_c3_msg(body=f"Process {long_word} stalled.")
        long_card = render_card(long_msg, color=False, width=50)
        for line in long_card.splitlines():
            self.assertEqual(_display_width(line), 50, f"Overflow line: {line!r}")

        # Unicode text (symbols, currency, arrows, accented chars) aligns cleanly
        uni_msg = _sample_c3_msg(
            title="Feed latency 40 µs → 3.1 ms (café)",
            body="Cost ≈ €1,263/hour — delay 310 ms/s…",
        )
        uni_card = render_card(uni_msg, color=False, width=60)
        self.assertIn("40 µs → 3.1 ms (café)", uni_card)
        self.assertIn("€1,263/hour", uni_card)
        for line in uni_card.splitlines():
            self.assertEqual(_display_width(line), 60, f"Unicode misaligned: {line!r}")

    def test_topic_generator_produces_20_plus_random_url_safe_chars(self):
        from pitwall.channels.ntfy import generate_topic

        topics = [generate_topic() for _ in range(25)]
        self.assertEqual(len(set(topics)), 25)
        for t in topics:
            self.assertGreaterEqual(len(t), 20)
            self.assertRegex(t, r"^[A-Za-z0-9_-]+$")

    def test_cli_setup_push_prints_subscribe_url_and_persists_topic(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = Path(tmpdir) / "push.json"
            env = dict(os.environ, PITWALL_PUSH_CONFIG=str(cfg))
            p1 = subprocess.run(
                [sys.executable, "-m", "pitwall", "setup-push"],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p1.returncode, 0, p1.stderr)
            m1 = re.search(r"https://ntfy\.sh/(pitwall-[A-Za-z0-9_-]+)", p1.stdout)
            self.assertIsNotNone(m1, p1.stdout)
            assert m1 is not None
            topic1 = m1.group(1)
            self.assertGreaterEqual(len(topic1), 20)
            self.assertIn("smartwatch", p1.stdout.lower())

            # Second run reuses persisted topic
            p2 = subprocess.run(
                [sys.executable, "-m", "pitwall", "setup-push"],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p2.returncode, 0, p2.stderr)
            self.assertIn(topic1, p2.stdout)

            # --new rotates to a fresh topic
            p3 = subprocess.run(
                [sys.executable, "-m", "pitwall", "setup-push", "--new"],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p3.returncode, 0, p3.stderr)
            m3 = re.search(r"https://ntfy\.sh/(pitwall-[A-Za-z0-9_-]+)", p3.stdout)
            self.assertIsNotNone(m3, p3.stdout)
            assert m3 is not None
            self.assertNotEqual(m3.group(1), topic1)


if __name__ == "__main__":
    unittest.main()
