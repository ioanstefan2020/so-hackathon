"""Shared helpers for Pitwall core detectors (skipped by discover())."""

from __future__ import annotations

import math
from typing import Any

from pitwall.baseline import METRICS, Baseline, metric_value
from pitwall.model import Evidence, Sample
from pitwall.window import PidWindow

DEFAULT_THRESHOLD = 3.0


def threshold(ctx: object) -> float:
    """Return the score threshold from ctx, defaulting to 3.0."""
    raw = getattr(ctx, "threshold", DEFAULT_THRESHOLD)
    return float(DEFAULT_THRESHOLD if raw is None else raw)


def sustained_window(window: PidWindow, baseline: Baseline, n: int) -> list[Sample] | None:
    """Return the last n samples if baseline is ready and enough samples exist, else None."""
    if not baseline.ready(window.pid):
        return None
    recent = window.last(n)
    if len(recent) < n:
        return None
    return recent


def is_high(
    pid: int,
    samples: list[Sample],
    baseline: Baseline,
    metric: str,
    thresh: float,
) -> bool:
    """Return True iff every sample has a valid score >= thresh for metric."""
    for sample in samples:
        val = metric_value(sample, metric)
        sc = baseline.score(pid, metric, val)
        if sc is None or sc < thresh:
            return False
    return True


def make_evidence(
    pid: int,
    sample: Sample,
    baseline: Baseline,
    metric: str,
    *,
    unit: str | None = None,
    decimals: int = 2,
) -> Evidence | None:
    """Build an Evidence item from sample and baseline, or None if unavailable."""
    val = metric_value(sample, metric)
    base = baseline.get(pid, metric)
    if val is None or base is None:
        return None
    resolved_unit = unit if unit is not None else (METRICS[metric].unit if metric in METRICS else "")
    return Evidence(
        metric=metric,
        value=round(val, decimals),
        baseline=round(base, decimals),
        unit=resolved_unit,
    )


def _finite_float(v: Any) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return 0.0
    f = float(v)
    return f if math.isfinite(f) else 0.0


def top_syscall_name(sample: Sample) -> str | None:
    """Return the name of the syscall with highest total_us in syscalls_top, or None."""
    top = sample.syscalls_top
    if not top:
        return None
    valid = [
        e
        for e in top
        if isinstance(e, dict) and isinstance(e.get("name"), str) and e["name"]
    ]
    if not valid:
        return None
    best = max(valid, key=lambda e: _finite_float(e.get("total_us", 0.0)))
    return str(best["name"])


def pick_idle_cpu(avoid_cpus: set[int], ncpus: int) -> int | None:
    """Pick the highest-numbered CPU not in avoid_cpus (avoids CPU 0 interrupts)."""
    for cpu in range(max(1, ncpus) - 1, -1, -1):
        if cpu not in avoid_cpus:
            return cpu
    return None
