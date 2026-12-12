"""Latency regression catch-all detector when no kernel cause metric is high (task D3.2)."""

from __future__ import annotations

from pitwall.baseline import METRICS, Baseline, metric_value
from pitwall.detectors import detector
from pitwall.detectors._common import is_high, make_evidence, sustained_window, threshold
from pitwall.model import Evidence, Finding, Fix
from pitwall.window import PidWindow

# Require 3 consecutive samples so single-interval tail spikes do not alert.
SUSTAINED_SAMPLES = 3
# Attach the top 3 other deviating metrics alongside msg.p99_us.
TOP_EVIDENCE_COUNT = 3
CONFIDENCE_DEFAULT = 0.6
# Kernel bottleneck metrics; if any is sustained-high, its dedicated detector owns the alert.
CAUSE_METRICS = (
    "runnable_delay_ms",
    "minor_page_faults_per_s",
    "major_page_faults_per_s",
    "cpu_migrations_per_s",
    "off_cpu_blocked_ms",
    "fsync_per_s",
    "syscalls_per_s",
    "voluntary_switches_per_s",
)


@detector("latency_regression")
def detect(window: PidWindow, baseline: Baseline, ctx: object) -> list[Finding]:
    """Detect sustained msg.p99_us regression when no kernel cause metric is elevated."""
    recent = sustained_window(window, baseline, SUSTAINED_SAMPLES)
    if recent is None:
        return []

    thresh = threshold(ctx)
    if not is_high(window.pid, recent, baseline, "msg.p99_us", thresh):
        return []

    if any(is_high(window.pid, recent, baseline, m, thresh) for m in CAUSE_METRICS):
        return []

    latest = recent[-1]
    ev_p99 = make_evidence(window.pid, latest, baseline, "msg.p99_us")
    if ev_p99 is None:
        return []

    ranked: list[tuple[float, str, Evidence]] = []
    for name in METRICS:
        if name == "msg.p99_us":
            continue
        val = metric_value(latest, name)
        sc = baseline.score(window.pid, name, val)
        if sc is None:
            continue
        ev = make_evidence(window.pid, latest, baseline, name)
        if ev is None:
            continue
        ranked.append((abs(sc), name, ev))

    ranked.sort(key=lambda item: (-item[0], item[1]))
    evidence = [ev_p99, *(item[2] for item in ranked[:TOP_EVIDENCE_COUNT])]

    return [
        Finding(
            kind="latency_regression",
            severity="warn",
            pid=window.pid,
            ts_ms=latest.ts_ms,
            summary=f"tail latency regression on pid {window.pid} with no obvious kernel bottleneck",
            evidence=evidence,
            fix=Fix(
                action="advice_only",
                target_pid=window.pid,
                params={"reason": "unexplained_latency"},
                reversible=True,
                description="p99 latency rose without a kernel bottleneck; inspect application logic, network, or upstream feed",
            ),
            confidence=CONFIDENCE_DEFAULT,
        )
    ]
