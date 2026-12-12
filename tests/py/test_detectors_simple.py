"""Unit tests for simple detectors: syscall_storm and fsync_per_message (task I3.2)."""

from __future__ import annotations

import unittest

from pitwall.contracts import validate_finding
from pitwall.detectors import discover
from pitwall.engine import Engine, EngineContext
from pitwall.model import Sample
from pitwall.reader import read_file
from pitwall.window import PidWindow
from tests.helpers import ROOT

SAMPLES_DIR = ROOT / "tests" / "fixtures" / "samples"


class FakeBaseline:
    """Deterministic fake baseline implementing the pitwall.baseline.Baseline protocol."""

    def __init__(self, *, ready: bool = True, metrics: dict[str, float] | None = None) -> None:
        self._ready = ready
        self._metrics = dict(metrics or {"syscalls_per_s": 5000.0, "syscall_count": 5000.0})

    def update(self, sample: Sample) -> None:
        return None

    def ready(self, pid: int) -> bool:
        return self._ready

    def get(self, pid: int, metric: str) -> float | None:
        return self._metrics.get(metric)

    def score(self, pid: int, metric: str, value: float | None) -> float | None:
        if value is None or metric not in self._metrics:
            return None
        base = self._metrics[metric]
        return (value - base) / max(1.0, base * 0.05)


class SampleClock:
    """Clock synced to the latest Sample timestamp during replay."""

    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def _run_fixture(name: str, baseline: FakeBaseline) -> list:
    clock = SampleClock()
    detectors = discover()
    subset = {k: detectors[k] for k in ("syscall_storm", "fsync_per_message")}
    eng = Engine(
        baseline=baseline,
        detectors=subset,
        ctx=EngineContext(now=clock, cooldown_s=60.0),
    )
    findings = []
    for rec in read_file(SAMPLES_DIR / name):
        if isinstance(rec, Sample):
            clock.t = float(rec.timestamp)
        findings.extend(eng.process(rec))
    return findings


def _make_sample(
    ts: int,
    *,
    pid: int = 4242,
    interval_ms: int = 1000,
    syscall_count: int = 5000,
    hist: list[int] | None = None,
    syscalls_top: list[dict] | None = None,
    msg_count: int | None = 1000,
) -> Sample:
    d: dict = {
        "v": 1,
        "timestamp": ts,
        "ts_ms": ts * 1000,
        "event": "sample",
        "pid": pid,
        "interval_ms": interval_ms,
        "syscall_count": syscall_count,
        "syscall_errors": 0,
        "unmatched_exits": 0,
        "start_failures": 0,
        "syscall_duration_histogram": hist if hist is not None else [syscall_count, 0, 0, 0, 0],
    }
    if syscalls_top is not None:
        d["syscalls_top"] = syscalls_top
    if msg_count is not None:
        d["msg"] = {"count": msg_count, "p50_us": 20, "p99_us": 45, "max_us": 80, "stale_ratio": 0.0}
    return Sample.from_dict(d)


class SimpleDetectorsTest(unittest.TestCase):
    def test_syscall_storm_fixture_emits_single_finding_with_evidence(self):
        findings = _run_fixture("syscall-storm.jsonl", FakeBaseline())
        storms = [f for f in findings if f.kind == "syscall_storm"]
        self.assertEqual(len(storms), 1, f"expected 1 syscall_storm finding, got {storms}")
        f = storms[0]
        self.assertEqual(validate_finding(f.to_dict()), [])
        self.assertEqual(f.fix.action, "advice_only")
        self.assertIn("writev", f.fix.description)
        metrics = {e.metric: e for e in f.evidence}
        self.assertIn("syscalls_per_s", metrics)
        self.assertGreater(metrics["syscalls_per_s"].value, 20_000.0)
        self.assertEqual(metrics["syscalls_per_s"].baseline, 5000.0)

    def test_fsync_storm_fixture_emits_single_finding(self):
        findings = _run_fixture("fsync-storm.jsonl", FakeBaseline())
        fsyncs = [f for f in findings if f.kind == "fsync_per_message"]
        self.assertEqual(len(fsyncs), 1, f"expected 1 fsync_per_message finding, got {fsyncs}")
        f = fsyncs[0]
        self.assertEqual(validate_finding(f.to_dict()), [])
        self.assertEqual(f.fix.action, "advice_only")
        self.assertIn("group commit", f.fix.description)
        self.assertGreater(len(f.evidence), 0)

    def test_calm_and_startup_faults_produce_no_findings(self):
        for fixture in ("calm.jsonl", "startup-faults.jsonl"):
            findings = _run_fixture(fixture, FakeBaseline())
            self.assertEqual(findings, [], f"unexpected findings in {fixture}: {findings}")

    def test_syscall_storm_rate_and_multiplier_boundaries(self):
        from pitwall.detectors.syscall_storm import detect

        ctx = EngineContext()

        # 4.9x baseline (even when > 20,000/s) -> no finding
        win_below_mult = PidWindow(4242)
        for sec in range(3):
            win_below_mult.append(
                _make_sample(
                    100 + sec,
                    syscall_count=24_500,
                    hist=[24_000, 500, 0, 0, 0],
                    syscalls_top=[{"name": "write", "nr": 1, "count": 24_000, "errors": 0, "total_us": 50_000, "max_us": 5}],
                )
            )
        self.assertEqual(detect(win_below_mult, FakeBaseline(metrics={"syscalls_per_s": 5000.0}), ctx), [])

        # 5.1x baseline but <= 20,000/s (19,999/s vs 3,900/s baseline) -> no finding
        win_below_abs = PidWindow(4242)
        for sec in range(3):
            win_below_abs.append(
                _make_sample(
                    100 + sec,
                    syscall_count=19_999,
                    hist=[19_500, 499, 0, 0, 0],
                    syscalls_top=[{"name": "write", "nr": 1, "count": 19_500, "errors": 0, "total_us": 40_000, "max_us": 5}],
                )
            )
        self.assertEqual(detect(win_below_abs, FakeBaseline(metrics={"syscalls_per_s": 3900.0}), ctx), [])

        # 5.1x baseline AND 20,001/s -> 1 finding
        win_above = PidWindow(4242)
        for sec in range(3):
            win_above.append(
                _make_sample(
                    100 + sec,
                    syscall_count=20_001,
                    hist=[19_600, 401, 0, 0, 0],
                    syscalls_top=[{"name": "sendto", "nr": 44, "count": 19_600, "errors": 0, "total_us": 45_000, "max_us": 5}],
                )
            )
        out = detect(win_above, FakeBaseline(metrics={"syscalls_per_s": 3900.0}), ctx)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].kind, "syscall_storm")

    def test_fsync_per_message_boundaries_and_fdatasync(self):
        from pitwall.detectors.fsync_per_message import detect

        ctx = EngineContext()
        base = FakeBaseline()

        # 29% of interval -> no finding
        win_low_time = PidWindow(4242)
        for sec in range(3):
            win_low_time.append(
                _make_sample(
                    100 + sec,
                    syscall_count=1200,
                    syscalls_top=[{"name": "fdatasync", "nr": 75, "count": 600, "errors": 0, "total_us": 290_000, "max_us": 2000}],
                    msg_count=1000,
                )
            )
        self.assertEqual(detect(win_low_time, base, ctx), [])

        # 35% of interval + >= 200/s without msg field -> 1 finding
        win_ok = PidWindow(4242)
        for sec in range(3):
            win_ok.append(
                _make_sample(
                    100 + sec,
                    syscall_count=1200,
                    syscalls_top=[{"name": "fdatasync", "nr": 75, "count": 250, "errors": 0, "total_us": 350_000, "max_us": 2500}],
                    msg_count=None,
                )
            )
        out = detect(win_ok, base, ctx)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].kind, "fsync_per_message")

    def test_missing_syscalls_top_and_edge_cases_no_crash(self):
        from pitwall.detectors.fsync_per_message import detect as detect_fsync
        from pitwall.detectors.syscall_storm import detect as detect_storm

        ctx = EngineContext()
        base = FakeBaseline()

        # Stage-1 observer sample (no syscalls_top)
        win_stage1 = PidWindow(4242)
        for sec in range(3):
            win_stage1.append(
                _make_sample(100 + sec, syscall_count=50_000, hist=[49_000, 1000, 0, 0, 0], syscalls_top=None)
            )
        self.assertEqual(detect_storm(win_stage1, base, ctx), [])
        self.assertEqual(detect_fsync(win_stage1, base, ctx), [])

        # 2-sample blip -> no finding
        win_blip = PidWindow(4242)
        for sec in range(2):
            win_blip.append(
                _make_sample(
                    100 + sec,
                    syscall_count=50_000,
                    hist=[49_000, 1000, 0, 0, 0],
                    syscalls_top=[{"name": "write", "nr": 1, "count": 49_000, "errors": 0, "total_us": 100_000, "max_us": 5}],
                )
            )
        self.assertEqual(detect_storm(win_blip, base, ctx), [])

        # Baseline not ready -> no finding
        win_ready = PidWindow(4242)
        for sec in range(3):
            win_ready.append(
                _make_sample(
                    100 + sec,
                    syscall_count=50_000,
                    hist=[49_000, 1000, 0, 0, 0],
                    syscalls_top=[{"name": "write", "nr": 1, "count": 49_000, "errors": 0, "total_us": 100_000, "max_us": 5}],
                )
            )
        self.assertEqual(detect_storm(win_ready, FakeBaseline(ready=False), ctx), [])
        self.assertEqual(detect_fsync(win_ready, FakeBaseline(ready=False), ctx), [])

        # Zero interval_ms -> no crash
        win_zero = PidWindow(4242)
        for sec in range(3):
            win_zero.append(
                _make_sample(
                    100 + sec,
                    interval_ms=0,
                    syscall_count=50_000,
                    syscalls_top=[{"name": "fsync", "nr": 74, "count": 500, "errors": 0, "total_us": 500_000, "max_us": 1000}],
                )
            )
        self.assertEqual(detect_storm(win_zero, base, ctx), [])
        self.assertEqual(detect_fsync(win_zero, base, ctx), [])


if __name__ == "__main__":
    unittest.main()
