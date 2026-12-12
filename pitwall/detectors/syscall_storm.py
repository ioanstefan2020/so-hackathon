"""Syscall storm detector: high rate of tiny I/O syscalls vs baseline (task I3.2)."""

from __future__ import annotations

from pitwall.baseline import Baseline
from pitwall.detectors import detector
from pitwall.model import Evidence, Finding, Fix, Sample
from pitwall.window import PidWindow

# Require 3 consecutive samples so brief bursts do not alert.
SUSTAINED_SAMPLES = 3
# Rate must exceed 5x baseline to separate storms from normal traffic shifts.
BASELINE_MULTIPLIER = 5.0
# Absolute rate floor prevents false alarms when a process normally makes few calls.
MIN_SYSCALLS_PER_S = 20_000.0
# Most calls must sit in the <10 us bucket (tiny unbuffered I/O signature).
MIN_FAST_BUCKET_RATIO = 0.5
# Small-I/O syscalls whose tiny bursts can be batched with writev / larger buffers.
STORM_SYSCALLS = frozenset({"write", "read", "sendto", "recvfrom"})


def _base_rate(baseline: Baseline, pid: int) -> float | None:
    for metric in ("syscalls_per_s", "syscall_count"):
        val = baseline.get(pid, metric)
        if val is not None:
            return val
    return None


def _storm_sample_metrics(sample: Sample, base_rate: float) -> tuple[float, float, str] | None:
    if sample.interval_ms <= 0 or not sample.syscalls_top:
        return None
    hist = sample.syscall_duration_histogram
    if len(hist) != 5:
        return None
    total_hist = sum(hist)
    if total_hist <= 0:
        return None

    rate = sample.syscall_count / (sample.interval_ms / 1000.0)
    if rate <= BASELINE_MULTIPLIER * base_rate or rate <= MIN_SYSCALLS_PER_S:
        return None

    fast_ratio = hist[0] / total_hist
    if fast_ratio <= MIN_FAST_BUCKET_RATIO:
        return None

    top_by_time = sample.syscalls_top[0]
    top_by_count = max(sample.syscalls_top, key=lambda e: int(e.get("count", 0)))
    top_name = str(top_by_time.get("name", ""))
    count_name = str(top_by_count.get("name", ""))
    if top_name in STORM_SYSCALLS:
        chosen = top_name
    elif count_name in STORM_SYSCALLS:
        chosen = count_name
    else:
        return None

    return (rate, fast_ratio, chosen)


@detector("syscall_storm")
def detect(window: PidWindow, baseline: Baseline, ctx: object) -> list[Finding]:
    """Detect sustained high-rate bursts of tiny read/write/socket syscalls."""
    if not baseline.ready(window.pid):
        return []
    base_rate = _base_rate(baseline, window.pid)
    if base_rate is None or base_rate <= 0.0:
        return []

    recent = window.last(SUSTAINED_SAMPLES)
    if len(recent) < SUSTAINED_SAMPLES:
        return []

    checked = [_storm_sample_metrics(s, base_rate) for s in recent]
    if any(item is None for item in checked):
        return []

    latest_rate, latest_fast_ratio, top_name = checked[-1]  # type: ignore[misc]
    latest_sample = recent[-1]
    ratio_vs_base = latest_rate / base_rate

    return [
        Finding(
            kind="syscall_storm",
            severity="warn",
            pid=window.pid,
            ts_ms=latest_sample.ts_ms,
            summary=(
                f"{latest_rate:.0f} syscalls/s ({ratio_vs_base:.1f}x baseline), "
                f"top syscall {top_name} ({latest_fast_ratio * 100:.0f}% <10us)"
            ),
            evidence=[
                Evidence("syscalls_per_s", round(latest_rate, 1), round(base_rate, 1), "calls/s"),
                Evidence("fast_syscall_share", round(latest_fast_ratio, 3), MIN_FAST_BUCKET_RATIO, "ratio"),
            ],
            fix=Fix(
                action="advice_only",
                target_pid=window.pid,
                params={"top_syscall": top_name},
                reversible=True,
                description="batch small writes (writev / larger buffers)",
            ),
            confidence=0.9,
        )
    ]
