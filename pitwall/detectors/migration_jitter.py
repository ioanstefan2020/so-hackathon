"""CPU migration jitter detector (task D3.2)."""

from __future__ import annotations

from pitwall.baseline import Baseline
from pitwall.detectors import detector
from pitwall.detectors._common import is_high, make_evidence, sustained_window, threshold
from pitwall.model import Evidence, Finding, Fix
from pitwall.window import PidWindow

# Require 3 consecutive samples so occasional scheduler balancing does not alert.
SUSTAINED_SAMPLES = 3
CONFIDENCE_DEFAULT = 0.85


@detector("migration_jitter")
def detect(window: PidWindow, baseline: Baseline, ctx: object) -> list[Finding]:
    """Detect sustained cross-CPU migrations accompanied by latency or runnable delay."""
    recent = sustained_window(window, baseline, SUSTAINED_SAMPLES)
    if recent is None:
        return []

    thresh = threshold(ctx)
    if not is_high(window.pid, recent, baseline, "cpu_migrations_per_s", thresh):
        return []

    msg_high = is_high(window.pid, recent, baseline, "msg.p99_us", thresh)
    delay_high = is_high(window.pid, recent, baseline, "runnable_delay_ms", thresh)
    if not (msg_high or delay_high):
        return []

    latest = recent[-1]
    evidence: list[Evidence] = []
    ev_mig = make_evidence(window.pid, latest, baseline, "cpu_migrations_per_s")
    if ev_mig is not None:
        evidence.append(ev_mig)
    if msg_high:
        ev_msg = make_evidence(window.pid, latest, baseline, "msg.p99_us")
        if ev_msg is not None:
            evidence.append(ev_msg)
    if delay_high:
        ev_delay = make_evidence(window.pid, latest, baseline, "runnable_delay_ms")
        if ev_delay is not None:
            evidence.append(ev_delay)
    if not evidence:
        return []

    return [
        Finding(
            kind="migration_jitter",
            severity="warn",
            pid=window.pid,
            ts_ms=latest.ts_ms,
            summary=f"frequent CPU migrations on pid {window.pid} degrading tail latency",
            evidence=evidence,
            fix=Fix(
                action="pin_cpu",
                target_pid=window.pid,
                params={"cpu": "current"},
                reversible=True,
                description=f"pin pid {window.pid} to its current CPU to stop cross-core migrations",
            ),
            confidence=CONFIDENCE_DEFAULT,
        )
    ]
