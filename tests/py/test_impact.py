"""Unit tests for the impact model (D3.3): pitwall/impact.py.

The formulas under test (also in docs/COMPONENTS.md "impact"):
- the window: the last RECENT_N (3) samples of the finding's pid
- seconds = sum(interval_ms) / 1000
- stale_ratio = message-weighted mean of msg.stale_ratio
- stale_ms_per_s = stale_ratio * 1000  (share of each second the price was stale)
- est_cost_per_hour = stale_ms_per_s * 3600 * usd_per_stale_ms * symbols
- delay_ms_per_s, with msg and a baseline that knows msg.p50_us:
      messages/s * max(0, weighted p50_us - baseline p50_us) / 1000
  otherwise: sum(runnable_delay_ms) / seconds
- no msg: stale_ratio and est_cost_per_hour are absent (None), never 0
"""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from pitwall import impact
from pitwall.contracts import validate_finding
from pitwall.model import Culprit, Evidence, Finding, Fix, Sample
from pitwall.window import PidWindow

PID = 4242


def sample(ts: int, interval_ms: int = 1000, **extra) -> Sample:
    d = {
        "v": 1, "timestamp": ts, "ts_ms": ts * 1000, "event": "sample", "pid": PID,
        "interval_ms": interval_ms, "syscall_count": 100, "syscall_errors": 0,
        "unmatched_exits": 0, "start_failures": 0,
        "syscall_duration_histogram": [100, 0, 0, 0, 0],
    }
    d.update(extra)
    return Sample.from_dict(d)


def window(*samples: Sample) -> PidWindow:
    w = PidWindow(PID)
    for s in samples:
        w.append(s)
    return w


def finding() -> Finding:
    return Finding(
        kind="cpu_contention", severity="warn",
        evidence=[Evidence("runnable_delay_ms", 310.0, 0.5, "ms/s")],
        fix=Fix("pin_cpu", PID, {"cpu": 7}, True, "move the feed handler to idle CPU 7"),
        confidence=0.9, pid=PID, comm="md-net-consumer", ts_ms=1765300021000,
        summary="runnable 31% of the time; CPU 3 held by backup-job",
        culprit=Culprit(4411, "backup-job"),
    )


def msg(count: int, p50_us: float, stale_ratio: float) -> dict:
    return {"count": count, "p50_us": p50_us, "p99_us": p50_us * 3,
            "max_us": p50_us * 5, "stale_ratio": stale_ratio}


class FakeBaseline:
    """Knows a fixed normal value per metric; ready unless told otherwise."""

    def __init__(self, values: dict[str, float], ready: bool = True):
        self.values = values
        self._ready = ready

    def update(self, sample):
        pass

    def ready(self, pid):
        return self._ready

    def get(self, pid, metric):
        return self.values.get(metric) if self._ready else None

    def score(self, pid, metric, value):
        return None


# A noisy window: 3 s, 3000 messages, 2.5% of them stale; plus an older calm
# sample that must be ignored (only the last 3 count).
NOISY = window(
    sample(1, runnable_delay_ms=0.5, msg=msg(1000, 20, 0.0)),
    sample(2, runnable_delay_ms=300.0, msg=msg(1000, 3000, 0.02)),
    sample(3, interval_ms=500, runnable_delay_ms=150.0, msg=msg(500, 3000, 0.05)),
    sample(4, interval_ms=1500, runnable_delay_ms=450.0, msg=msg(1500, 3000, 0.02)),
)


class ApplyTest(unittest.TestCase):
    def test_exact_arithmetic_with_msg_no_baseline(self):
        f = impact.apply(finding(), NOISY, impact.ImpactConfig())
        imp = f.impact
        self.assertIsNotNone(imp)
        # stale: (1000*0.02 + 500*0.05 + 1500*0.02) / 3000 = 75/3000 = 0.025
        self.assertAlmostEqual(imp.stale_ratio, 0.025)
        # 25 stale ms/s * 3600 * $0.10 * 1 symbol = $9,000/hour
        self.assertAlmostEqual(imp.est_cost_per_hour, 9000.0)
        # no baseline for msg latency: runnable delay (300+150+450) / 3 s
        self.assertAlmostEqual(imp.delay_ms_per_s, 300.0)
        self.assertEqual(imp.currency, "USD")
        self.assertIn("$0.10", imp.assumption)
        self.assertIn("3600", imp.assumption)
        # everything else in the finding is unchanged
        self.assertEqual(replace(f, impact=None), finding())

    def test_msg_latency_excess_when_baseline_knows_normal_latency(self):
        base = FakeBaseline({"msg.p50_us": 20.0})
        f = impact.apply(finding(), NOISY, impact.ImpactConfig(), baseline=base)
        # 1000 msgs/s, each (3000 - 20) us = 2.98 ms late -> 2980 ms/s
        self.assertAlmostEqual(f.impact.delay_ms_per_s, 2980.0)

    def test_baseline_not_ready_falls_back_to_runnable_delay(self):
        base = FakeBaseline({"msg.p50_us": 20.0}, ready=False)
        f = impact.apply(finding(), NOISY, impact.ImpactConfig(), baseline=base)
        self.assertAlmostEqual(f.impact.delay_ms_per_s, 300.0)

    def test_latency_below_normal_is_zero_excess(self):
        base = FakeBaseline({"msg.p50_us": 5000.0})
        f = impact.apply(finding(), NOISY, impact.ImpactConfig(), baseline=base)
        self.assertEqual(f.impact.delay_ms_per_s, 0.0)

    def test_no_msg_cost_absent_delay_present(self):
        w = window(sample(1, runnable_delay_ms=200.0), sample(2, runnable_delay_ms=400.0))
        f = impact.apply(finding(), w, impact.ImpactConfig())
        self.assertAlmostEqual(f.impact.delay_ms_per_s, 300.0)
        self.assertIsNone(f.impact.stale_ratio)
        self.assertIsNone(f.impact.est_cost_per_hour)
        self.assertTrue(f.impact.assumption)  # always says what it did
        d = f.to_dict()
        self.assertNotIn("est_cost_per_hour", d["impact"])
        self.assertNotIn("stale_ratio", d["impact"])
        self.assertEqual(validate_finding(d), [])

    def test_zero_delay_gives_impact_with_zeros(self):
        w = window(sample(1, runnable_delay_ms=0.0, msg=msg(1000, 20, 0.0)))
        f = impact.apply(finding(), w, impact.ImpactConfig())
        self.assertEqual(f.impact.delay_ms_per_s, 0.0)
        self.assertEqual(f.impact.stale_ratio, 0.0)
        self.assertEqual(f.impact.est_cost_per_hour, 0.0)
        self.assertEqual(validate_finding(f.to_dict()), [])

    def test_no_delay_data_at_all_is_zero_delay(self):
        # an old observer without scheduler fields and without msg
        f = impact.apply(finding(), window(sample(1)), impact.ImpactConfig())
        self.assertEqual(f.impact.delay_ms_per_s, 0.0)
        self.assertIsNone(f.impact.est_cost_per_hour)

    def test_zero_messages_is_not_a_division_by_zero(self):
        w = window(sample(1, runnable_delay_ms=10.0, msg=msg(0, 0, 0.0)))
        f = impact.apply(finding(), w, impact.ImpactConfig())
        self.assertEqual(f.impact.stale_ratio, 0.0)
        self.assertEqual(f.impact.est_cost_per_hour, 0.0)

    def test_empty_window_leaves_impact_unset(self):
        f = impact.apply(finding(), PidWindow(PID), impact.ImpactConfig())
        self.assertIsNone(f.impact)

    def test_config_changes_the_cost(self):
        cfg = impact.ImpactConfig(usd_per_stale_ms=0.5, symbols=4, currency="EUR")
        f = impact.apply(finding(), NOISY, cfg)
        # 25 * 3600 * 0.5 * 4
        self.assertAlmostEqual(f.impact.est_cost_per_hour, 180000.0)
        self.assertEqual(f.impact.currency, "EUR")
        self.assertIn("4 symbols", f.impact.assumption)

    def test_impact_validates_against_c2(self):
        f = impact.apply(finding(), NOISY, impact.ImpactConfig())
        self.assertEqual(validate_finding(f.to_dict()), [])

    def test_engine_hook(self):
        hook = impact.make_impact_fn(impact.ImpactConfig())
        f = hook(finding(), NOISY, FakeBaseline({}))
        self.assertAlmostEqual(f.impact.est_cost_per_hour, 9000.0)


class ConfigTest(unittest.TestCase):
    def write(self, d: str, text: str) -> Path:
        p = Path(d) / "pitwall.toml"
        p.write_text(text)
        return p

    def test_defaults(self):
        cfg = impact.ImpactConfig()
        self.assertEqual((cfg.usd_per_stale_ms, cfg.symbols, cfg.currency), (0.10, 1, "USD"))

    def test_file_overrides(self):
        with tempfile.TemporaryDirectory() as d:
            p = self.write(d, "[impact]\nusd_per_stale_ms = 0.25\nsymbols = 3\n")
            cfg = impact.load_config(p)
        self.assertEqual((cfg.usd_per_stale_ms, cfg.symbols, cfg.currency), (0.25, 3, "USD"))

    def test_search_order_first_found_wins(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            self.write(a, "[impact]\nsymbols = 2\n")
            self.write(b, "[impact]\nsymbols = 9\n")
            cfg = impact.load_config(search=[Path(a) / "pitwall.toml", Path(b) / "pitwall.toml"])
            self.assertEqual(cfg.symbols, 2)
            cfg = impact.load_config(search=[Path(a) / "nope.toml", Path(b) / "pitwall.toml"])
            self.assertEqual(cfg.symbols, 9)

    def test_nothing_found_is_defaults_quietly(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertNoLogs("pitwall.impact", level="WARNING"):
                cfg = impact.load_config(search=[Path(d) / "pitwall.toml"])
        self.assertEqual(cfg, impact.ImpactConfig())

    def test_default_search_is_repo_root_then_user_config(self):
        paths = impact.default_search()
        self.assertEqual(paths[0].name, "pitwall.toml")
        self.assertTrue((paths[0].parent / "pitwall").is_dir())  # the repo root
        self.assertEqual(paths[1], Path.home() / ".config" / "pitwall" / "pitwall.toml")

    def test_missing_explicit_file_warns_and_uses_defaults(self):
        with self.assertLogs("pitwall.impact", level="WARNING"):
            cfg = impact.load_config(Path("/nonexistent/pitwall.toml"))
        self.assertEqual(cfg, impact.ImpactConfig())

    def test_broken_toml_warns_and_uses_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            p = self.write(d, "[impact\nsymbols = = 3\n")
            with self.assertLogs("pitwall.impact", level="WARNING"):
                cfg = impact.load_config(p)
        self.assertEqual(cfg, impact.ImpactConfig())

    def test_bad_values_warn_and_keep_the_good_ones(self):
        with tempfile.TemporaryDirectory() as d:
            p = self.write(d, '[impact]\nusd_per_stale_ms = "cheap"\nsymbols = -2\n'
                              'currency = "EUR"\n')
            with self.assertLogs("pitwall.impact", level="WARNING"):
                cfg = impact.load_config(p)
        self.assertEqual((cfg.usd_per_stale_ms, cfg.symbols, cfg.currency), (0.10, 1, "EUR"))

    def test_unknown_keys_and_sections_are_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            p = self.write(d, "[other]\nx = 1\n[impact]\nsymbols = 5\nfuture = true\n")
            cfg = impact.load_config(p)
        self.assertEqual(cfg.symbols, 5)


class FormatTest(unittest.TestCase):
    def test_fmt_ms_units_and_boundaries(self):
        cases = [
            (0.0412, "0.04 ms"),
            (0.0, "0 ms"),
            (0.004, "4 µs"),
            (0.0094, "9 µs"),
            (0.0099, "0.01 ms"),    # 9.9 µs rounds to 10 µs = the next unit
            (0.01, "0.01 ms"),
            (0.999, "1.0 ms"),
            (3.14, "3.1 ms"),
            (9.96, "10 ms"),
            (310.4, "310 ms"),
            (999.6, "1.0 s"),
            (1234.0, "1.2 s"),
            (42000.0, "42 s"),
        ]
        for ms, want in cases:
            self.assertEqual(impact.fmt_ms(ms), want, ms)

    def test_fmt_ms_negative_and_nan_clamp_to_zero(self):
        self.assertEqual(impact.fmt_ms(-5.0), "0 ms")
        self.assertEqual(impact.fmt_ms(float("nan")), "0 ms")

    def test_fmt_money(self):
        cases = [
            (1263.4, "$1,263"),
            (1263.5, "$1,264"),       # half up, not to even
            (1234567.0, "$1,234,567"),
            (9000.0, "$9,000"),
            (12.0, "$12"),
            (4.2, "$4.20"),
            (0.0, "$0"),
            (-50.0, "$0"),
            (float("nan"), "$0"),
        ]
        for v, want in cases:
            self.assertEqual(impact.fmt_money(v), want, v)

    def test_fmt_money_other_currencies(self):
        self.assertEqual(impact.fmt_money(1263.4, "EUR"), "€1,263")
        self.assertEqual(impact.fmt_money(1263.4, "GBP"), "£1,263")
        self.assertEqual(impact.fmt_money(1263.4, "CHF"), "1,263 CHF")


if __name__ == "__main__":
    unittest.main()
