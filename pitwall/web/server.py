"""Stdlib HTTP + Server-Sent Events status server for the projector page (task I4.3)."""

from __future__ import annotations

import http.server
import json
import logging
import math
import socketserver
import threading
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

VALID_UI_ACTIONS = frozenset({"apply", "why", "snooze", "undo"})
LATENCY_WINDOW_MS = 120_000
MAX_SPARKLINE_POINTS = 240
MAX_ACTION_BODY_BYTES = 16_384

_INDEX_HTML_PATH = Path(__file__).with_name("index.html")
logger = logging.getLogger("pitwall.web")

ActionCallback = Callable[[str, str], Any]


class StatusStore:
    """Thread-safe projector state shared between engine updates and SSE clients."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._seq = 0
        self._status = "all_clear"
        self._status_label = "All clear"
        self._message: dict[str, Any] | None = None
        self._why = ""
        self._metric_label = "Latency"
        self._latency: deque[dict[str, Any]] = deque(maxlen=MAX_SPARKLINE_POINTS)

    def _bump(self) -> None:
        self._seq += 1
        self._cond.notify_all()

    def notify_all(self) -> None:
        """Wake waiting SSE listeners (e.g. during server shutdown)."""
        with self._cond:
            self._cond.notify_all()

    def record_latency(
        self, ts_ms: int, value_ms: float, *, metric_label: str | None = None
    ) -> None:
        """Append one latency sample and trim points older than 2 minutes."""
        val = float(value_ms)
        if not math.isfinite(val):
            return
        with self._cond:
            if metric_label:
                self._metric_label = metric_label
            self._latency.append({"ts_ms": int(ts_ms), "value_ms": val})
            cutoff = int(ts_ms) - LATENCY_WINDOW_MS
            while self._latency and self._latency[0]["ts_ms"] < cutoff:
                self._latency.popleft()
            self._bump()

    def set_message(self, msg: dict[str, Any], *, why: str = "") -> None:
        """Update the active C3 message and derive the headline status."""
        severity = str(msg.get("severity") or "warn").lower()
        title = str(msg.get("title") or "")
        with self._cond:
            self._message = dict(msg)
            self._why = why
            if severity == "info":
                if title.lower().startswith("fixed"):
                    self._status = "fixed"
                    self._status_label = "Fixed"
                else:
                    self._status = "all_clear"
                    self._status_label = "All clear"
            else:
                self._status = "slowing_down"
                self._status_label = "Slowing down"
            self._bump()

    def set_fixing(self) -> None:
        """Transition the headline status to Fixing… while keeping message context."""
        with self._cond:
            self._status = "fixing"
            self._status_label = "Fixing…"
            self._bump()

    def set_why(self, why: str) -> None:
        """Attach plain-language evidence text for the Why? button."""
        with self._cond:
            self._why = why
            self._bump()

    def clear(self) -> None:
        """Reset status back to All clear."""
        with self._cond:
            self._status = "all_clear"
            self._status_label = "All clear"
            self._message = None
            self._why = ""
            self._bump()

    def try_accept_action(self, action: str, finding_id: str) -> tuple[bool, str]:
        """Atomically validate and transition state for a UI action."""
        with self._cond:
            if self._message is None:
                return (False, "stale finding_id")
            current_id = str(self._message.get("finding_id") or "")
            if not current_id or finding_id != current_id:
                return (False, "stale finding_id")
            if action == "apply" and self._status == "fixing":
                return (False, "fix already in progress")
            actions = self._message.get("actions")
            if isinstance(actions, list):
                allowed = {
                    str(item.get("action") or "")
                    for item in actions
                    if isinstance(item, dict)
                }
                if action not in allowed:
                    return (False, "action not available")
            if action == "apply":
                self._status = "fixing"
                self._status_label = "Fixing…"
                self._bump()
            elif action == "snooze":
                self._status = "all_clear"
                self._status_label = "All clear"
                self._message = None
                self._why = ""
                self._bump()
            return (True, "")

    def current_finding_id(self) -> str | None:
        with self._lock:
            if self._message is None:
                return None
            fid = self._message.get("finding_id")
            return str(fid) if fid else None

    def snapshot(self) -> dict[str, Any]:
        """Return a JSON-serializable snapshot of the projector state."""
        with self._lock:
            return self._snapshot_locked()

    def _snapshot_locked(self) -> dict[str, Any]:
        return {
            "status": self._status,
            "status_label": self._status_label,
            "message": dict(self._message) if self._message is not None else None,
            "why": self._why,
            "metric_label": self._metric_label,
            "latency_ms": list(self._latency),
        }

    def current_with_seq(self) -> tuple[int, dict[str, Any]]:
        with self._lock:
            return self._seq, self._snapshot_locked()

    def wait_for_change(
        self,
        since_seq: int,
        *,
        timeout: float = 15.0,
        stop_event: threading.Event | None = None,
    ) -> tuple[int, dict[str, Any] | None]:
        with self._cond:
            if self._seq == since_seq and not (stop_event and stop_event.is_set()):
                self._cond.wait(timeout=timeout)
            if self._seq == since_seq:
                return self._seq, None
            return self._seq, self._snapshot_locked()


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class StatusServer:
    """Self-contained HTTP + SSE server for `pitwall watch --web PORT`."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 8080,
        on_action: ActionCallback | None = None,
        store: StatusStore | None = None,
    ) -> None:
        self.host = host
        self._requested_port = port
        self.on_action = on_action
        self.store = store if store is not None else StatusStore()
        self._stop_event = threading.Event()
        self._httpd: _ThreadedHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        if self._httpd is None:
            return self._requested_port
        return int(self._httpd.server_address[1])

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> StatusServer:
        if self._httpd is not None:
            return self
        self._stop_event.clear()
        html_bytes = _INDEX_HTML_PATH.read_bytes()
        server_ref = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _send_json(self, code: int, obj: dict[str, Any]) -> None:
                body = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                path = self.path.split("?", 1)[0]
                if path in ("/", "/index.html"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html_bytes)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(html_bytes)
                    return

                if path == "/state":
                    self._send_json(200, server_ref.store.snapshot())
                    return

                if path == "/events":
                    self.close_connection = True
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()

                    seq, snap = server_ref.store.current_with_seq()
                    try:
                        self.wfile.write(f"data: {json.dumps(snap)}\n\n".encode("utf-8"))
                        self.wfile.flush()
                        while not server_ref._stop_event.is_set():
                            seq, updated = server_ref.store.wait_for_change(
                                seq, timeout=15.0, stop_event=server_ref._stop_event
                            )
                            if server_ref._stop_event.is_set():
                                break
                            if updated is not None:
                                self.wfile.write(
                                    f"data: {json.dumps(updated)}\n\n".encode("utf-8")
                                )
                            else:
                                self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    return

                self._send_json(404, {"error": "not found"})

            def do_POST(self) -> None:
                path = self.path.split("?", 1)[0]
                if path != "/action":
                    self._send_json(404, {"error": "not found"})
                    return

                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._send_json(400, {"error": "invalid content-length"})
                    return
                if length <= 0 or length > MAX_ACTION_BODY_BYTES:
                    self._send_json(400, {"error": "invalid body size"})
                    return

                raw = self.rfile.read(length)
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    self._send_json(400, {"error": "invalid json"})
                    return

                if not isinstance(payload, dict):
                    self._send_json(400, {"error": "expected json object"})
                    return

                action = payload.get("action")
                finding_id = payload.get("finding_id")
                if not isinstance(action, str) or action not in VALID_UI_ACTIONS:
                    self._send_json(400, {"error": "unknown action"})
                    return
                if not isinstance(finding_id, str) or not finding_id:
                    self._send_json(400, {"error": "missing finding_id"})
                    return

                accepted, err_reason = server_ref.store.try_accept_action(action, finding_id)
                if not accepted:
                    self._send_json(409, {"error": err_reason})
                    return

                if server_ref.on_action is not None:
                    try:
                        server_ref.on_action(action, finding_id)
                    except Exception as exc:  # noqa: BLE001 - edge callback must not crash HTTP thread
                        logger.warning("action callback failed: %s", exc)

                self._send_json(
                    202,
                    {"accepted": True, "action": action, "finding_id": finding_id},
                )

            def log_message(self, format: str, *args: Any) -> None:
                return

        self._httpd = _ThreadedHTTPServer((self.host, self._requested_port), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop_event.set()
        self.store.notify_all()
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def __enter__(self) -> StatusServer:
        return self.start()

    def __exit__(self, *args: Any) -> None:
        self.stop()
