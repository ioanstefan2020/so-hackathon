"""ntfy push channel and reply listener for phone/watch alerts (task I4.2)."""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import select
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

DEFAULT_SERVER = "https://ntfy.sh"
DEFAULT_TIMEOUT_S = 5.0
PUSH_CONFIG_ENV = "PITWALL_PUSH_CONFIG"

_SEVERITY_PRIORITY = {
    "info": "3",
    "warn": "4",
    "critical": "5",
}

_SEVERITY_TAGS = {
    "info": "white_check_mark",
    "warn": "warning",
    "critical": "rotating_light",
}

_HEADER_ASCII_SUBS = str.maketrans(
    {
        "\r": " ",
        "\n": " ",
        "…": "...",
        "→": "->",
        "←": "<-",
        "—": "-",
        "–": "-",
        "×": "x",
        "≈": "~",
        "’": "'",
        "‘": "'",
        "”": '"',
        "“": '"',
        "€": "EUR",
    }
)

logger = logging.getLogger("pitwall.channels.ntfy")


def generate_topic(prefix: str = "pitwall-") -> str:
    """Generate a random URL-safe topic with at least 20 characters."""
    return f"{prefix}{secrets.token_urlsafe(18)}"


def subscribe_url(topic: str, server: str = DEFAULT_SERVER) -> str:
    """Return the ntfy subscription URL for a topic."""
    return f"{server.rstrip('/')}/{topic.lstrip('/')}"


def default_push_config_path() -> Path:
    """Return the per-install push topic config path."""
    override = os.environ.get(PUSH_CONFIG_ENV)
    if override:
        return Path(override)
    return Path.home() / ".config" / "pitwall" / "push.json"


def load_or_create_topic(
    path: Path | None = None, *, reset: bool = False
) -> tuple[str, bool]:
    """Load the saved push topic, or generate and persist a new random topic."""
    cfg_path = Path(path) if path is not None else default_push_config_path()
    if not reset and cfg_path.is_file():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            topic = data.get("topic") if isinstance(data, dict) else None
            if isinstance(topic, str) and len(topic) >= 20:
                return (topic, False)
        except (OSError, ValueError):
            pass

    topic = generate_topic()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps({"topic": topic}) + "\n", encoding="utf-8")
    try:
        os.chmod(cfg_path, 0o600)
    except OSError:
        pass
    return (topic, True)


def _header_safe(value: str) -> str:
    translated = " ".join(value.translate(_HEADER_ASCII_SUBS).split())
    return translated.encode("latin-1", errors="replace").decode("latin-1")


_TOPIC_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _format_actions(actions: Any, reply_url: str, finding_id: str) -> str:
    clean_fid = finding_id.replace(",", "").replace(";", "").replace("\r", "").replace("\n", "").strip()
    clean_url = reply_url.replace(",", "").replace(";", "").replace("\r", "").replace("\n", "").strip()
    if not isinstance(actions, list) or not clean_fid or not clean_url:
        return ""
    parts: list[str] = []
    for item in actions[:3]:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").replace(",", " ").replace(";", " ").strip()
        act = str(item.get("action") or "").replace(",", "").replace(";", "").strip()
        if not label or not act:
            continue
        parts.append(
            f"http, {label}, {clean_url}, method=POST, body={act}:{clean_fid}"
        )
    return "; ".join(parts)


class NtfyChannel:
    """Push C3 messages to an ntfy server and stream action replies."""

    def __init__(
        self,
        topic: str,
        *,
        server: str = DEFAULT_SERVER,
        timeout: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        if not topic or not _TOPIC_RE.fullmatch(topic):
            raise ValueError("ntfy topic must be a non-empty single path segment ([A-Za-z0-9._-]+)")
        self.topic = topic
        self.server = server.rstrip("/")
        self.timeout = timeout

    @property
    def publish_url(self) -> str:
        return f"{self.server}/{self.topic}"

    @property
    def reply_topic(self) -> str:
        return f"{self.topic}-reply"

    @property
    def reply_url(self) -> str:
        return f"{self.server}/{self.reply_topic}"

    def send(self, msg: dict[str, Any]) -> bool:
        """Push one C3 message; never raises on network or HTTP failures."""
        severity = str(msg.get("severity") or "warn").lower()
        title = _header_safe(str(msg.get("title") or "Pitwall alert"))
        body = str(msg.get("body") or "")
        finding_id = str(msg.get("finding_id") or "")

        headers: dict[str, str] = {
            "Title": title,
            "Priority": _SEVERITY_PRIORITY.get(severity, "4"),
            "Tags": _SEVERITY_TAGS.get(severity, "warning"),
            "Content-Type": "text/plain; charset=utf-8",
        }
        actions_hdr = _format_actions(msg.get("actions"), self.reply_url, finding_id)
        if actions_hdr:
            headers["Actions"] = _header_safe(actions_hdr)

        req = urllib.request.Request(
            self.publish_url,
            data=body.encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                ok = 200 <= resp.status < 300
                if not ok:
                    logger.warning("ntfy push returned HTTP %s", resp.status)
                return ok
        except urllib.error.HTTPError as exc:
            logger.warning("ntfy push failed: %s", exc)
            exc.close()
            return False
        except (
            urllib.error.URLError,
            TimeoutError,
            OSError,
            ValueError,
        ) as exc:
            logger.warning("ntfy push failed: %s", exc)
            return False

    def listen_replies(
        self, *, stop_event: threading.Event | None = None
    ) -> Iterator[tuple[str, str]]:
        """Stream `<server>/<topic>-reply/json` and yield `(action, finding_id)` pairs."""
        stream_url = f"{self.reply_url}/json"
        req = urllib.request.Request(
            stream_url,
            headers={"Accept": "application/x-ndjson"},
            method="GET",
        )
        try:
            resp = urllib.request.urlopen(req, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            logger.warning("ntfy reply stream failed: %s", exc)
            exc.close()
            return
        except (
            urllib.error.URLError,
            TimeoutError,
            OSError,
            ValueError,
        ) as exc:
            logger.warning("ntfy reply stream failed: %s", exc)
            return

        with resp:
            raw = getattr(getattr(resp, "fp", None), "raw", None)
            sock = getattr(raw, "_sock", None)
            if sock is not None:
                sock.settimeout(None)
            try:
                while not (stop_event is not None and stop_event.is_set()):
                    if sock is not None:
                        peek_fn = getattr(resp.fp, "peek", None)
                        has_buf = bool(peek_fn(1)) if callable(peek_fn) else False
                        if not has_buf:
                            ready, _, _ = select.select([sock], [], [], 0.5)
                            if not ready:
                                continue
                    raw_line = resp.readline()
                    if not raw_line:
                        break
                    if stop_event is not None and stop_event.is_set():
                        break
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        logger.debug("skipping malformed JSON in ntfy reply stream")
                        continue
                    if not isinstance(event, dict) or event.get("event") != "message":
                        continue
                    payload = event.get("message")
                    if not isinstance(payload, str) or ":" not in payload:
                        continue
                    action, finding_id = payload.split(":", 1)
                    action = action.strip()
                    finding_id = finding_id.strip()
                    if action and finding_id:
                        yield (action, finding_id)
            except (OSError, TimeoutError, ValueError) as exc:
                logger.warning("ntfy reply stream ended: %s", exc)
