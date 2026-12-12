"""Lock contention detector: futex dominating syscall time + high voluntary switches (task D3.2)."""

from __future__ import annotations

from pitwall.baseline import Baseline
from pitwall.detectors import detector
from pitwall.detectors._common import (
    is_high,
    make_evidence,
    sustained_window,
    threshold,
    top_syscall_name,
)
from pitwall.model import Evidence, Finding, Fix
from pitwall.window import PidWindow

# Require 3 consecutive samples so brief lock bursts do not alert.
SUSTAINED_SAMPLES = 3
LOCK_SYSCALL = "futex"
CONFIDENCE_DEFAULT = 0.8


@detector("lock_contention")
def detect(window: PidWindow, baseline: Baseline, ctx: object) -> list[Finding]:
    """Detect sustained user-space lock contention (futex top syscall + voluntary switches)."""
    recent = sustained_window(window, baseline, SUSTAINED_SAMPLES)
    if recent is None:
        return []

    if not all(top_syscall_name(s) == LOCK_SYSCALL for s in recent):
        return []

    thresh = threshold(ctx)
    if not is_high(window.pid, recent, baseline, "voluntary_switches_per_s", thresh):
        return []

    latest = recent[-1]
    evidence: list[Evidence] = []
    ev_sw = make_evidence(window.pid, latest, baseline, "voluntary_switches_per_s")
    if ev_sw is not None:
        evidence.append(ev_sw)
    ev_futex = make_evidence(window.pid, latest, baseline, "futex_per_s")
    if ev_futex is not None:
        evidence.append(ev_futex)
    if not evidence:
        return []

    return [
        Finding(
            kind="lock_contention",
            severity="warn",
            pid=window.pid,
            ts_ms=latest.ts_ms,
            summary=f"lock contention on pid {window.pid}: futex top syscall with elevated voluntary switches",
            evidence=evidence,
            fix=Fix(
                action="advice_only",
                target_pid=window.pid,
                params={"syscall": LOCK_SYSCALL},
                reversible=True,
                description="reduce lock contention: shrink critical sections, shard locks, or use lock-free queues",
            ),
            confidence=CONFIDENCE_DEFAULT,
        )
    ]
