"""Pitwall data model (C1 Samples/Events and C2 Findings) plus dotted path getter."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class Sample:
    """One C1 observer interval sample for a target PID."""

    v: int
    timestamp: int
    ts_ms: int
    pid: int
    interval_ms: int
    syscall_count: int
    syscall_errors: int
    unmatched_exits: int
    start_failures: int
    syscall_duration_histogram: list[int]
    syscalls_top: list[dict[str, Any]] | None = None
    cpu_time_ms: int | None = None
    cpu_percent: float | None = None
    context_switches: int | None = None
    voluntary_switches: int | None = None
    involuntary_switches: int | None = None
    runnable_delay_ms: float | None = None
    runnable_delay_histogram_us: list[int] | None = None
    off_cpu_blocked_ms: float | None = None
    off_cpu_runnable_ms: float | None = None
    cpu_migrations: int | None = None
    page_faults: int | None = None
    minor_page_faults: int | None = None
    major_page_faults: int | None = None
    rss_bytes: int | None = None
    wait_culprits: list[dict[str, Any]] | None = None
    msg: dict[str, Any] | None = None
    threads: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Sample:
        """Build a Sample from a C1 dict; absent optional fields are None."""
        return cls(
            v=int(d["v"]),
            timestamp=int(d["timestamp"]),
            ts_ms=int(d["ts_ms"]),
            pid=int(d["pid"]),
            interval_ms=int(d["interval_ms"]),
            syscall_count=int(d["syscall_count"]),
            syscall_errors=int(d["syscall_errors"]),
            unmatched_exits=int(d["unmatched_exits"]),
            start_failures=int(d["start_failures"]),
            syscall_duration_histogram=list(d["syscall_duration_histogram"]),
            syscalls_top=d.get("syscalls_top"),
            cpu_time_ms=d.get("cpu_time_ms"),
            cpu_percent=d.get("cpu_percent"),
            context_switches=d.get("context_switches"),
            voluntary_switches=d.get("voluntary_switches"),
            involuntary_switches=d.get("involuntary_switches"),
            runnable_delay_ms=d.get("runnable_delay_ms"),
            runnable_delay_histogram_us=d.get("runnable_delay_histogram_us"),
            off_cpu_blocked_ms=d.get("off_cpu_blocked_ms"),
            off_cpu_runnable_ms=d.get("off_cpu_runnable_ms"),
            cpu_migrations=d.get("cpu_migrations"),
            page_faults=d.get("page_faults"),
            minor_page_faults=d.get("minor_page_faults"),
            major_page_faults=d.get("major_page_faults"),
            rss_bytes=d.get("rss_bytes"),
            wait_culprits=d.get("wait_culprits"),
            msg=d.get("msg"),
            threads=d.get("threads"),
            raw=dict(d),
        )


@dataclass(frozen=True)
class Event:
    """Non-sample C1 observer event (observer_start, slow_wait, target_exit, etc.)."""

    v: int
    timestamp: int
    ts_ms: int
    event: str
    pid: int | None
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Event:
        """Build an Event from a parsed C1 dict."""
        return cls(
            v=int(d["v"]),
            timestamp=int(d["timestamp"]),
            ts_ms=int(d["ts_ms"]),
            event=str(d["event"]),
            pid=int(d["pid"]) if d.get("pid") is not None else 0,
            raw=dict(d),
        )


def get(obj: Any, path: str, default: Any = None) -> Any:
    """Resolve a dotted metric path on a Sample, Event, or nested dict."""
    cur = obj
    for part in path.split("."):
        if cur is None:
            return default
        if isinstance(cur, dict):
            cur = cur.get(part)
        else:
            cur = getattr(cur, part, None)
    return default if cur is None else cur


@dataclass(frozen=True)
class Evidence:
    """One measured metric + its baseline supporting a Finding."""

    metric: str
    value: float
    baseline: float
    unit: str


@dataclass(frozen=True)
class Culprit:
    """Process attributed with causing contention."""

    pid: int
    comm: str


@dataclass(frozen=True)
class Fix:
    """Safe, reversible remediation proposed by a detector."""

    action: str
    target_pid: int
    params: dict[str, Any]
    reversible: bool
    description: str


@dataclass(frozen=True)
class Impact:
    """Estimated latency and business cost attached by the impact model (D3.3)."""

    delay_ms_per_s: float
    # None when there is no per-message data (msg): not measured, never 0.
    stale_ratio: float | None = None
    est_cost_per_hour: float | None = None
    currency: str = "USD"
    assumption: str = ""


@dataclass(frozen=True)
class Finding:
    """Contract C2 finding emitted by a detector and enriched by impact."""

    kind: str
    severity: str
    evidence: list[Evidence]
    fix: Fix
    confidence: float
    pid: int = 0
    comm: str = ""
    summary: str = ""
    ts_ms: int = 0
    id: str = ""
    culprit: Culprit | None = None
    impact: Impact | None = None
    v: int = 1

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a contract C2 JSON-compatible dict."""
        d: dict[str, Any] = {
            "v": self.v,
            "id": self.id or f"{self.kind}:{self.pid}:{self.ts_ms}",
            "kind": self.kind,
            "severity": self.severity,
            "ts_ms": self.ts_ms,
            "pid": self.pid,
            "comm": self.comm or f"pid-{self.pid}",
            "summary": self.summary,
            "evidence": [asdict(e) for e in self.evidence],
            "fix": asdict(self.fix),
            "confidence": self.confidence,
        }
        if self.culprit is not None:
            d["culprit"] = asdict(self.culprit)
        if self.impact is not None:
            d["impact"] = {k: v for k, v in asdict(self.impact).items() if v is not None}
        return d
