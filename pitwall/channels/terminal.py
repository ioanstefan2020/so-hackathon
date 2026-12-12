"""Terminal boxed, colour-by-severity cards for C3 messages (task I4.2)."""

from __future__ import annotations

import os
import sys
import textwrap
import unicodedata
from typing import Any, TextIO

_RESET = "\x1b[0m"
_BOLD = "\x1b[1m"
_SEVERITY_COLOR = {
    "critical": "\x1b[1;31m",
    "warn": "\x1b[1;33m",
    "info": "\x1b[1;32m",
}


def _display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _wrap_display(text: str, width: int) -> list[str]:
    if not text:
        return [""]
    out: list[str] = []
    for para in text.splitlines() or [""]:
        if not para:
            out.append("")
            continue
        for chunk in textwrap.wrap(
            para, width=width, break_long_words=True, break_on_hyphens=True
        ):
            if _display_width(chunk) <= width:
                out.append(chunk)
                continue
            cur = ""
            cur_w = 0
            for ch in chunk:
                cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
                if cur and cur_w + cw > width:
                    out.append(cur)
                    cur = ch
                    cur_w = cw
                else:
                    cur += ch
                    cur_w += cw
            if cur:
                out.append(cur)
    return out or [""]


def _use_color(color: bool | None, stream: TextIO | None = None) -> bool:
    if color is not None:
        return color
    if os.environ.get("NO_COLOR"):
        return False
    target = stream if stream is not None else sys.stdout
    return bool(getattr(target, "isatty", lambda: False)())


def _pad_line(content: str, inner_width: int) -> str:
    pad = max(0, inner_width - _display_width(content))
    return f"{content}{' ' * pad}"


def render_card(
    msg: dict[str, Any],
    *,
    color: bool | None = None,
    width: int = 72,
    stream: TextIO | None = None,
) -> str:
    """Render a Contract C3 message dict into a boxed terminal card."""
    box_w = max(24, width)
    inner_w = box_w - 4

    severity = str(msg.get("severity") or "warn").lower()
    if severity not in _SEVERITY_COLOR:
        severity = "warn"
    sev_label = f" {severity.upper()} "
    title = str(msg.get("title") or "").strip() or "Pitwall notice"
    body = str(msg.get("body") or "").strip()
    raw_actions = msg.get("actions") if isinstance(msg.get("actions"), list) else []
    labels = [
        f"[{item['label']}]"
        for item in raw_actions
        if isinstance(item, dict) and item.get("label")
    ]

    use_ansi = _use_color(color, stream=stream)
    sev_ansi = _SEVERITY_COLOR[severity] if use_ansi else ""
    bold_ansi = _BOLD if use_ansi else ""
    reset = _RESET if use_ansi else ""

    def border_wrap(text: str) -> str:
        return f"{sev_ansi}{text}{reset}" if use_ansi else text

    top_fill = max(1, box_w - 3 - _display_width(sev_label))
    top_border = border_wrap(f"┌─{sev_label}{'─' * top_fill}┐")
    mid_border = border_wrap(f"├{'─' * (box_w - 2)}┤")
    bot_border = border_wrap(f"└{'─' * (box_w - 2)}┘")
    left_bar = border_wrap("│")
    right_bar = border_wrap("│")

    def box_row(content: str, *, bold: bool = False) -> str:
        padded = _pad_line(content, inner_w)
        if bold and use_ansi:
            padded = f"{bold_ansi}{padded}{reset}"
        return f"{left_bar} {padded} {right_bar}"

    lines = [top_border]
    for tline in _wrap_display(title, inner_w):
        lines.append(box_row(tline, bold=True))
    lines.append(mid_border)

    if body:
        for bline in _wrap_display(body, inner_w):
            lines.append(box_row(bline))
    if labels:
        if body:
            lines.append(box_row(""))
        actions_text = "Actions: " + "  ".join(labels)
        for aline in _wrap_display(actions_text, inner_w):
            lines.append(box_row(aline))
    lines.append(bot_border)
    return "\n".join(lines)


def write_card(
    msg: dict[str, Any],
    stream: TextIO | None = None,
    *,
    color: bool | None = None,
    width: int = 72,
) -> None:
    """Render and write a C3 message card to stream (default stdout)."""
    out = stream if stream is not None else sys.stdout
    out.write(render_card(msg, color=color, width=width, stream=out) + "\n")
    out.flush()
