"""CPU contention detector with culprit attribution (task D3.2)."""

from __future__ import annotations

import math
import os
from typing import Any

from pitwall.baseline import Baseline, metric_value
from pitwall.detectors import detector
from pitwall.detectors._common import (
    is_high,
    make_evidence,
    pick_idle_cpu,
    sustained_window,
    threshold,
)
from pitwall.model import Culprit, Evidence, Finding, Fix, Sample
from pitwall.window import PidWindow

# Require 3 consecutive samples so transient scheduler hiccups do not alert.
SUSTAINED_SAMPLES = 3
# One culprit must explain at least half of total runnable wait to be blamed.
DOMINANT_SHARE = 0.5
# >= 80% of runnable delay attributed to one culprit earns high confidence.
HIGH_CONFIDENCE_SHARE = 0.8
CONFIDENCE_HIGH = 0.9
CONFIDENCE_MEDIUM = 0.8
CONFIDENCE_SHARED = 0.6
# Nice adjustment offered as an alternative when pinning the victim isn't preferred.
CULPRIT_RENICE = 10


def _valid_culprits(sample: Sample) -> list[dict[str, Any]]:
    raw = sample.wait_culprits
    if not raw:
        return []
    out: list[dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        pid = entry.get("pid")
        wait_ms = entry.get("wait_ms")
        if isinstance(pid, bool) or not isinstance(pid, int) or pid < 1:
            continue
        if isinstance(wait_ms, bool) or not isinstance(wait_ms, (int, float)):
            continue
        wait_f = float(wait_ms)
        if not math.isfinite(wait_f) or wait_f <= 0.0:
            continue
        out.append(entry)
    return out


@detector("cpu_contention")
def detect(window: PidWindow, baseline: Baseline, ctx: object) -> list[Finding]:
    """Detect sustained runnable delay caused by CPU contention and blame the culprit."""
    recent = sustained_window(window, baseline, SUSTAINED_SAMPLES)
    if recent is None:
        return []

    thresh = threshold(ctx)
    if not is_high(window.pid, recent, baseline, "runnable_delay_ms", thresh):
        return []

    # Require non-empty wait_culprits on every sample so migration jitter doesn't match.
    per_sample_culprits = [_valid_culprits(s) for s in recent]
    if any(not entries for entries in per_sample_culprits):
        return []

    wait_by_pid: dict[int, float] = {}
    comm_by_pid: dict[int, str] = {}
    cpus_by_pid: dict[int, set[int]] = {}

    for entries in per_sample_culprits:
        for entry in entries:
            cpid = int(entry["pid"])
            wait_by_pid[cpid] = wait_by_pid.get(cpid, 0.0) + float(entry["wait_ms"])
            comm = entry.get("comm")
            if isinstance(comm, str) and comm:
                comm_by_pid[cpid] = comm
            elif cpid not in comm_by_pid:
                comm_by_pid[cpid] = f"pid-{cpid}"
            cpu = entry.get("cpu")
            if not isinstance(cpu, bool) and isinstance(cpu, int) and cpu >= 0:
                cpus_by_pid.setdefault(cpid, set()).add(cpu)

    delay_vals = [metric_value(s, "runnable_delay_ms") for s in recent]
    if any(v is None for v in delay_vals):
        return []
    total_runnable_ms = sum(float(v) for v in delay_vals if v is not None)
    if total_runnable_ms <= 0.0 or not wait_by_pid:
        return []

    top_pid, top_wait = min(wait_by_pid.items(), key=lambda kv: (-kv[1], kv[0]))
    top_comm = comm_by_pid[top_pid]
    share = top_wait / total_runnable_ms
    total_attributed = sum(wait_by_pid.values())
    attr_share = top_wait / total_attributed if total_attributed > 0.0 else 0.0
    # Long waits (>16 slices) overflow the BPF slice history; attribute if one culprit owns >=80% of captured wait.
    truncated_dominant = (
        share < DOMINANT_SHARE and total_attributed >= 5.0 and attr_share >= HIGH_CONFIDENCE_SHARE
    )
    effective_share = attr_share if truncated_dominant else share

    latest = recent[-1]
    latest_delay = float(delay_vals[-1])  # type: ignore[arg-type]

    evidence: list[Evidence] = []
    ev_delay = make_evidence(window.pid, latest, baseline, "runnable_delay_ms")
    if ev_delay is not None:
        evidence.append(ev_delay)
    ev_p99 = make_evidence(window.pid, latest, baseline, "msg.p99_us")
    if ev_p99 is not None:
        evidence.append(ev_p99)
    if not evidence:
        return []

    culprit: Culprit | None
    if effective_share >= DOMINANT_SHARE and top_pid == window.pid:
        culprit = None
        summary = f"self-contention: {latest_delay:.1f} ms/s runnable delay across target threads"
        fix = Fix(
            action="advice_only",
            target_pid=window.pid,
            params={"reason": "self_contention"},
            reversible=True,
            description="reduce thread count or pin busy worker threads to separate CPUs",
        )
        confidence = (
            CONFIDENCE_HIGH
            if not truncated_dominant and share >= HIGH_CONFIDENCE_SHARE
            else CONFIDENCE_MEDIUM
        )
    elif effective_share >= DOMINANT_SHARE:
        culprit = Culprit(pid=top_pid, comm=top_comm)
        avoid = sorted(cpus_by_pid.get(top_pid, set()))
        ncpus = int(getattr(ctx, "ncpus", None) or os.cpu_count() or 1)
        cpu = pick_idle_cpu(set(avoid), ncpus)
        alternatives: list[dict[str, Any]] = [
            {"action": "renice", "target_pid": top_pid, "params": {"nice": CULPRIT_RENICE}},
            {"action": "cap_cpu", "target_pid": top_pid, "params": {}},
        ]
        cpu_desc = ",".join(str(c) for c in avoid) if avoid else "shared"
        summary = f"runnable {latest_delay:.1f} ms/s; CPU {cpu_desc} held by {top_comm}"
        if cpu is not None:
            fix = Fix(
                action="pin_cpu",
                target_pid=window.pid,
                params={"cpu": cpu, "avoid_cpus": avoid, "alternatives": alternatives},
                reversible=True,
                description=f"move pid {window.pid} to idle CPU {cpu}",
            )
        else:
            fix = Fix(
                action="renice",
                target_pid=top_pid,
                params={"nice": CULPRIT_RENICE, "avoid_cpus": avoid, "alternatives": [alternatives[1]]},
                reversible=True,
                description=f"renice culprit {top_comm} (pid {top_pid}) to +{CULPRIT_RENICE}",
            )
        confidence = (
            CONFIDENCE_HIGH
            if not truncated_dominant and share >= HIGH_CONFIDENCE_SHARE
            else CONFIDENCE_MEDIUM
        )
    else:
        culprit = None
        summary = f"runnable {latest_delay:.1f} ms/s across {len(wait_by_pid)} competing processes (CPU oversubscribed)"
        fix = Fix(
            action="advice_only",
            target_pid=window.pid,
            params={"reason": "shared_contention"},
            reversible=True,
            description="machine is short of CPU; reduce concurrent background load or move workload",
        )
        confidence = CONFIDENCE_SHARED

    return [
        Finding(
            kind="cpu_contention",
            severity="warn",
            pid=window.pid,
            ts_ms=latest.ts_ms,
            summary=summary,
            culprit=culprit,
            evidence=evidence,
            fix=fix,
            confidence=confidence,
        )
    ]
