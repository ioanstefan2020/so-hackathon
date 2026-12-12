"""Unit tests for the Pitwall verify loop (task D4.2): pitwall/verify.py."""

from __future__ import annotations

import math
import unittest
from typing import Any

from pitwall.baseline import RobustBaseline
from pitwall.contracts import validate_action, validate_message
from pitwall.engine import Engine, EngineContext
from pitwall.fixer import Action, ActionResult
from pitwall.model import Culprit, Evidence, Finding, Fix, Sample
from pitwall.reader import read_file
from pitwall.window import PidWindow
from tests.helpers import ROOT

SAMPLES_DIR = ROOT / "tests" / "fixtures" / "samples"
TARGET_PID = 4242
BASE_TS = 1765300000


class FakeClock:
    """Deterministic injected clock."""

    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def _make_sample(
    sec: int,
    *,
    pid: int = TARGET_PID,
    runnable_delay_ms: float | None = 0.5,
    p99_us: float | None = 40.0,
) -> Sample:
    d: dict[str, Any] = {
        "v": 1,
        "timestamp": BASE_TS + sec,
        "ts_ms": (BASE_TS + sec) * 1000,
        "event": "sample",
        "pid": pid,
        "interval_ms": 1000,
        "syscall_count": 5000,
        "syscall_errors": 0,
        "unmatched_exits": 0,
        "start_failures": 0,
        "syscall_duration_histogram": [4980, 20, 0, 0, 0],
    }
    if runnable_delay_ms is not None:
        d["runnable_delay_ms"] = runnable_delay_ms
    if p99_us is not None:
        d["msg"] = {"count": 1000, "p50_us": 20, "p99_us": p99_us, "max_us": p99_us, "stale_ratio": 0.0}
    return Sample.from_dict(d)


def _make_finding(pid: int = TARGET_PID, metric: str = "runnable_delay_ms") -> Finding:
    return Finding(
        kind="cpu_contention",
        severity="warn",
        ts_ms=(BASE_TS + 42) * 1000,
        pid=pid,
        comm="md-net-consumer",
        summary="runnable delay",
        culprit=Culprit(4411, "backup-job"),
        evidence=[
            Evidence(metric, 100.0, 0.5, "ms"),
            Evidence("msg.p99_us", 3100.0, 40.0, "us"),
        ],
        fix=Fix("pin_cpu", pid, {"cpu": 7}, True, "move to idle CPU 7"),
        confidence=0.9,
    )


def _applied_result(finding_id: str = "cpu_contention:4242:1765300042000") -> ActionResult:
    return ActionResult(
        finding_id=finding_id,
        action="pin_cpu",
        status="applied",
        undo_token="pin_cpu:4242:0-23",
        dry_run=False,
        detail="pid 4242 -> CPU 7",
    )


class VerifyTest(unittest.TestCase):
    def test_synthetic_verdicts_improved_no_change_worse(self) -> None:
        from pitwall.verify import evaluate

        finding = _make_finding()
        applied = _applied_result()
        before = [_make_sample(s, runnable_delay_ms=100.0, p99_us=3000.0) for s in range(5)]
        undo_calls: list[str] = []

        def fake_undo(token: str) -> ActionResult:
            undo_calls.append(token)
            return ActionResult(
                finding_id=applied.finding_id,
                action=applied.action,
                status="undone",
                undo_token=token,
                detail="restored CPU affinity",
            )

        # Improved: 100 -> 50
        after_good = [_make_sample(10 + s, runnable_delay_ms=50.0, p99_us=40.0) for s in range(5)]
        res_good = evaluate(finding, applied, before, after_good, undo_fn=fake_undo)
        self.assertEqual(validate_action(res_good.to_dict()), [])
        self.assertEqual(res_good.verdict, "improved")
        self.assertEqual(res_good.status, "applied")
        self.assertIsNotNone(res_good.before)
        self.assertIsNotNone(res_good.after)
        self.assertEqual(res_good.before["runnable_delay_ms"], 100.0)
        self.assertEqual(res_good.after["runnable_delay_ms"], 50.0)
        self.assertEqual(undo_calls, [])

        # No change: 100 -> 85
        after_flat = [_make_sample(20 + s, runnable_delay_ms=85.0, p99_us=2500.0) for s in range(5)]
        res_flat = evaluate(finding, applied, before, after_flat, undo_fn=fake_undo)
        self.assertEqual(validate_action(res_flat.to_dict()), [])
        self.assertEqual(res_flat.verdict, "no_change")
        self.assertEqual(res_flat.status, "applied")
        self.assertEqual(undo_calls, [])

        # Worse: 100 -> 125 -> auto-undo called once
        after_worse = [_make_sample(30 + s, runnable_delay_ms=125.0, p99_us=4000.0) for s in range(5)]
        res_worse = evaluate(finding, applied, before, after_worse, undo_fn=fake_undo)
        self.assertEqual(validate_action(res_worse.to_dict()), [])
        self.assertEqual(res_worse.verdict, "worse")
        self.assertEqual(res_worse.status, "undone")
        self.assertEqual(undo_calls, [applied.undo_token])
        self.assertTrue("auto-undo" in res_worse.detail.lower() or "undone" in res_worse.detail.lower())

    def test_exact_boundaries_30pct_improved_and_10pct_worse(self) -> None:
        from pitwall.verify import evaluate

        finding = _make_finding()
        applied = _applied_result()

        cases = [
            (100.0, 70.0, "improved"),
            (100.0, 70.1, "no_change"),
            (100.0, 110.0, "worse"),
            (100.0, 109.9, "no_change"),
            (0.3, 0.33, "worse"),
            (1.0, 0.7, "improved"),
        ]
        for b_val, a_val, expected in cases:
            undo_calls: list[str] = []

            def fake_undo(tok: str, calls: list[str] = undo_calls) -> ActionResult:
                calls.append(tok)
                return ActionResult(
                    finding_id=applied.finding_id,
                    action=applied.action,
                    status="undone",
                    undo_token=tok,
                    detail="undone",
                )

            before = [_make_sample(s, runnable_delay_ms=b_val) for s in range(3)]
            after = [_make_sample(10 + s, runnable_delay_ms=a_val) for s in range(3)]
            res = evaluate(finding, applied, before, after, undo_fn=fake_undo)
            self.assertEqual(res.verdict, expected, f"{b_val} -> {a_val} gave {res.verdict}")
            if expected == "worse":
                self.assertEqual(undo_calls, [applied.undo_token])
            else:
                self.assertEqual(undo_calls, [])

    def test_nan_inf_and_missing_values_ignored(self) -> None:
        from pitwall.verify import evaluate

        finding = _make_finding()
        applied = _applied_result()
        before = [
            _make_sample(0, runnable_delay_ms=None),
            _make_sample(1, runnable_delay_ms=math.nan),
            _make_sample(2, runnable_delay_ms=100.0),
            _make_sample(3, runnable_delay_ms=math.inf),
            _make_sample(4, runnable_delay_ms=120.0),
            _make_sample(5, runnable_delay_ms=80.0),
        ]
        after = [
            _make_sample(10, runnable_delay_ms=math.nan),
            _make_sample(11, runnable_delay_ms=None),
            _make_sample(12, runnable_delay_ms=10.0),
            _make_sample(13, runnable_delay_ms=12.0),
            _make_sample(14, runnable_delay_ms=8.0),
        ]
        res = evaluate(finding, applied, before, after)
        self.assertEqual(validate_action(res.to_dict()), [])
        self.assertEqual(res.verdict, "improved")
        self.assertEqual(res.before["runnable_delay_ms"], 100.0)
        self.assertEqual(res.after["runnable_delay_ms"], 10.0)

        # All-missing / NaN after -> no_change with not enough data
        after_bad = [
            _make_sample(20, runnable_delay_ms=math.nan, p99_us=None),
            _make_sample(21, runnable_delay_ms=None, p99_us=math.nan),
            _make_sample(22, runnable_delay_ms=math.inf, p99_us=math.inf),
        ]
        res_bad = evaluate(finding, applied, before, after_bad)
        self.assertEqual(validate_action(res_bad.to_dict()), [])
        self.assertEqual(res_bad.verdict, "no_change")
        self.assertIn("not enough data", res_bad.detail.lower())

    def test_format_ratio_text(self) -> None:
        from pitwall.verify import format_ratio

        t1 = format_ratio(150.0, 100.0)
        self.assertIn("1.5×", t1)
        self.assertIn("faster", t1)

        t2 = format_ratio(3120.0, 40.0)
        self.assertIn("78×", t2)
        self.assertIn("faster", t2)
        self.assertEqual(format_ratio(3100.0, 40.0), "78× faster")

        self.assertEqual(format_ratio(100.0, 99.0), "less than 2% improvement")

        t4 = format_ratio(100.0, 150.0)
        self.assertIn("1.5×", t4)
        self.assertIn("slower", t4)

        self.assertEqual(format_ratio(100.0, 100.0), "no change")

    def test_insufficient_data_after_20s_timeout(self) -> None:
        from pitwall.verify import Verifier

        clock = FakeClock(float(BASE_TS + 10))
        undo_calls: list[str] = []

        def fake_undo(token: str) -> ActionResult:
            undo_calls.append(token)
            return ActionResult("x", "pin_cpu", "undone", undo_token=token)

        verifier = Verifier(before_s=10.0, after_s=10.0, timeout_s=20.0, min_samples=3, undo_fn=fake_undo, now=clock)
        win = PidWindow(TARGET_PID)
        for sec in range(10):
            win.append(_make_sample(sec, runnable_delay_ms=100.0))

        started = verifier.start(_make_finding(), _applied_result(), win)
        self.assertTrue(started)
        self.assertEqual(verifier.pending_count, 1)

        # Only 1 sample arrives after apply; advance clock to +15s -> still waiting
        clock.t = float(BASE_TS + 25)
        self.assertEqual(verifier.on_sample(_make_sample(25, runnable_delay_ms=10.0)), [])
        self.assertEqual(verifier.tick(now=clock.t), [])
        self.assertEqual(verifier.pending_count, 1)

        # Advance clock to +20s -> timeout resolves with no_change + not enough data
        clock.t = float(BASE_TS + 30)
        done = verifier.tick(now=clock.t)
        self.assertEqual(len(done), 1)
        res = done[0]
        self.assertEqual(validate_action(res.to_dict()), [])
        self.assertEqual(res.verdict, "no_change")
        self.assertIn("not enough data", res.detail.lower())
        self.assertEqual(undo_calls, [])
        self.assertEqual(verifier.pending_count, 0)

    def test_noisy_neighbor_full_engine_apply_verify_message_flow(self) -> None:
        clock = FakeClock(0.0)
        verified_events: list[tuple[ActionResult, dict[str, Any]]] = []
        undo_calls: list[str] = []

        def fake_apply(action: Action, dry_run: bool = False) -> ActionResult:
            return ActionResult(
                finding_id=action.finding_id,
                action=action.action,
                status="applied",
                undo_token="pin_cpu:4242:0-23",
                dry_run=dry_run,
                detail="pid 4242 -> CPU 7",
            )

        def fake_undo(token: str) -> ActionResult:
            undo_calls.append(token)
            return ActionResult("x", "pin_cpu", "undone", undo_token=token)

        eng = Engine(
            baseline=RobustBaseline(),
            ctx=EngineContext(now=clock, cooldown_s=60.0),
            on_verified=lambda res, msg: verified_events.append((res, msg)),
            audience="ops",
        )

        target_finding: Finding | None = None
        applied_fix = False
        for rec in read_file(SAMPLES_DIR / "noisy-neighbor.jsonl"):
            clock.t = rec.ts_ms / 1000.0
            emitted = eng.process(rec)
            for f in emitted:
                if f.kind == "cpu_contention" and target_finding is None:
                    target_finding = f
            # Apply right at end of noisy phase (sec 69) before after-fix calm phase (sec 70..99)
            if (
                not applied_fix
                and target_finding is not None
                and isinstance(rec, Sample)
                and rec.timestamp >= BASE_TS + 69
            ):
                res = eng.apply_fix(target_finding, apply_fn=fake_apply, undo_fn=fake_undo)
                self.assertEqual(res.status, "applied")
                applied_fix = True

        self.assertIsNotNone(target_finding)
        self.assertTrue(applied_fix)

        popped = eng.pop_verified()
        self.assertEqual(len(popped), 1)
        self.assertEqual(len(verified_events), 1)
        res, msg = popped[0]
        self.assertEqual(validate_action(res.to_dict()), [])
        self.assertEqual(validate_message(msg), [])
        self.assertEqual(res.verdict, "improved")
        self.assertIsNotNone(res.before)
        self.assertIsNotNone(res.after)
        self.assertGreater(res.before["runnable_delay_ms"], 100.0)
        self.assertLess(res.after["runnable_delay_ms"], 5.0)
        self.assertIn("× faster", res.detail)
        self.assertEqual(undo_calls, [])


if __name__ == "__main__":
    unittest.main()
