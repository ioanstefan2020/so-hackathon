"""Page fault storm detector with 10 s startup suppression (task D3.2)."""

from __future__ import annotations

from pitwall.baseline import Baseline
from pitwall.detectors import detector
from pitwall.detectors._common import is_high, make_evidence, sustained_window, threshold
from pitwall.model import Evidence, Finding, Fix
from pitwall.window import PidWindow

# Require 3 consecutive samples so isolated allocation spikes do not alert.
SUSTAINED_SAMPLES = 3
# Initial warm-up faults in the first 10 s after process start are normal demand paging.
STARTUP_GRACE_MS = 10_000
CONFIDENCE_WITH_LATENCY = 0.85
CONFIDENCE_NO_MSG = 0.6


@detector("page_fault_storm")
def detect(window: PidWindow, baseline: Baseline, ctx: object) -> list[Finding]:
    """Detect sustained minor/major page-fault storms after the 10 s startup window."""
    recent = sustained_window(window, baseline, SUSTAINED_SAMPLES)
    if recent is None:
        return []

    samples = window.samples
    if len(window) < window.maxlen and (samples[-1].ts_ms - samples[0].ts_ms) < STARTUP_GRACE_MS:
        return []

    thresh = threshold(ctx)
    minor_high = is_high(window.pid, recent, baseline, "minor_page_faults_per_s", thresh)
    major_high = is_high(window.pid, recent, baseline, "major_page_faults_per_s", thresh)
    if not (minor_high or major_high):
        return []

    if all(s.msg is None for s in recent):
        msg_high = False
        confidence = CONFIDENCE_NO_MSG
    else:
        msg_high = is_high(window.pid, recent, baseline, "msg.p99_us", thresh)
        if not msg_high:
            return []
        confidence = CONFIDENCE_WITH_LATENCY

    latest = recent[-1]
    evidence: list[Evidence] = []
    if minor_high:
        ev = make_evidence(window.pid, latest, baseline, "minor_page_faults_per_s")
        if ev is not None:
            evidence.append(ev)
    if major_high:
        ev = make_evidence(window.pid, latest, baseline, "major_page_faults_per_s")
        if ev is not None:
            evidence.append(ev)
    if msg_high:
        ev = make_evidence(window.pid, latest, baseline, "msg.p99_us")
        if ev is not None:
            evidence.append(ev)
    if not evidence:
        return []

    return [
        Finding(
            kind="page_fault_storm",
            severity="warn",
            pid=window.pid,
            ts_ms=latest.ts_ms,
            summary=f"sustained page fault storm on pid {window.pid}",
            evidence=evidence,
            fix=Fix(
                action="advice_only",
                target_pid=window.pid,
                params={"advice": "prefault_mlockall"},
                reversible=True,
                description="prefault memory, call mlockall, and reuse buffers",
            ),
            confidence=confidence,
        )
    ]
