"""Optional Anthropic Claude polish with strict number/culprit/length safety net (task I4.1)."""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

from pitwall.impact import fmt_money, fmt_ms
from pitwall.model import Finding
from pitwall.narrator.templates import MAX_BODY_LEN, MAX_TITLE_LEN

log = logging.getLogger("pitwall.narrator.claude")

DEFAULT_MODEL = "claude-opus-5-5"
BANNED_JARGON = ("syscall", "futex", "runnable", "tgid", "ebpf", "histogram", "sched", "page fault")

_NUM_RE = re.compile(r"(?<![A-Za-z0-9_])\d+(?:,\d{3})*(?:\.\d+)?")
_IDENT_RE = re.compile(r"`([^`]+)`|\*\*([^*]+)\*\*|\b([a-zA-Z0-9]+[-_][a-zA-Z0-9_-]+)\b")
_CAPS_RE = re.compile(r"\b[A-Z]{4,}\b")
_ALLOWED_CAPS = frozenset({
    "AAPL", "MSFT", "NVDA", "GOOG", "AMZN", "META", "TSLA",
    "EBPF", "JSON", "HTTP", "HTML", "UNIX", "FIFO", "WARN", "INFO",
})


def _as_dict(finding: Finding | dict[str, Any]) -> dict[str, Any]:
    if isinstance(finding, Finding):
        return finding.to_dict()
    return dict(finding)


def _normalize_nums(text: str) -> set[float]:
    out: set[float] = set()
    for raw in _NUM_RE.findall(text):
        try:
            out.add(float(raw.replace(",", "")))
        except ValueError:
            continue
    return out


def _collect_finding_numbers(d: dict[str, Any]) -> set[float]:
    nums: set[float] = set()
    for key in ("pid",):
        if isinstance(d.get(key), (int, float)) and not isinstance(d.get(key), bool):
            nums.add(float(d[key]))
    culprit = d.get("culprit")
    if isinstance(culprit, dict) and isinstance(culprit.get("pid"), (int, float)):
        nums.add(float(culprit["pid"]))
    for ev in d.get("evidence") or []:
        if isinstance(ev, dict):
            for k in ("value", "baseline"):
                v = ev.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    nums.add(float(v))
    fix = d.get("fix")
    if isinstance(fix, dict) and isinstance(fix.get("params"), dict):
        for v in fix["params"].values():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                nums.add(float(v))
    imp = d.get("impact")
    if isinstance(imp, dict):
        for k in ("delay_ms_per_s", "stale_ratio", "est_cost_per_hour"):
            v = imp.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                nums.add(float(v))
        if isinstance(imp.get("stale_ratio"), (int, float)):
            sr = float(imp["stale_ratio"])
            nums.add(round(sr * 100, 1))
            nums.add(float(round(sr * 100)))
    return nums


def _allowed_numbers(d: dict[str, Any], template_msg: dict[str, Any]) -> set[float]:
    allowed = _collect_finding_numbers(d)
    allowed |= _normalize_nums(str(template_msg.get("title", "")))
    allowed |= _normalize_nums(str(template_msg.get("body", "")))

    # Include rounded/formatted forms of raw numbers so e.g. 0.0412 -> 0.04 or 1263.4 -> 1263 passes.
    extras: set[float] = set()
    for n in list(allowed):
        for rounded in (float(round(n)), round(n, 1), round(n, 2)):
            if rounded != 0.0 or n == 0.0:
                extras.add(rounded)
    imp = d.get("impact")
    if isinstance(imp, dict):
        if isinstance(imp.get("delay_ms_per_s"), (int, float)):
            extras |= _normalize_nums(fmt_ms(float(imp["delay_ms_per_s"])))
        if isinstance(imp.get("est_cost_per_hour"), (int, float)):
            extras |= _normalize_nums(fmt_money(float(imp["est_cost_per_hour"]), str(imp.get("currency") or "USD")))
    return allowed | extras


def _allowed_names(d: dict[str, Any], template_msg: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for key in ("comm", "kind", "id"):
        val = d.get(key)
        if isinstance(val, str) and val:
            names.add(val.lower())
    culprit = d.get("culprit")
    if isinstance(culprit, dict) and isinstance(culprit.get("comm"), str):
        names.add(culprit["comm"].lower())
    fix = d.get("fix")
    if isinstance(fix, dict) and isinstance(fix.get("action"), str):
        names.add(fix["action"].lower())
    for text in (str(template_msg.get("title", "")), str(template_msg.get("body", ""))):
        for m in _IDENT_RE.finditer(text):
            tok = next((g for g in m.groups() if g), "")
            if tok:
                names.add(tok.lower())
    return names


def _parse_json_reply(raw: str) -> tuple[str, str] | None:
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3:
            text = "\n".join(lines[1:-1]).strip()
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict):
        return None
    title = obj.get("title")
    body = obj.get("body")
    if not isinstance(title, str) or not isinstance(body, str):
        return None
    title = " ".join(title.split())
    body = " ".join(body.split())
    if not title or not body:
        return None
    return (title, body)


def _passes_safety_net(
    title: str,
    body: str,
    d: dict[str, Any],
    template_msg: dict[str, Any],
) -> bool:
    if len(title) > MAX_TITLE_LEN or len(body) > MAX_BODY_LEN:
        return False
    if "!" in title or "!" in body:
        return False

    audience = str(template_msg.get("audience") or "trader")
    combined = f"{title} {body}"
    if audience in ("trader", "ops"):
        low = combined.lower()
        if any(word in low for word in BANNED_JARGON):
            return False

    allowed_nums = _allowed_numbers(d, template_msg)
    for num in _normalize_nums(combined):
        if not any(abs(num - ok) <= 1e-6 for ok in allowed_nums):
            return False

    allowed_ids = _allowed_names(d, template_msg)
    for m in _IDENT_RE.finditer(combined):
        tok = next((g for g in m.groups() if g), "")
        if tok and tok.lower() not in allowed_ids:
            return False

    for cap in _CAPS_RE.findall(combined):
        if cap not in _ALLOWED_CAPS and cap.lower() not in allowed_ids:
            return False

    return True


def rewrite_message(
    finding: Finding | dict[str, Any],
    template_msg: dict[str, Any],
    *,
    client: Any = None,
    model: str | None = None,
    api_key: str | None = None,
) -> dict[str, Any]:
    """Optionally polish template_msg via Claude; always falls back to template_msg on any issue."""
    if client is None:
        key = api_key if api_key is not None else os.environ.get("ANTHROPIC_API_KEY", "")
        if not key:
            log.debug("ANTHROPIC_API_KEY unset; using template message")
            return template_msg
        try:
            import anthropic  # type: ignore[import-not-found]
        except ImportError:
            log.debug("anthropic SDK not installed; using template message")
            return template_msg
        client = anthropic.Anthropic(api_key=key, timeout=5.0)

    chosen_model = model or os.environ.get("PITWALL_MODEL") or DEFAULT_MODEL
    d = _as_dict(finding)
    audience = str(template_msg.get("audience") or "trader")
    prompt = (
        "Rewrite this Pitwall alert for the target audience. Keep a calm tone (no exclamation marks). "
        f"Audience: {audience}. Max title length: {MAX_TITLE_LEN}. Max body length: {MAX_BODY_LEN}. "
        "Use only numbers and process names present in the JSON below. "
        'Reply with JSON only: {"title": "...", "body": "..."}.\n'
        f"Finding: {json.dumps(d)}\n"
        f"Draft: {json.dumps({'title': template_msg.get('title'), 'body': template_msg.get('body')})}"
    )

    try:
        resp = client.messages.create(
            model=chosen_model,
            max_tokens=200,
            messages=[{"role": "user", "content": prompt}],
        )
        raw_text = "".join(
            getattr(block, "text", "") for block in getattr(resp, "content", [])
        )
    except Exception as exc:  # noqa: BLE001 - network/SDK failure must fall back cleanly
        log.debug("Claude rewrite failed (%s); using template message", exc)
        return template_msg

    parsed = _parse_json_reply(raw_text)
    if parsed is None:
        log.debug("Claude rewrite returned invalid JSON; using template message")
        return template_msg

    new_title, new_body = parsed
    if not _passes_safety_net(new_title, new_body, d, template_msg):
        log.debug("Claude rewrite rejected by safety net; using template message")
        return template_msg

    out = dict(template_msg)
    out["title"] = new_title
    out["body"] = new_body
    return out
