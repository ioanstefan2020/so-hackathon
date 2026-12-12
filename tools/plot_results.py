#!/usr/bin/env python3
"""Generate deterministic SVG charts from C1 observer JSONL files (task I5.1)."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

PARTIAL_INTERVAL_MS = 900
FILE_STEM_RE = re.compile(r"^(.+)-(shm|unix|net)-(consumer|producer)$")
BUCKET_LABELS = ("<10µs", "<100µs", "<1ms", "<10ms", "≥10ms")
IPC_ORDER = ("shm", "unix", "net")
WORKLOAD_ORDER = ("cpu-intensive", "io-intensive", "feed", "market-data")

# Colorblind-safe Okabe-Ito palette
IPC_COLORS = {
    "shm": "#0072B2",
    "unix": "#E69F00",
    "net": "#009E73",
    "observed": "#56B4E9",
}
INK_DARK = "#0F172A"
INK_MUTED = "#475569"
GRID_COLOR = "#E2E8F0"
AXIS_COLOR = "#94A3B8"
BG_COLOR = "#FFFFFF"
PANEL_BG = "#F8FAFC"
NOISE_COLOR = "#D55E00"
FIX_COLOR = "#009E73"
DELAY_COLOR = "#0072B2"
P99_COLOR = "#CC79A7"


@dataclass(frozen=True)
class SamplePoint:
    """Normalized C1 sample point for plotting."""

    elapsed_s: float
    interval_ms: int
    syscalls_per_s: float
    hist: tuple[int, int, int, int, int]
    runnable_delay_ms: float | None
    msg_p99_us: float | None
    has_culprit: bool


@dataclass(frozen=True)
class ParsedStream:
    """Parsed observer stream with metadata and sample points."""

    path: Path
    name: str
    workload: str | None
    ipc: str | None
    role: str | None
    samples: tuple[SamplePoint, ...]
    hist_pct: tuple[float, float, float, float, float] | None
    slow_wait_elapsed_s: tuple[float, ...]
    # True when the run never lasted a full interval (market-data: 2-150 ms):
    # its short samples then feed the histogram, but not the per-second plots.
    partial_only: bool = False


def _esc(s: str) -> str:
    return escape(s, {'"': "&quot;"})


def _is_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def parse_stream(path: Path) -> ParsedStream:
    """Parse a C1 JSONL file, keeping complete intervals (>= 900 ms).

    A run with no complete interval keeps its short ones (partial_only=True).
    """
    stem_match = FILE_STEM_RE.match(path.stem)
    workload = stem_match.group(1) if stem_match else None
    ipc = stem_match.group(2) if stem_match else None
    role = stem_match.group(3) if stem_match else None

    raw_samples: list[dict[str, Any]] = []
    partial_samples: list[dict[str, Any]] = []
    slow_wait_ts: list[int] = []

    text = path.read_text(encoding="utf-8", errors="replace")
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        ev = obj.get("event")
        if ev == "slow_wait":
            ts_ms = obj.get("ts_ms")
            if isinstance(ts_ms, int) and not isinstance(ts_ms, bool):
                slow_wait_ts.append(ts_ms)
            continue
        if ev != "sample":
            continue
        interval_ms = obj.get("interval_ms")
        if not isinstance(interval_ms, int) or isinstance(interval_ms, bool):
            continue
        if interval_ms <= 0:
            continue
        hist = obj.get("syscall_duration_histogram")
        if not isinstance(hist, list) or len(hist) != 5:
            continue
        if not all(isinstance(b, int) and not isinstance(b, bool) and b >= 0 for b in hist):
            continue
        ts_ms = obj.get("ts_ms")
        if not isinstance(ts_ms, int) or isinstance(ts_ms, bool):
            ts_s = obj.get("timestamp")
            if isinstance(ts_s, int) and not isinstance(ts_s, bool):
                ts_ms = ts_s * 1000
            else:
                continue
        obj["_resolved_ts_ms"] = ts_ms
        (raw_samples if interval_ms >= PARTIAL_INTERVAL_MS else partial_samples).append(obj)

    partial_only = not raw_samples and bool(partial_samples)
    if partial_only:
        raw_samples = partial_samples

    if not raw_samples:
        return ParsedStream(
            path=path,
            name=path.name,
            workload=workload,
            ipc=ipc,
            role=role,
            samples=(),
            hist_pct=None,
            slow_wait_elapsed_s=(),
        )

    raw_samples.sort(key=lambda r: r["_resolved_ts_ms"])
    t0_ms = raw_samples[0]["_resolved_ts_ms"]
    slow_set = {round((t - t0_ms) / 1000.0, 3) for t in slow_wait_ts}

    points: list[SamplePoint] = []
    hist_sums = [0, 0, 0, 0, 0]
    for obj in raw_samples:
        elapsed_s = round((obj["_resolved_ts_ms"] - t0_ms) / 1000.0, 3)
        interval_ms = obj["interval_ms"]
        sc_count = int(obj.get("syscall_count", 0))
        rate = sc_count / (interval_ms / 1000.0)
        h = tuple(int(x) for x in obj["syscall_duration_histogram"])
        for i in range(5):
            hist_sums[i] += h[i]

        delay_raw = obj.get("runnable_delay_ms")
        delay = float(delay_raw) if _is_num(delay_raw) else None

        p99: float | None = None
        msg = obj.get("msg")
        if isinstance(msg, dict) and _is_num(msg.get("p99_us")):
            p99 = float(msg["p99_us"])

        culprits = obj.get("wait_culprits")
        has_culprit = isinstance(culprits, list) and len(culprits) > 0
        if not has_culprit:
            has_culprit = any(abs(sw - elapsed_s) <= 0.6 for sw in slow_set)

        points.append(
            SamplePoint(
                elapsed_s=elapsed_s,
                interval_ms=interval_ms,
                syscalls_per_s=rate,
                hist=(h[0], h[1], h[2], h[3], h[4]),
                runnable_delay_ms=delay,
                msg_p99_us=p99,
                has_culprit=has_culprit,
            )
        )

    total_hist = sum(hist_sums)
    if total_hist > 0:
        hist_pct = tuple(100.0 * c / total_hist for c in hist_sums)
    else:
        hist_pct = (0.0, 0.0, 0.0, 0.0, 0.0)

    return ParsedStream(
        path=path,
        name=path.name,
        workload=workload,
        ipc=ipc,
        role=role,
        samples=tuple(points),
        hist_pct=(hist_pct[0], hist_pct[1], hist_pct[2], hist_pct[3], hist_pct[4]),
        slow_wait_elapsed_s=tuple(sorted(slow_set)),
        partial_only=partial_only,
    )


def _nice_max(max_val: float, default_max: float = 10.0) -> float:
    if max_val <= 0:
        return default_max
    exp = math.floor(math.log10(max_val))
    frac = max_val / (10**exp)
    if frac <= 1.0:
        nice = 1.0
    elif frac <= 1.2:
        nice = 1.2
    elif frac <= 1.5:
        nice = 1.5
    elif frac <= 2.0:
        nice = 2.0
    elif frac <= 2.5:
        nice = 2.5
    elif frac <= 3.0:
        nice = 3.0
    elif frac <= 4.0:
        nice = 4.0
    elif frac <= 5.0:
        nice = 5.0
    elif frac <= 6.0:
        nice = 6.0
    elif frac <= 8.0:
        nice = 8.0
    else:
        nice = 10.0
    return nice * (10**exp)


def _fmt_tick(val: float) -> str:
    if abs(val - round(val)) < 1e-6:
        return str(int(round(val)))
    if val >= 10:
        return f"{val:.0f}"
    return f"{val:.1f}"


def _svg_open(width: int, height: int) -> list[str]:
    return [
        '<?xml version="1.0" encoding="UTF-8"?>',
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" '
            f'width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
            f'font-family="system-ui, -apple-system, Segoe UI, Roboto, sans-serif">'
        ),
        f'<rect class="bg" x="0" y="0" width="{width}" height="{height}" fill="{BG_COLOR}"/>',
    ]


def _svg_close(lines: list[str]) -> str:
    lines.append("</svg>")
    return "\n".join(lines) + "\n"


def _text(
    x: float,
    y: float,
    content: str,
    *,
    size: int = 12,
    fill: str = INK_DARK,
    weight: str = "normal",
    anchor: str = "start",
    cls: str = "",
    transform: str = "",
) -> str:
    attrs = [
        f'x="{x:.1f}"',
        f'y="{y:.1f}"',
        f'font-size="{size}"',
        f'fill="{fill}"',
        f'text-anchor="{anchor}"',
    ]
    if weight != "normal":
        attrs.append(f'font-weight="{weight}"')
    if cls:
        attrs.append(f'class="{_esc(cls)}"')
    if transform:
        attrs.append(f'transform="{_esc(transform)}"')
    return f"<text {' '.join(attrs)}>{escape(content)}</text>"


def _select_workload_groups(streams: list[ParsedStream]) -> list[tuple[str, dict[str, ParsedStream]]]:
    """Group streams by workload -> ipc, preferring consumer role over producer."""
    grouped: dict[str, dict[str, ParsedStream]] = {}
    structured = [s for s in streams if s.workload and s.ipc]

    if structured:
        for s in structured:
            assert s.workload is not None and s.ipc is not None
            by_ipc = grouped.setdefault(s.workload, {})
            existing = by_ipc.get(s.ipc)
            if existing is None:
                by_ipc[s.ipc] = s
            elif existing.role != "consumer" and s.role == "consumer":
                by_ipc[s.ipc] = s
            elif existing.role == s.role and not existing.samples and s.samples:
                by_ipc[s.ipc] = s
    else:
        non_empty = [s for s in streams if s.samples]
        if non_empty:
            by_ipc: dict[str, ParsedStream] = {}
            for idx, s in enumerate(non_empty):
                label = s.path.stem if len(non_empty) > 1 else "observed"
                if label in by_ipc:
                    label = f"{label}-{idx}"
                by_ipc[label] = s
            grouped["observed"] = by_ipc

    ordered_names = [w for w in WORKLOAD_ORDER if w in grouped]
    for w in sorted(grouped):
        if w not in ordered_names:
            ordered_names.append(w)
    return [(w, grouped[w]) for w in ordered_names]


def _ordered_ipcs(by_ipc: dict[str, ParsedStream]) -> list[str]:
    ordered = [ipc for ipc in IPC_ORDER if ipc in by_ipc]
    for ipc in sorted(by_ipc):
        if ipc not in ordered:
            ordered.append(ipc)
    return ordered


def _color_for_ipc(ipc: str, index: int) -> str:
    if ipc in IPC_COLORS:
        return IPC_COLORS[ipc]
    palette = ("#0072B2", "#E69F00", "#009E73", "#CC79A7", "#56B4E9", "#D55E00")
    return palette[index % len(palette)]


def _draw_legend(lines: list[str], items: list[tuple[str, str]], right_x: float, y: float) -> None:
    cursor = right_x
    for label, color in reversed(items):
        text_w = max(24, len(label) * 7.5)
        cursor -= text_w
        lines.append(_text(cursor, y + 10, label, size=11, fill=INK_DARK, weight="600"))
        cursor -= 16
        lines.append(
            f'<rect class="legend-swatch" x="{cursor:.1f}" y="{y:.1f}" width="12" height="12" '
            f'rx="2" fill="{color}"/>'
        )
        cursor -= 14


def render_histogram_svg(streams: list[ParsedStream]) -> str:
    """Render syscall duration histogram per IPC, side by side per workload."""
    groups = _select_workload_groups(streams)
    has_any_samples = any(s.samples for _, by_ipc in groups for s in by_ipc.values())

    if not groups or not has_any_samples:
        width, height = 760, 320
        lines = _svg_open(width, height)
        lines.append(_text(32, 36, "Syscall Duration Distribution by IPC and Workload", size=18, weight="700"))
        lines.append(_text(32, 56, "Share of completed syscalls (%) across 5 latency buckets", size=12, fill=INK_MUTED))
        lines.append(
            f'<rect class="panel-bg" x="32" y="76" width="{width - 64}" height="{height - 108}" '
            f'rx="6" fill="{PANEL_BG}" stroke="{GRID_COLOR}"/>'
        )
        lines.append(_text(width / 2, 190, "no data", size=16, fill=INK_MUTED, anchor="middle", weight="600"))
        return _svg_close(lines)

    n_panels = len(groups)
    cols = 1 if n_panels == 1 else (min(n_panels, 3) if n_panels <= 3 else 2)
    rows = math.ceil(n_panels / cols)
    panel_w = 540 if cols == 1 else (370 if cols == 3 else 480)
    panel_h = 280
    pad_outer = 28
    header_h = 74
    gap_x = 24
    gap_y = 26
    width = pad_outer * 2 + cols * panel_w + (cols - 1) * gap_x
    height = header_h + rows * panel_h + (rows - 1) * gap_y + pad_outer

    lines = _svg_open(width, height)
    lines.append(_text(pad_outer, 34, "Syscall Duration Distribution by IPC and Workload", size=18, weight="700"))
    lines.append(
        _text(
            pad_outer,
            54,
            "Share of completed syscalls (%) across 5 latency buckets "
            "(full 1 s intervals; runs shorter than 1 s, like market-data: whole run)",
            size=12,
            fill=INK_MUTED,
        )
    )

    all_ipcs: list[str] = []
    for _, by_ipc in groups:
        for ipc in _ordered_ipcs(by_ipc):
            if by_ipc[ipc].samples and ipc not in all_ipcs:
                all_ipcs.append(ipc)
    legend_items = [(ipc, _color_for_ipc(ipc, i)) for i, ipc in enumerate(all_ipcs)]
    if legend_items:
        _draw_legend(lines, legend_items, width - pad_outer, 24)

    for idx, (workload, by_ipc) in enumerate(groups):
        col = idx % cols
        row = idx // cols
        px = pad_outer + col * (panel_w + gap_x)
        py = header_h + row * (panel_h + gap_y)

        lines.append(
            f'<rect class="panel-bg" x="{px}" y="{py}" width="{panel_w}" height="{panel_h}" '
            f'rx="6" fill="{PANEL_BG}" stroke="{GRID_COLOR}"/>'
        )
        lines.append(_text(px + 14, py + 22, workload, size=14, weight="700"))

        active_ipcs = [ipc for ipc in _ordered_ipcs(by_ipc) if by_ipc[ipc].samples and by_ipc[ipc].hist_pct]
        if not active_ipcs:
            lines.append(
                _text(
                    px + panel_w / 2,
                    py + panel_h / 2 + 8,
                    "no data",
                    size=14,
                    fill=INK_MUTED,
                    anchor="middle",
                    weight="600",
                )
            )
            continue

        plot_x = px + 52
        plot_y = py + 48
        plot_w = panel_w - 68
        plot_h = panel_h - 94

        for tick in (0, 25, 50, 75, 100):
            ty = plot_y + plot_h - (tick / 100.0) * plot_h
            lines.append(
                f'<line x1="{plot_x:.1f}" y1="{ty:.1f}" x2="{plot_x + plot_w:.1f}" y2="{ty:.1f}" '
                f'stroke="{GRID_COLOR}" stroke-width="1"/>'
            )
            lines.append(_text(plot_x - 8, ty + 4, f"{tick}%", size=10, fill=INK_MUTED, anchor="end"))

        lines.append(
            f'<line x1="{plot_x:.1f}" y1="{plot_y + plot_h:.1f}" '
            f'x2="{plot_x + plot_w:.1f}" y2="{plot_y + plot_h:.1f}" stroke="{AXIS_COLOR}" stroke-width="1.2"/>'
        )

        n_buckets = 5
        group_w = plot_w / n_buckets
        inner_pad = group_w * 0.16
        usable_w = group_w - 2 * inner_pad
        n_series = len(active_ipcs)
        bar_gap = 3.0 if n_series > 1 else 0.0
        bar_w = max(6.0, (usable_w - bar_gap * (n_series - 1)) / n_series)

        for b_idx, b_label in enumerate(BUCKET_LABELS):
            gx = plot_x + b_idx * group_w
            cx = gx + group_w / 2
            lines.append(_text(cx, plot_y + plot_h + 18, b_label, size=10.5, fill=INK_DARK, anchor="middle"))

            for s_idx, ipc in enumerate(active_ipcs):
                pct = by_ipc[ipc].hist_pct[b_idx]  # type: ignore[index]
                bh = max(0.0, (pct / 100.0) * plot_h)
                bx = gx + inner_pad + s_idx * (bar_w + bar_gap)
                by = plot_y + plot_h - bh
                color = _color_for_ipc(ipc, all_ipcs.index(ipc) if ipc in all_ipcs else s_idx)
                lines.append(
                    f'<rect class="bar" data-workload="{_esc(workload)}" data-ipc="{_esc(ipc)}" '
                    f'data-bucket="{_esc(b_label)}" x="{bx:.1f}" y="{by:.1f}" '
                    f'width="{bar_w:.1f}" height="{bh:.1f}" rx="2" fill="{color}"/>'
                )
                if pct >= 5.0 and n_series <= 3 and bar_w >= 16:
                    lines.append(
                        _text(
                            bx + bar_w / 2,
                            by - 4,
                            f"{pct:.0f}",
                            size=9,
                            fill=INK_MUTED,
                            anchor="middle",
                        )
                    )

        lines.append(
            _text(
                plot_x + plot_w / 2,
                py + panel_h - 10,
                "syscall duration bucket",
                size=10.5,
                fill=INK_MUTED,
                anchor="middle",
            )
        )

    return _svg_close(lines)


def render_syscalls_over_time_svg(streams: list[ParsedStream]) -> str:
    """Render syscalls/s over time per IPC, faceted by workload."""
    # A run shorter than one interval has no meaningful per-second rate.
    streams = [s for s in streams if not s.partial_only]
    groups = _select_workload_groups(streams)
    has_any_samples = any(s.samples for _, by_ipc in groups for s in by_ipc.values())

    if not groups or not has_any_samples:
        width, height = 760, 320
        lines = _svg_open(width, height)
        lines.append(_text(32, 36, "Syscalls/s Over Time by IPC", size=18, weight="700"))
        lines.append(_text(32, 56, "Completed syscalls per second across elapsed runtime", size=12, fill=INK_MUTED))
        lines.append(
            f'<rect class="panel-bg" x="32" y="76" width="{width - 64}" height="{height - 108}" '
            f'rx="6" fill="{PANEL_BG}" stroke="{GRID_COLOR}"/>'
        )
        lines.append(_text(width / 2, 190, "no data", size=16, fill=INK_MUTED, anchor="middle", weight="600"))
        return _svg_close(lines)

    n_panels = len(groups)
    cols = 1 if n_panels == 1 else (min(n_panels, 3) if n_panels <= 3 else 2)
    rows = math.ceil(n_panels / cols)
    panel_w = 680 if cols == 1 else (370 if cols == 3 else 480)
    panel_h = 270
    pad_outer = 28
    header_h = 74
    gap_x = 24
    gap_y = 26
    width = pad_outer * 2 + cols * panel_w + (cols - 1) * gap_x
    height = header_h + rows * panel_h + (rows - 1) * gap_y + pad_outer

    lines = _svg_open(width, height)
    lines.append(_text(pad_outer, 34, "Syscalls/s Over Time by IPC", size=18, weight="700"))
    lines.append(
        _text(
            pad_outer,
            54,
            "Completed syscalls/s per 1 s interval (elapsed seconds from first complete sample)",
            size=12,
            fill=INK_MUTED,
        )
    )

    all_ipcs: list[str] = []
    for _, by_ipc in groups:
        for ipc in _ordered_ipcs(by_ipc):
            if by_ipc[ipc].samples and ipc not in all_ipcs:
                all_ipcs.append(ipc)
    legend_items = [(ipc, _color_for_ipc(ipc, i)) for i, ipc in enumerate(all_ipcs)]
    if legend_items:
        _draw_legend(lines, legend_items, width - pad_outer, 24)

    for idx, (workload, by_ipc) in enumerate(groups):
        col = idx % cols
        row = idx // cols
        px = pad_outer + col * (panel_w + gap_x)
        py = header_h + row * (panel_h + gap_y)

        lines.append(
            f'<rect class="panel-bg" x="{px}" y="{py}" width="{panel_w}" height="{panel_h}" '
            f'rx="6" fill="{PANEL_BG}" stroke="{GRID_COLOR}"/>'
        )
        lines.append(_text(px + 14, py + 22, workload, size=14, weight="700"))

        active_ipcs = [ipc for ipc in _ordered_ipcs(by_ipc) if by_ipc[ipc].samples]
        if not active_ipcs:
            lines.append(
                _text(
                    px + panel_w / 2,
                    py + panel_h / 2 + 8,
                    "no data",
                    size=14,
                    fill=INK_MUTED,
                    anchor="middle",
                    weight="600",
                )
            )
            continue

        plot_x = px + 60
        plot_y = py + 40
        plot_w = panel_w - 82
        plot_h = panel_h - 84

        max_t = max((pt.elapsed_s for ipc in active_ipcs for pt in by_ipc[ipc].samples), default=1.0)
        max_t = max(1.0, max_t)
        raw_max_y = max((pt.syscalls_per_s for ipc in active_ipcs for pt in by_ipc[ipc].samples), default=10.0)
        max_y = _nice_max(raw_max_y * 1.1, 10.0)

        for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
            yv = frac * max_y
            ty = plot_y + plot_h - frac * plot_h
            lines.append(
                f'<line x1="{plot_x:.1f}" y1="{ty:.1f}" x2="{plot_x + plot_w:.1f}" y2="{ty:.1f}" '
                f'stroke="{GRID_COLOR}" stroke-width="1"/>'
            )
            lines.append(_text(plot_x - 8, ty + 4, _fmt_tick(yv), size=10, fill=INK_MUTED, anchor="end"))

        for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
            tv = frac * max_t
            tx = plot_x + frac * plot_w
            lines.append(_text(tx, plot_y + plot_h + 16, f"{_fmt_tick(tv)}s", size=10, fill=INK_MUTED, anchor="middle"))

        lines.append(
            f'<line x1="{plot_x:.1f}" y1="{plot_y + plot_h:.1f}" '
            f'x2="{plot_x + plot_w:.1f}" y2="{plot_y + plot_h:.1f}" stroke="{AXIS_COLOR}" stroke-width="1.2"/>'
        )

        for s_idx, ipc in enumerate(active_ipcs):
            pts = by_ipc[ipc].samples
            color = _color_for_ipc(ipc, all_ipcs.index(ipc) if ipc in all_ipcs else s_idx)
            coords: list[str] = []
            for pt in pts:
                cx = plot_x + (pt.elapsed_s / max_t) * plot_w
                cy = plot_y + plot_h - (pt.syscalls_per_s / max_y) * plot_h
                coords.append(f"{cx:.1f},{cy:.1f}")
            if len(coords) >= 2:
                lines.append(
                    f'<polyline class="series-line" data-workload="{_esc(workload)}" '
                    f'data-ipc="{_esc(ipc)}" fill="none" stroke="{color}" stroke-width="2.2" '
                    f'points="{" ".join(coords)}"/>'
                )
            if len(pts) <= 35:
                for pt in pts:
                    cx = plot_x + (pt.elapsed_s / max_t) * plot_w
                    cy = plot_y + plot_h - (pt.syscalls_per_s / max_y) * plot_h
                    lines.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="2.6" fill="{color}"/>')

        lines.append(
            _text(
                plot_x + plot_w / 2,
                py + panel_h - 10,
                "elapsed time (s)",
                size=10.5,
                fill=INK_MUTED,
                anchor="middle",
            )
        )

    return _svg_close(lines)


def _median(vals: list[float]) -> float:
    s = sorted(vals)
    mid = len(s) // 2
    if len(s) % 2 == 1:
        return s[mid]
    return 0.5 * (s[mid - 1] + s[mid])


def _detect_noise_and_fix(samples: tuple[SamplePoint, ...]) -> tuple[float | None, float | None]:
    """Infer (noise_start_s, fix_s) from culprits, runnable delay, or msg p99 spikes."""
    if len(samples) < 3:
        return (None, None)

    head_delays = [pt.runnable_delay_ms for pt in samples[: min(10, len(samples))] if pt.runnable_delay_ms is not None]
    head_p99 = [pt.msg_p99_us for pt in samples[: min(10, len(samples))] if pt.msg_p99_us is not None]
    base_delay = _median(head_delays) if head_delays else 0.0
    base_p99 = _median(head_p99) if head_p99 else 0.0

    noisy_flags: list[bool] = []
    for pt in samples:
        delay_spike = pt.runnable_delay_ms is not None and pt.runnable_delay_ms >= max(20.0, base_delay * 5.0)
        p99_spike = pt.msg_p99_us is not None and pt.msg_p99_us >= max(500.0, base_p99 * 5.0)
        noisy_flags.append(pt.has_culprit or delay_spike or p99_spike)

    noise_idx: int | None = None
    for i in range(len(samples)):
        if noisy_flags[i] and (
            samples[i].has_culprit or (i + 1 < len(samples) and noisy_flags[i + 1])
        ):
            noise_idx = i
            break
    if noise_idx is None:
        return (None, None)

    fix_idx: int | None = None
    for j in range(noise_idx + 1, len(samples)):
        if not noisy_flags[j]:
            tail = noisy_flags[j : min(len(samples), j + 3)]
            if len(tail) >= 2 and not any(tail):
                fix_idx = j
                break

    noise_s = samples[noise_idx].elapsed_s
    fix_s = samples[fix_idx].elapsed_s if fix_idx is not None else None
    return (noise_s, fix_s)


def _select_feed_scenario_streams(streams: list[ParsedStream]) -> list[ParsedStream]:
    """Choose the best feed scenario stream(s) for msg p99 and runnable delay plotting."""
    non_empty = [s for s in streams if s.samples]
    if not non_empty:
        return []

    # 1. Prefer a stream with an active noise/disturbance signal (e.g. noisy-neighbor)
    disturbed: list[tuple[int, ParsedStream]] = []
    for s in non_empty:
        noise_s, fix_s = _detect_noise_and_fix(s.samples)
        if noise_s is not None:
            score = len(s.samples) + (50 if fix_s is not None else 0) + (30 if any(p.msg_p99_us is not None for p in s.samples) else 0)
            disturbed.append((score, s))
    if disturbed:
        disturbed.sort(key=lambda item: (-item[0], item[1].name))
        return [disturbed[0][1]]

    # 2. Next prefer feed-* consumer streams
    feed_consumers = [s for s in non_empty if s.workload == "feed" and s.role == "consumer"]
    if feed_consumers:
        return sorted(feed_consumers, key=lambda s: IPC_ORDER.index(s.ipc) if s.ipc in IPC_ORDER else 99)

    feed_any = [s for s in non_empty if s.workload == "feed"]
    if feed_any:
        return sorted(feed_any, key=lambda s: s.name)

    # 3. Fallback: stream(s) with msg.p99_us or runnable_delay_ms
    with_metrics = [
        s
        for s in non_empty
        if any(pt.msg_p99_us is not None or pt.runnable_delay_ms is not None for pt in s.samples)
    ]
    if with_metrics:
        return [max(with_metrics, key=lambda s: (len(s.samples), s.name))]
    return [non_empty[0]]


def render_feed_latency_svg(
    streams: list[ParsedStream],
    *,
    noise_at: float | None = None,
    fix_at: float | None = None,
) -> str:
    """Render msg p99 and runnable delay over time with noise start and fix markers."""
    selected = _select_feed_scenario_streams(streams)
    width, height = 860, 520
    pad_x = 76
    right_pad = 32
    plot_w = width - pad_x - right_pad

    if not selected:
        lines = _svg_open(width, height)
        lines.append(_text(32, 36, "Feed Scenario: msg p99 & Runnable Delay Over Time", size=18, weight="700"))
        lines.append(_text(32, 56, "Message tail latency (µs) and scheduler runnable delay (ms)", size=12, fill=INK_MUTED))
        lines.append(
            f'<rect class="panel-bg" x="32" y="76" width="{width - 64}" height="{height - 108}" '
            f'rx="6" fill="{PANEL_BG}" stroke="{GRID_COLOR}"/>'
        )
        lines.append(_text(width / 2, 280, "no data", size=16, fill=INK_MUTED, anchor="middle", weight="600"))
        return _svg_close(lines)

    primary = selected[0]
    auto_noise, auto_fix = _detect_noise_and_fix(primary.samples)
    eff_noise = noise_at if noise_at is not None else auto_noise
    eff_fix = fix_at if fix_at is not None else auto_fix

    source_desc = ", ".join(s.name for s in selected)
    lines = _svg_open(width, height)
    lines.append(_text(32, 34, "Feed Scenario: msg p99 & Runnable Delay Over Time", size=18, weight="700"))
    lines.append(_text(32, 54, f"Source: {source_desc}", size=12, fill=INK_MUTED))

    max_t = max((pt.elapsed_s for s in selected for pt in s.samples), default=1.0)
    max_t = max(1.0, max_t)

    panels = [
        ("msg p99 (µs)", "msg_p99_us", P99_COLOR, 78, 175),
        ("runnable delay (ms)", "runnable_delay_ms", DELAY_COLOR, 286, 175),
    ]

    if len(selected) > 1:
        legend_items = [
            (s.ipc or s.path.stem, _color_for_ipc(s.ipc or "", idx)) for idx, s in enumerate(selected)
        ]
        _draw_legend(lines, legend_items, width - right_pad, 24)

    labeled_markers = False
    for title, attr, base_color, py, ph in panels:
        lines.append(
            f'<rect class="panel-bg" x="{pad_x}" y="{py}" width="{plot_w}" height="{ph}" '
            f'rx="4" fill="{PANEL_BG}" stroke="{GRID_COLOR}"/>'
        )
        lines.append(_text(pad_x + 10, py + 18, title, size=12.5, weight="700"))

        series_pts: list[tuple[ParsedStream, list[tuple[float, float]]]] = []
        all_vals: list[float] = []
        for s in selected:
            pts = [
                (pt.elapsed_s, getattr(pt, attr))
                for pt in s.samples
                if getattr(pt, attr) is not None
            ]
            if pts:
                series_pts.append((s, pts))
                all_vals.extend(v for _, v in pts)

        if not all_vals:
            lines.append(
                _text(
                    pad_x + plot_w / 2,
                    py + ph / 2 + 8,
                    "no data",
                    size=13,
                    fill=INK_MUTED,
                    anchor="middle",
                    weight="600",
                )
            )
            continue

        if eff_noise is not None:
            nx = pad_x + min(1.0, max(0.0, eff_noise / max_t)) * plot_w
            fx = pad_x + min(1.0, max(0.0, eff_fix / max_t)) * plot_w if eff_fix is not None else pad_x + plot_w
            if fx > nx:
                lines.append(
                    f'<rect class="noise-band" x="{nx:.1f}" y="{py}" width="{fx - nx:.1f}" '
                    f'height="{ph}" fill="{NOISE_COLOR}" fill-opacity="0.08"/>'
                )

        default_max = 1000.0 if attr == "msg_p99_us" else 10.0
        max_y = _nice_max(max(all_vals) * 1.15, default_max)

        for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
            yv = frac * max_y
            ty = py + ph - frac * ph
            lines.append(
                f'<line x1="{pad_x:.1f}" y1="{ty:.1f}" x2="{pad_x + plot_w:.1f}" y2="{ty:.1f}" '
                f'stroke="{GRID_COLOR}" stroke-width="1"/>'
            )
            lines.append(_text(pad_x - 8, ty + 4, _fmt_tick(yv), size=10, fill=INK_MUTED, anchor="end"))

        if attr == "msg_p99_us" and max_y >= 1000.0:
            stale_y = py + ph - (1000.0 / max_y) * ph
            lines.append(
                f'<line x1="{pad_x:.1f}" y1="{stale_y:.1f}" x2="{pad_x + plot_w:.1f}" y2="{stale_y:.1f}" '
                f'stroke="{AXIS_COLOR}" stroke-width="1" stroke-dasharray="4,4"/>'
            )
            lines.append(
                _text(pad_x + plot_w - 6, stale_y - 4, "1000 µs stale", size=9.5, fill=INK_MUTED, anchor="end")
            )

        for idx, (s, pts) in enumerate(series_pts):
            color = base_color if len(selected) == 1 else _color_for_ipc(s.ipc or "", idx)
            coords = [
                f"{pad_x + (t / max_t) * plot_w:.1f},{py + ph - (v / max_y) * ph:.1f}"
                for t, v in pts
            ]
            if len(coords) >= 2:
                lines.append(
                    f'<polyline class="series-line" data-metric="{_esc(attr)}" fill="none" '
                    f'stroke="{color}" stroke-width="2.2" points="{" ".join(coords)}"/>'
                )
            elif len(coords) == 1:
                cx, cy = coords[0].split(",", 1)
                lines.append(
                    f'<circle class="series-point" data-metric="{_esc(attr)}" cx="{cx}" cy="{cy}" '
                    f'r="3.5" fill="{color}"/>'
                )

        panel_labeled = False
        if eff_noise is not None:
            nx = pad_x + min(1.0, max(0.0, eff_noise / max_t)) * plot_w
            lines.append(
                f'<line class="marker-noise" x1="{nx:.1f}" y1="{py}" x2="{nx:.1f}" y2="{py + ph}" '
                f'stroke="{NOISE_COLOR}" stroke-width="1.8" stroke-dasharray="5,3"/>'
            )
            if not labeled_markers:
                lines.append(
                    _text(
                        nx - 4,
                        py + 32,
                        f"noise start ({_fmt_tick(eff_noise)}s)",
                        size=10.5,
                        fill=NOISE_COLOR,
                        weight="700",
                        anchor="end",  # left of its line: the fix label sits right of its own
                    )
                )
                panel_labeled = True

        if eff_fix is not None:
            fx = pad_x + min(1.0, max(0.0, eff_fix / max_t)) * plot_w
            lines.append(
                f'<line class="marker-fix" x1="{fx:.1f}" y1="{py}" x2="{fx:.1f}" y2="{py + ph}" '
                f'stroke="{FIX_COLOR}" stroke-width="1.8" stroke-dasharray="5,3"/>'
            )
            if not labeled_markers:
                lines.append(
                    _text(
                        fx + 4,
                        py + 32,
                        f"fix ({_fmt_tick(eff_fix)}s)",
                        size=10.5,
                        fill=FIX_COLOR,
                        weight="700",
                    )
                )
                panel_labeled = True

        if panel_labeled:
            labeled_markers = True

    axis_y = 286 + 175
    lines.append(
        f'<line x1="{pad_x:.1f}" y1="{axis_y:.1f}" x2="{pad_x + plot_w:.1f}" y2="{axis_y:.1f}" '
        f'stroke="{AXIS_COLOR}" stroke-width="1.2"/>'
    )
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        tv = frac * max_t
        tx = pad_x + frac * plot_w
        lines.append(_text(tx, axis_y + 18, f"{_fmt_tick(tv)}s", size=10.5, fill=INK_MUTED, anchor="middle"))
    lines.append(_text(pad_x + plot_w / 2, height - 14, "elapsed time (s)", size=12, fill=INK_MUTED, anchor="middle"))

    return _svg_close(lines)


def write_charts(
    files: list[Path],
    out_dir: Path,
    *,
    noise_at: float | None = None,
    fix_at: float | None = None,
) -> list[Path]:
    """Parse input JSONL files and write all three deterministic SVG charts."""
    streams = [parse_stream(p) for p in sorted(files)]
    out_dir.mkdir(parents=True, exist_ok=True)

    outputs = {
        "syscall-histogram.svg": render_histogram_svg(streams),
        "syscalls-over-time.svg": render_syscalls_over_time_svg(streams),
        "feed-scenario-latency.svg": render_feed_latency_svg(streams, noise_at=noise_at, fix_at=fix_at),
    }
    written: list[Path] = []
    for filename, svg in outputs.items():
        dest = out_dir / filename
        dest.write_text(svg, encoding="utf-8")
        written.append(dest)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Plot observer JSONL results into deterministic SVG charts")
    parser.add_argument("files", nargs="+", type=Path, help="observer JSONL result files")
    parser.add_argument("-o", "--out", type=Path, default=Path("docs/img"), help="output directory for SVG files")
    parser.add_argument("--noise-at", type=float, default=None, help="override noise start timestamp (elapsed s)")
    parser.add_argument("--fix-at", type=float, default=None, help="override fix timestamp (elapsed s)")
    args = parser.parse_args(argv)

    for p in args.files:
        if not p.is_file():
            sys.stderr.write(f"plot_results: input file missing or unreadable: {p}\n")
            return 2

    try:
        written = write_charts(args.files, args.out, noise_at=args.noise_at, fix_at=args.fix_at)
    except OSError as exc:
        sys.stderr.write(f"plot_results: I/O failure: {exc}\n")
        return 2

    for p in written:
        sys.stdout.write(f"{p}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
