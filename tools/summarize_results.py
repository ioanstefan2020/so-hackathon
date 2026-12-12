#!/usr/bin/env python3
"""Summarize observer JSONL files into markdown tables (task I2.2)."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PARTIAL_INTERVAL_MS = 900
FILE_STEM_RE = re.compile(r"^(.+)-(shm|unix|net)-(consumer|producer)$")


@dataclass(frozen=True)
class FileSummary:
    """Aggregated syscall and optional metrics for one observer JSONL file."""

    name: str
    samples: int
    avg_syscalls_per_s: float | None
    avg_errors_per_s: float | None
    hist_pct: tuple[float, float, float, float, float] | None
    avg_cpu_percent: float | None
    avg_runnable_delay_ms: float | None
    avg_msg_p99_us: float | None
    # True when the run never lasted a full interval (e.g. market-data, done in
    # tens of ms): the numbers then cover its short samples, over total_ms.
    partial_only: bool = False
    total_ms: int = 0


def _is_finite_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _is_nonneg_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val >= 0


def _avg_opt(values: list[float]) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


def summarize_file(path: Path) -> FileSummary:
    """Compute exact averages over complete (>=900 ms) C1 sample lines.

    A run with no complete sample (it ended within its first interval) is
    summarized over its short samples instead, with partial_only=True.
    """
    full = _summarize(path, partial=False)
    if full.samples > 0:
        return full
    part = _summarize(path, partial=True)
    return part if part.samples > 0 else full


def _summarize(path: Path, *, partial: bool) -> FileSummary:
    total_calls = 0
    total_errs = 0
    total_ms = 0
    hist_sums = [0, 0, 0, 0, 0]
    samples = 0
    cpu_vals: list[float] = []
    delay_vals: list[float] = []
    p99_vals: list[float] = []

    if path.is_file():
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line:
                continue
            try:
                obj: dict[str, Any] = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict) or obj.get("event") != "sample":
                continue
            interval_ms = obj.get("interval_ms")
            if not isinstance(interval_ms, int) or isinstance(interval_ms, bool):
                continue
            if (interval_ms < PARTIAL_INTERVAL_MS) != partial or interval_ms <= 0:
                continue
            hist = obj.get("syscall_duration_histogram")
            if not isinstance(hist, list) or len(hist) != 5 or not all(_is_nonneg_int(b) for b in hist):
                continue
            sc_count = obj.get("syscall_count")
            sc_errors = obj.get("syscall_errors")
            if not _is_nonneg_int(sc_count) or not _is_nonneg_int(sc_errors):
                continue

            samples += 1
            total_ms += interval_ms
            total_calls += sc_count
            total_errs += sc_errors
            for i in range(5):
                hist_sums[i] += hist[i]

            cpu = obj.get("cpu_percent")
            if _is_finite_num(cpu):
                cpu_vals.append(float(cpu))
            delay = obj.get("runnable_delay_ms")
            if _is_finite_num(delay):
                delay_vals.append(float(delay))
            msg = obj.get("msg")
            if isinstance(msg, dict):
                p99 = msg.get("p99_us")
                if _is_finite_num(p99):
                    p99_vals.append(float(p99))

    if samples == 0 or total_ms <= 0:
        return FileSummary(
            name=path.name,
            samples=0,
            avg_syscalls_per_s=None,
            avg_errors_per_s=None,
            hist_pct=None,
            avg_cpu_percent=None,
            avg_runnable_delay_ms=None,
            avg_msg_p99_us=None,
        )

    secs = total_ms / 1000.0
    hist_total = sum(hist_sums)
    if hist_total > 0:
        pcts = tuple(100.0 * c / hist_total for c in hist_sums)
    else:
        pcts = (0.0, 0.0, 0.0, 0.0, 0.0)

    return FileSummary(
        name=path.name,
        samples=samples,
        avg_syscalls_per_s=total_calls / secs,
        avg_errors_per_s=total_errs / secs,
        hist_pct=(pcts[0], pcts[1], pcts[2], pcts[3], pcts[4]),
        avg_cpu_percent=_avg_opt(cpu_vals),
        avg_runnable_delay_ms=_avg_opt(delay_vals),
        avg_msg_p99_us=_avg_opt(p99_vals),
        partial_only=partial,
        total_ms=total_ms,
    )


def _fmt_num(val: float | None, decimals: int = 1) -> str:
    if val is None:
        return "–"
    return f"{val:.{decimals}f}"


def _render_table(headers: list[str], rows: list[list[str]]) -> list[str]:
    out = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for r in rows:
        out.append("| " + " | ".join(r) + " |")
    return out


def render_markdown(summaries: list[FileSummary]) -> str:
    """Render per-file and per-workload-IPC markdown tables."""
    has_cpu = any(s.avg_cpu_percent is not None for s in summaries)
    has_delay = any(s.avg_runnable_delay_ms is not None for s in summaries)
    has_p99 = any(s.avg_msg_p99_us is not None for s in summaries)

    headers = [
        "file",
        "samples",
        "syscalls/s",
        "errors/s",
        "<10µs %",
        "<100µs %",
        "<1ms %",
        "<10ms %",
        "≥10ms %",
    ]
    if has_cpu:
        headers.append("cpu %")
    if has_delay:
        headers.append("runnable ms")
    if has_p99:
        headers.append("msg p99 µs")

    rows: list[list[str]] = []
    for s in summaries:
        if s.samples == 0 or s.hist_pct is None:
            row = [s.name, "0 (no samples)", "–", "–", "–", "–", "–", "–", "–"]
        else:
            row = [
                s.name,
                f"{s.samples} partial ({s.total_ms} ms)" if s.partial_only else str(s.samples),
                _fmt_num(s.avg_syscalls_per_s, 1),
                _fmt_num(s.avg_errors_per_s, 1),
                *(_fmt_num(p, 1) for p in s.hist_pct),
            ]
        if has_cpu:
            row.append(_fmt_num(s.avg_cpu_percent, 1))
        if has_delay:
            row.append(_fmt_num(s.avg_runnable_delay_ms, 2))
        if has_p99:
            row.append(_fmt_num(s.avg_msg_p99_us, 1))
        rows.append(row)

    lines = ["### Per-file summary", ""]
    lines.extend(_render_table(headers, rows))

    grouped: dict[tuple[str, str], dict[str, FileSummary]] = {}
    for s in summaries:
        stem = Path(s.name).stem
        m = FILE_STEM_RE.match(stem)
        if m:
            workload, ipc, role = m.group(1), m.group(2), m.group(3)
            grouped.setdefault((workload, role), {})[ipc] = s

    if grouped:
        lines.extend(["", "### IPC comparison by workload (syscalls/s)", ""])
        comp_headers = ["workload", "role", "shm", "unix", "net"]
        comp_rows: list[list[str]] = []
        for (workload, role), by_ipc in sorted(grouped.items()):
            comp_rows.append(
                [
                    workload,
                    role,
                    _fmt_num(by_ipc["shm"].avg_syscalls_per_s, 1) if "shm" in by_ipc else "–",
                    _fmt_num(by_ipc["unix"].avg_syscalls_per_s, 1) if "unix" in by_ipc else "–",
                    _fmt_num(by_ipc["net"].avg_syscalls_per_s, 1) if "net" in by_ipc else "–",
                ]
            )
        lines.extend(_render_table(comp_headers, comp_rows))

    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Summarize results/*.json into markdown tables")
    parser.add_argument("files", nargs="+", type=Path, help="observer JSONL result files")
    args = parser.parse_args(argv)
    missing = [p for p in args.files if not p.is_file()]
    if missing:
        for p in missing:
            print(f"error: file not found: {p}", file=sys.stderr)
        return 2
    summaries = [summarize_file(p) for p in sorted(args.files)]
    sys.stdout.write(render_markdown(summaries))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
