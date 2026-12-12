"""The "before" of a fix is the problem, not the calm before it (verify, D4.2).

Recorded noisy-neighbor run with --auto-fix: backup-job started at 40 s, the
finding came at 42 s and the fix right after. The old 10 s "before" window was
7 calm seconds + 3 bad ones, so its median was calm (3.3 ms) and a fix that
took the wait from ~180 ms to ~3 ms was reported as "no change".
"""

import unittest

from pitwall.window import PidWindow
from tests.py.test_verify import BASE_TS, TARGET_PID, FakeClock, _applied_result, _make_finding, _make_sample


class ProblemWindowTest(unittest.TestCase):
    def test_short_before_s_still_sees_the_problem(self):
        # The demo uses before_s=2; a fix 3 samples after the finding must still
        # be compared with the problem samples, not only the last 2 s.
        from pitwall.verify import Verifier

        clock = FakeClock(float(BASE_TS + 45))
        v = Verifier(before_s=2.0, after_s=10.0, min_samples=3, undo_fn=lambda t: None, now=clock)
        win = PidWindow(TARGET_PID)
        for sec, rd in [(39, 3.3), (40, 200.0), (41, 190.0), (42, 180.0), (43, 185.0), (44, 190.0), (45, 188.0)]:
            win.append(_make_sample(sec, runnable_delay_ms=rd))
        v.start(_make_finding(), _applied_result(), win)
        p = v._pending[-1]
        self.assertEqual([s.ts_ms // 1000 - BASE_TS for s in p.before_samples], [40, 41, 42, 43, 44, 45])

    def _run(self, delays_before, after_ms=2.9):
        from pitwall.verify import Verifier

        clock = FakeClock(float(BASE_TS + 42))
        v = Verifier(before_s=10.0, after_s=10.0, timeout_s=20.0, min_samples=3,
                     undo_fn=lambda t: None, now=clock)
        win = PidWindow(TARGET_PID)
        for sec, rd in delays_before:
            win.append(_make_sample(sec, runnable_delay_ms=rd))
        self.assertTrue(v.start(_make_finding(), _applied_result(), win))
        done = []
        for sec in range(43, 56):
            clock.t = float(BASE_TS + sec)
            done += v.on_sample(_make_sample(sec, runnable_delay_ms=after_ms))
        self.assertEqual(len(done), 1)
        return done[0]

    def test_fix_right_after_detection_is_measured_against_the_problem(self):
        calm = [(s, 3.3) for s in range(30, 40)]
        res = self._run(calm + [(40, 7.7), (41, 186.3), (42, 179.9)])
        self.assertEqual(res.verdict, "improved")
        self.assertGreater(res.before["runnable_delay_ms"], 100.0)
        self.assertLess(res.after["runnable_delay_ms"], 5.0)

    def test_problem_longer_than_before_s_is_all_bad(self):
        res = self._run([(s, 300.0) for s in range(20, 43)])
        self.assertEqual(res.verdict, "improved")
        self.assertAlmostEqual(res.before["runnable_delay_ms"], 300.0)

    def test_no_samples_in_problem_period_falls_back_to_before_window(self):
        # Samples older than the finding only (as in the timeout test): old rule.
        res = self._run([(s, 100.0) for s in range(30, 36)], after_ms=10.0)
        self.assertEqual(res.verdict, "improved")
        self.assertAlmostEqual(res.before["runnable_delay_ms"], 100.0)


if __name__ == "__main__":
    unittest.main()
