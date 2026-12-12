"""fsync-per-message detector: frequent fsync/fdatasync dominating interval time (task I3.2)."""

from __future__ import annotations

from pitwall.baseline import Baseline
from pitwall.detectors import detector
from pitwall.model import Evidence, Finding, Fix, Sample
from pitwall.window import PidWindow

# Require 3 consecutive samples so isolated checkpoint flushes do not alert.
SUSTAINED_SAMPLES = 3
# Trigger when fsync count is at least half of processed messages or >= 200/s.
MIN_MSG_RATIO = 0.5
MIN_FSYNC_PER_S = 200.0
# Trigger only when fsync/fdatasync consumes >30% of the sample wall interval.
MIN_INTERVAL_TIME_SHARE = 0.30
SYNC_SYSCALLS = frozenset({"fsync", "fdatasync"})


def _fsync_sample_metrics(sample: Sample) -> tuple[str, float, float] | None:
    if sample.interval_ms <= 0 or not sample.syscalls_top:
        return None

    sync_entries = [e for e in sample.syscalls_top if e.get("name") in SYNC_SYSCALLS]
    if not sync_entries:
        return None

    best = max(sync_entries, key=lambda e: float(e.get("total_us", 0)))
    name = str(best.get("name", "fsync"))
    count = sum(int(e.get("count", 0)) for e in sync_entries)
    total_us = sum(float(e.get("total_us", 0)) for e in sync_entries)

    interval_s = sample.interval_ms / 1000.0
    rate = count / interval_s
    msg_count = sample.msg.get("count") if isinstance(sample.msg, dict) else None
    high_vs_msgs = (
        isinstance(msg_count, (int, float))
        and not isinstance(msg_count, bool)
        and msg_count > 0
        and count >= MIN_MSG_RATIO * float(msg_count)
    )
    if not (high_vs_msgs or rate >= MIN_FSYNC_PER_S):
        return None

    time_share = total_us / (sample.interval_ms * 1000.0)
    if time_share <= MIN_INTERVAL_TIME_SHARE:
        return None

    return (name, rate, time_share)


@detector("fsync_per_message")
def detect(window: PidWindow, baseline: Baseline, ctx: object) -> list[Finding]:
    """Detect sustained fsync/fdatasync stalls aligned with message rate."""
    if not baseline.ready(window.pid):
        return []

    recent = window.last(SUSTAINED_SAMPLES)
    if len(recent) < SUSTAINED_SAMPLES:
        return []

    checked = [_fsync_sample_metrics(s) for s in recent]
    if any(item is None for item in checked):
        return []

    name, latest_rate, latest_share = checked[-1]  # type: ignore[misc]
    latest_sample = recent[-1]
    base_rate = baseline.get(window.pid, "fsync_per_s")
    base_val = round(base_rate, 1) if base_rate is not None else 0.0

    return [
        Finding(
            kind="fsync_per_message",
            severity="warn",
            pid=window.pid,
            ts_ms=latest_sample.ts_ms,
            summary=f"{name} at {latest_rate:.0f}/s taking {latest_share * 100:.0f}% of interval",
            evidence=[
                Evidence("fsync_per_s", round(latest_rate, 1), base_val, "calls/s"),
                Evidence("fsync_time_share", round(latest_share, 3), 0.0, "ratio"),
            ],
            fix=Fix(
                action="advice_only",
                target_pid=window.pid,
                params={"syscall": name},
                reversible=True,
                description="group commit: fsync every N messages or every 5 ms",
            ),
            confidence=0.9,
        )
    ]
