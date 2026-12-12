"""Unit tests for the baseline learner (D3.1): pitwall/baseline.py RobustBaseline.

What it must do (tasks/D3.1.md):
- per (pid, metric): warm-up of warmup_n samples, then median + MAD
- EWMA drift tracking of the median (alpha 0.02) only while the sample is not anomalous
- score = (value - median) / (1.4826 * MAD + floor), floor per metric
- ready(pid), get(pid, metric), snapshot() / load(), persisted under ~/.cache/pitwall/
"""

from __future__ import annotations

import json
import random
import tempfile
import unittest
from pathlib import Path

from pitwall import baseline as bl
from pitwall.baseline import RobustBaseline
from pitwall.engine import Engine, EngineContext
from pitwall.model import Sample
from pitwall.reader import read_file
from tests.helpers import ROOT

PID = 4242
WARMUP = 30
SAMPLES_DIR = ROOT / "tests" / "fixtures" / "samples"


def sample(i: int, pid: int = PID, interval_ms: int = 1000, syscall_count: int = 5000,
           **extra) -> Sample:
    d = {
        "v": 1, "timestamp": 1765300000 + i, "ts_ms": (1765300000 + i) * 1000,
        "event": "sample", "pid": pid, "interval_ms": interval_ms,
        "syscall_count": syscall_count, "syscall_errors": 0, "unmatched_exits": 0,
        "start_failures": 0, "syscall_duration_histogram": [syscall_count, 0, 0, 0, 0],
    }
    d.update(extra)
    return Sample.from_dict(d)


def feed(b: RobustBaseline, metric: str, values, start: int = 0, pid: int = PID) -> None:
    for i, v in enumerate(values):
        if metric.startswith("msg."):
            extra = {"msg": {"count": 1000, metric[4:]: v}}
        else:
            extra = {metric: v}
        b.update(sample(start + i, pid=pid, **extra))


def fixture_engine(name: str, base: RobustBaseline) -> list:
    eng = Engine(ctx=EngineContext(now=lambda: 0.0), baseline=base)
    return eng.run(read_file(SAMPLES_DIR / name))


class TestWarmup(unittest.TestCase):
    def test_default_warmup_is_30(self):
        self.assertEqual(RobustBaseline().warmup_n, WARMUP)

    def test_constant_series_ready_after_exactly_warmup_n(self):
        b = RobustBaseline()
        feed(b, "runnable_delay_ms", [1.5] * (WARMUP - 1))
        self.assertFalse(b.ready(PID), "ready one sample too early")
        self.assertIsNone(b.get(PID, "runnable_delay_ms"))
        self.assertIsNone(b.score(PID, "runnable_delay_ms", 1.5))
        feed(b, "runnable_delay_ms", [1.5], start=WARMUP - 1)
        self.assertTrue(b.ready(PID))
        self.assertEqual(b.get(PID, "runnable_delay_ms"), 1.5)
        self.assertEqual(b.score(PID, "runnable_delay_ms", 1.5), 0.0)

    def test_custom_warmup_n(self):
        b = RobustBaseline(warmup_n=5)
        feed(b, "cpu_percent", [10.0] * 5)
        self.assertTrue(b.ready(PID))

    def test_pids_are_independent(self):
        b = RobustBaseline()
        feed(b, "cpu_percent", [10.0] * WARMUP, pid=1)
        feed(b, "cpu_percent", [50.0] * 3, pid=2)
        self.assertTrue(b.ready(1))
        self.assertFalse(b.ready(2))
        self.assertIsNone(b.get(2, "cpu_percent"))
        self.assertEqual(b.get(1, "cpu_percent"), 10.0)


class TestScore(unittest.TestCase):
    def test_flat_baseline_tiny_change_stays_below_3(self):
        b = RobustBaseline()
        feed(b, "runnable_delay_ms", [0.4] * WARMUP)
        sc = b.score(PID, "runnable_delay_ms", 0.45)
        self.assertIsNotNone(sc)
        self.assertLess(sc, 3.0, f"MAD 0 + 0.05 ms change gave score {sc}: floor not applied")
        self.assertGreater(sc, 0.0)

    def test_floor_value_in_table(self):
        self.assertAlmostEqual(bl.METRICS["runnable_delay_ms"].floor, 0.2)

    def test_big_outlier_scores_above_10(self):
        rng = random.Random(7)
        b = RobustBaseline()
        feed(b, "runnable_delay_ms", [0.4 + rng.gauss(0, 0.03) for _ in range(WARMUP)])
        sc = b.score(PID, "runnable_delay_ms", 25.0)
        self.assertGreater(sc, 10.0, f"25 ms vs ~0.4 ms normal scored only {sc}")

    def test_score_is_signed(self):
        b = RobustBaseline()
        feed(b, "cpu_percent", [50.0] * WARMUP)
        self.assertLess(b.score(PID, "cpu_percent", 10.0), 0.0)

    def test_score_formula(self):
        b = RobustBaseline()
        feed(b, "cpu_percent", [10.0, 12.0, 14.0] * 10)
        floor = bl.METRICS["cpu_percent"].floor
        expected = (20.0 - 12.0) / (1.4826 * 2.0 + floor)
        self.assertAlmostEqual(b.score(PID, "cpu_percent", 20.0), expected, places=9)


class TestLearning(unittest.TestCase):
    def test_60s_anomaly_moves_median_less_than_5pct(self):
        rng = random.Random(11)
        b = RobustBaseline()
        feed(b, "runnable_delay_ms", [2.0 + rng.gauss(0, 0.1) for _ in range(WARMUP + 30)])
        before = b.get(PID, "runnable_delay_ms")
        feed(b, "runnable_delay_ms", [40.0 + rng.gauss(0, 2.0) for _ in range(60)],
             start=WARMUP + 30)
        after = b.get(PID, "runnable_delay_ms")
        self.assertLess(abs(after - before) / before, 0.05,
                        f"median moved {before:.3f} -> {after:.3f} during a 60 s anomaly")
        self.assertGreater(b.score(PID, "runnable_delay_ms", 40.0), 10.0,
                           "the anomaly was learned as normal")

    def test_slow_drift_is_followed(self):
        rng = random.Random(3)
        b = RobustBaseline()
        base = 100.0
        feed(b, "msg.p50_us", [base + rng.gauss(0, 1.0) for _ in range(WARMUP)])
        value = base
        for i in range(500):
            value = base * (1.0 + 0.005 * (i + 1))
            feed(b, "msg.p50_us", [value + rng.gauss(0, 1.0)], start=WARMUP + i)
        sc = b.score(PID, "msg.p50_us", value)
        self.assertLess(sc, 3.0, f"after a slow drift {base} -> {value:.0f} the score is {sc}")

    def test_gaussian_noise_false_positive_rate(self):
        rng = random.Random(1234)
        b = RobustBaseline()
        n, alarms = 20000, 0
        for i in range(WARMUP + n):
            v = 1.0 + rng.gauss(0, 0.25)
            b.update(sample(i, runnable_delay_ms=v))
            if i >= WARMUP:
                sc = b.score(PID, "runnable_delay_ms", v)
                if sc is not None and abs(sc) > 6.0:
                    alarms += 1
        self.assertLess(alarms / n, 0.005, f"{alarms}/{n} calm samples scored above 6")


class TestMissing(unittest.TestCase):
    def setUp(self):
        self.b = RobustBaseline()
        feed(self.b, "cpu_percent", [10.0] * WARMUP)

    def test_unknown_metric_is_none(self):
        self.assertIsNone(self.b.score(PID, "no_such_metric", 1.0))
        self.assertIsNone(self.b.get(PID, "no_such_metric"))

    def test_value_none_is_none(self):
        self.assertIsNone(self.b.score(PID, "cpu_percent", None))

    def test_metric_never_measured_is_none(self):
        self.assertIsNone(self.b.get(PID, "msg.p50_us"))
        self.assertIsNone(self.b.score(PID, "msg.p50_us", 20.0))
        self.assertIsNone(self.b.score(PID, "runnable_delay_ms", 1.0))

    def test_unknown_pid(self):
        self.assertFalse(self.b.ready(999))
        self.assertIsNone(self.b.get(999, "cpu_percent"))
        self.assertIsNone(self.b.score(999, "cpu_percent", 10.0))

    def test_sample_without_optional_fields_does_not_raise(self):
        self.b.update(sample(100))


class TestDerivedMetrics(unittest.TestCase):
    def test_rates_are_per_second(self):
        b = RobustBaseline(warmup_n=3)
        for i in range(3):
            b.update(sample(i, interval_ms=500, syscall_count=2500, cpu_migrations=10,
                            syscalls_top=[{"name": "fsync", "nr": 74, "count": 40,
                                           "errors": 0, "total_us": 9000, "max_us": 800},
                                          {"name": "fdatasync", "nr": 75, "count": 10,
                                           "errors": 0, "total_us": 900, "max_us": 90}]))
        self.assertAlmostEqual(b.get(PID, "syscalls_per_s"), 5000.0)
        self.assertAlmostEqual(b.get(PID, "syscall_count"), 2500.0)
        self.assertAlmostEqual(b.get(PID, "cpu_migrations_per_s"), 20.0)
        self.assertAlmostEqual(b.get(PID, "fsync_per_s"), 100.0)

    def test_fsync_absent_from_top_is_zero(self):
        b = RobustBaseline(warmup_n=3)
        for i in range(3):
            b.update(sample(i, syscalls_top=[{"name": "write", "nr": 1, "count": 9,
                                               "errors": 0, "total_us": 9, "max_us": 1}]))
        self.assertEqual(b.get(PID, "fsync_per_s"), 0.0)

    def test_fsync_without_top_is_not_measured(self):
        b = RobustBaseline(warmup_n=3)
        feed(b, "cpu_percent", [1.0] * 3)
        self.assertIsNone(b.get(PID, "fsync_per_s"))

    def test_zero_interval_skips_rates(self):
        b = RobustBaseline(warmup_n=1)
        b.update(sample(0, interval_ms=0))
        self.assertIsNone(b.get(PID, "syscalls_per_s"))


class TestPersistence(unittest.TestCase):
    def trained(self) -> RobustBaseline:
        rng = random.Random(5)
        b = RobustBaseline()
        for i in range(WARMUP + 40):
            b.update(sample(i, runnable_delay_ms=0.5 + rng.gauss(0, 0.05),
                            cpu_percent=20 + rng.gauss(0, 2),
                            msg={"count": 1000, "p50_us": 18 + rng.gauss(0, 1), "p99_us": 50}))
        feed(b, "cpu_percent", [30.0] * 5, pid=77)
        return b

    def test_snapshot_load_round_trip_gives_identical_scores(self):
        b1 = self.trained()
        snap = json.loads(json.dumps(b1.snapshot()))
        b2 = RobustBaseline()
        b2.load(snap)
        self.assertEqual(b2.warmup_n, b1.warmup_n)
        for pid in (PID, 77):
            self.assertEqual(b2.ready(pid), b1.ready(pid))
        for metric, v in (("runnable_delay_ms", 3.0), ("cpu_percent", 25.0),
                          ("msg.p50_us", 40.0), ("msg.p99_us", 50.0)):
            self.assertEqual(b2.score(PID, metric, v), b1.score(PID, metric, v), metric)
        nxt = sample(500, runnable_delay_ms=0.55, cpu_percent=21.0)
        b1.update(nxt)
        b2.update(nxt)
        self.assertEqual(b2.score(PID, "runnable_delay_ms", 0.6),
                         b1.score(PID, "runnable_delay_ms", 0.6))
        feed(b1, "cpu_percent", [30.0] * 25, pid=77)
        feed(b2, "cpu_percent", [30.0] * 25, pid=77)
        self.assertTrue(b2.ready(77))

    def test_save_and_load_file(self):
        b1 = self.trained()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sub" / "baseline.json"
            b1.save(path)
            b2 = RobustBaseline.from_file(path)
        self.assertEqual(b2.score(PID, "cpu_percent", 30.0), b1.score(PID, "cpu_percent", 30.0))

    def test_load_with_pid_remap(self):
        b1 = self.trained()
        b2 = RobustBaseline()
        b2.load(b1.snapshot(), remap={PID: 9001})
        self.assertTrue(b2.ready(9001))
        self.assertFalse(b2.ready(PID))
        self.assertEqual(b2.get(9001, "cpu_percent"), b1.get(PID, "cpu_percent"))

    def test_from_missing_file_is_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(RobustBaseline.from_file(Path(tmp) / "nope.json"))

    def test_default_path_is_under_cache_pitwall(self):
        self.assertEqual(bl.DEFAULT_PATH.parent, Path.home() / ".cache" / "pitwall")


class TestWithEngine(unittest.TestCase):
    def test_calm_fixture_gives_no_findings(self):
        found = fixture_engine("calm.jsonl", RobustBaseline())
        self.assertEqual(found, [], f"calm fixture fired: {[f.kind for f in found]}")

    def test_storm_fixture_detected_and_not_learned(self):
        base = RobustBaseline()
        found = fixture_engine("syscall-storm.jsonl", base)
        self.assertIn("syscall_storm", [f.kind for f in found])
        rate = base.get(PID, "syscalls_per_s")
        self.assertLess(abs(rate - 5000.0) / 5000.0, 0.05, f"storm learned: baseline {rate}/s")

    def test_satisfies_protocol(self):
        b: bl.Baseline = RobustBaseline()
        self.assertFalse(b.ready(PID))


if __name__ == "__main__":
    unittest.main()
