"""Baseline learner: what "normal" looks like per (pid, metric), and how far a value is from it.

C1 Samples in → robust z-scores out. The Baseline protocol is what the engine and detectors use;
RobustBaseline (D3.1) is the real learner, NullBaseline the stub for tests.
"""

from __future__ import annotations

import json
import math
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from pitwall.model import Sample, get


@dataclass(frozen=True)
class Metric:
    """How to read one learned metric from a Sample, and its minimum scale."""

    source: str
    per_s: bool
    floor: float
    unit: str


# name: Metric(source, per_s, floor, unit)
# source: a dotted Sample path, or "top:a,b" = the summed counts of those syscalls in syscalls_top.
# per_s: divide by the interval in seconds (counts per interval become rates).
# floor: the smallest change that matters, added to the scale so a flat baseline (MAD 0)
#        doesn't turn tiny noise into huge scores. A change of 3 floors scores about 3.
METRICS: dict[str, Metric] = {
    "runnable_delay_ms": Metric("runnable_delay_ms", False, 0.2, "ms"),
    "off_cpu_runnable_ms": Metric("off_cpu_runnable_ms", False, 0.2, "ms"),
    "off_cpu_blocked_ms": Metric("off_cpu_blocked_ms", False, 5.0, "ms"),
    "cpu_percent": Metric("cpu_percent", False, 2.0, "%"),
    "syscall_count": Metric("syscall_count", False, 100.0, "calls"),
    "syscalls_per_s": Metric("syscall_count", True, 100.0, "calls/s"),
    "syscall_errors_per_s": Metric("syscall_errors", True, 5.0, "errors/s"),
    "fsync_per_s": Metric("top:fsync,fdatasync", True, 1.0, "calls/s"),
    "futex_per_s": Metric("top:futex", True, 50.0, "calls/s"),
    "context_switches_per_s": Metric("context_switches", True, 50.0, "switches/s"),
    "voluntary_switches_per_s": Metric("voluntary_switches", True, 50.0, "switches/s"),
    "involuntary_switches_per_s": Metric("involuntary_switches", True, 20.0, "switches/s"),
    "cpu_migrations_per_s": Metric("cpu_migrations", True, 5.0, "migrations/s"),
    "page_faults_per_s": Metric("page_faults", True, 50.0, "faults/s"),
    "minor_page_faults_per_s": Metric("minor_page_faults", True, 50.0, "faults/s"),
    "major_page_faults_per_s": Metric("major_page_faults", True, 1.0, "faults/s"),
    "rss_bytes": Metric("rss_bytes", False, float(1 << 20), "bytes"),
    "msg_per_s": Metric("msg.count", True, 50.0, "msgs/s"),
    "msg.p50_us": Metric("msg.p50_us", False, 5.0, "us"),
    "msg.p99_us": Metric("msg.p99_us", False, 20.0, "us"),
    "msg.max_us": Metric("msg.max_us", False, 50.0, "us"),
    "msg.stale_ratio": Metric("msg.stale_ratio", False, 0.01, "ratio"),
}

WARMUP_N = 30
# Slow drift: each calm sample pulls the median 2% of the way toward it (about 50 samples of memory).
ALPHA = 0.02
# A sample this far from normal (|score|) is not learned, so a bad state never becomes "normal".
LEARN_MAX_Z = 4.0
# MAD -> standard deviation for normal noise (the 1.4826 in the score).
MAD_TO_SIGMA = 1.4826
# Mean |deviation| -> MAD for normal noise (0.6745 / 0.7979): lets the MAD drift with the median.
ABS_DEV_TO_MAD = 0.8453
DEFAULT_PATH = Path.home() / ".cache" / "pitwall" / "baseline.json"
SNAPSHOT_VERSION = 1


class Baseline(Protocol):
    """Interface between the engine/detectors and the baseline learner (D3.1)."""

    def update(self, sample: Sample) -> None:
        """Incorporate a new interval sample into the baseline."""

    def ready(self, pid: int) -> bool:
        """Return True once enough calm samples exist to trust detections."""

    def get(self, pid: int, metric: str) -> float | None:
        """Return the learned baseline center for (pid, metric), or None."""

    def score(self, pid: int, metric: str, value: float | None) -> float | None:
        """Return robust z-score of value vs baseline, or None if unavailable."""


class NullBaseline:
    """Stub baseline: always ready, holds no historical statistics."""

    def update(self, sample: Sample) -> None:
        return None

    def ready(self, pid: int) -> bool:
        return True

    def get(self, pid: int, metric: str) -> float | None:
        return None

    def score(self, pid: int, metric: str, value: float | None) -> float | None:
        return None


def _number(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def metric_value(sample: Sample, metric: str) -> float | None:
    """Read one METRICS entry from a Sample; None when it wasn't measured."""
    m = METRICS.get(metric)
    if m is None:
        return None
    if m.source.startswith("top:"):
        top = sample.syscalls_top
        if top is None:
            return None
        names = set(m.source[4:].split(","))
        v = _number(sum(_number(e.get("count")) or 0.0 for e in top
                        if isinstance(e, dict) and e.get("name") in names))
    else:
        v = _number(get(sample, m.source))
    if v is None or not m.per_s:
        return v
    if sample.interval_ms <= 0:
        return None
    return v / (sample.interval_ms / 1000.0)


@dataclass
class _Stat:
    warm: list[float]
    median: float | None = None
    mad: float | None = None


class RobustBaseline:
    """Learns median + MAD per (pid, metric) and scores new values as robust z-scores."""

    def __init__(self, warmup_n: int = WARMUP_N, alpha: float = ALPHA,
                 learn_max_z: float = LEARN_MAX_Z) -> None:
        self.warmup_n = max(1, int(warmup_n))
        self.alpha = alpha
        self.learn_max_z = learn_max_z
        self._seen: dict[int, int] = {}
        self._stats: dict[int, dict[str, _Stat]] = {}

    def update(self, sample: Sample) -> None:
        pid = sample.pid
        self._seen[pid] = self._seen.get(pid, 0) + 1
        stats = self._stats.setdefault(pid, {})
        for name in METRICS:
            v = metric_value(sample, name)
            if v is None:
                continue
            st = stats.get(name)
            if st is None:
                st = stats[name] = _Stat(warm=[])
            self._learn(name, st, v)

    def _learn(self, name: str, st: _Stat, v: float) -> None:
        if st.median is None or st.mad is None:
            st.warm.append(v)
            if len(st.warm) >= self.warmup_n:
                st.median = statistics.median(st.warm)
                st.mad = statistics.median(abs(x - st.median) for x in st.warm)
                st.warm = []
            return
        dev = v - st.median
        if abs(dev / self._scale(name, st.mad)) >= self.learn_max_z:
            return
        st.median += self.alpha * dev
        st.mad += self.alpha * (ABS_DEV_TO_MAD * abs(dev) - st.mad)

    @staticmethod
    def _scale(name: str, mad: float) -> float:
        return MAD_TO_SIGMA * mad + METRICS[name].floor

    def _learned(self, pid: int, metric: str) -> _Stat | None:
        st = self._stats.get(pid, {}).get(metric)
        if st is None or st.median is None or st.mad is None:
            return None
        return st

    def ready(self, pid: int) -> bool:
        return self._seen.get(pid, 0) >= self.warmup_n

    def get(self, pid: int, metric: str) -> float | None:
        st = self._learned(pid, metric)
        return None if st is None else st.median

    def score(self, pid: int, metric: str, value: float | None) -> float | None:
        v = _number(value)
        st = self._learned(pid, metric)
        if v is None or st is None:
            return None
        return (v - st.median) / self._scale(metric, st.mad)

    def snapshot(self) -> dict[str, Any]:
        """Everything learned, as a JSON-ready dict."""
        pids: dict[str, Any] = {}
        for pid, seen in self._seen.items():
            pids[str(pid)] = {
                "seen": seen,
                "metrics": {name: {"warm": list(st.warm), "median": st.median, "mad": st.mad}
                            for name, st in self._stats.get(pid, {}).items()},
            }
        return {"version": SNAPSHOT_VERSION, "warmup_n": self.warmup_n, "alpha": self.alpha,
                "learn_max_z": self.learn_max_z, "pids": pids}

    def load(self, snap: dict[str, Any], remap: dict[int, int] | None = None) -> None:
        """Replace the learned state with a snapshot; remap old pid -> new pid (a restarted target)."""
        if snap.get("version") != SNAPSHOT_VERSION:
            raise ValueError(f"unsupported baseline snapshot version {snap.get('version')!r}")
        remap = remap or {}
        self.warmup_n = int(snap["warmup_n"])
        self.alpha = float(snap["alpha"])
        self.learn_max_z = float(snap["learn_max_z"])
        self._seen, self._stats = {}, {}
        for key, entry in snap["pids"].items():
            pid = remap.get(int(key), int(key))
            self._seen[pid] = int(entry["seen"])
            self._stats[pid] = {
                name: _Stat(warm=[float(x) for x in m["warm"]],
                            median=None if m["median"] is None else float(m["median"]),
                            mad=None if m["mad"] is None else float(m["mad"]))
                for name, m in entry["metrics"].items() if name in METRICS
            }

    def save(self, path: Path = DEFAULT_PATH) -> Path:
        """Write the snapshot as JSON (default ~/.cache/pitwall/baseline.json)."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.snapshot()))
        tmp.replace(path)
        return path

    @classmethod
    def from_file(cls, path: Path = DEFAULT_PATH,
                  remap: dict[int, int] | None = None) -> RobustBaseline | None:
        """Load a saved baseline, or None when there is no file yet."""
        try:
            snap = json.loads(Path(path).read_text())
        except FileNotFoundError:
            return None
        b = cls()
        b.load(snap, remap=remap)
        return b
