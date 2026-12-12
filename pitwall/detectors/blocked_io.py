"""Blocked I/O detector: high off-CPU blocked time with blocking read/sync syscalls (task D3.2)."""

from __future__ import annotations

from pitwall.baseline import Baseline
from pitwall.detectors import detector, fsync_per_message
from pitwall.detectors._common import (
    is_high,
    make_evidence,
    sustained_window,
    threshold,
    top_syscall_name,
)
from pitwall.model import Evidence, Finding, Fix
from pitwall.window import PidWindow

# Require 3 consecutive samples so isolated I/O stalls do not alert.
SUSTAINED_SAMPLES = 3
# Blocking file/sync syscalls that park the thread off-CPU.
BLOCKED_IO_SYSCALLS = frozenset({"fsync", "fdatasync", "read", "pread64", "readv", "preadv"})
CONFIDENCE_DEFAULT = 0.8


@detector("blocked_io")
def detect(window: PidWindow, baseline: Baseline, ctx: object) -> list[Finding]:
    """Detect sustained off-CPU I/O blocking; yields to fsync_per_message when it fires."""
    recent = sustained_window(window, baseline, SUSTAINED_SAMPLES)
    if recent is None:
        return []

    thresh = threshold(ctx)
    if not is_high(window.pid, recent, baseline, "off_cpu_blocked_ms", thresh):
        return []

    top_names = [top_syscall_name(s) for s in recent]
    if not all(name in BLOCKED_IO_SYSCALLS for name in top_names):
        return []

    # Dedupe with the more specific fsync_per_message detector.
    if fsync_per_message.detect(window, baseline, ctx):
        return []

    latest = recent[-1]
    top_name = str(top_names[-1])
    evidence: list[Evidence] = []
    ev_blk = make_evidence(window.pid, latest, baseline, "off_cpu_blocked_ms")
    if ev_blk is not None:
        evidence.append(ev_blk)
    if is_high(window.pid, recent, baseline, "msg.p99_us", thresh):
        ev_msg = make_evidence(window.pid, latest, baseline, "msg.p99_us")
        if ev_msg is not None:
            evidence.append(ev_msg)
    if not evidence:
        return []

    return [
        Finding(
            kind="blocked_io",
            severity="warn",
            pid=window.pid,
            ts_ms=latest.ts_ms,
            summary=f"pid {window.pid} blocked off-CPU in {top_name}",
            evidence=evidence,
            fix=Fix(
                action="advice_only",
                target_pid=window.pid,
                params={"syscall": top_name},
                reversible=True,
                description=f"move blocking {top_name} I/O off the hot path (async I/O, buffering, or dedicated thread)",
            ),
            confidence=CONFIDENCE_DEFAULT,
        )
    ]
