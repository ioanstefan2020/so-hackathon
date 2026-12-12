"""A finding that names a new culprit is not a repeat (engine cooldown).

Seen in a recorded noisy-neighbor run: a weak "another job shares its CPU"
finding (no culprit, advice only) fired during warm-up noise, and the 60 s
cooldown then hid the real one ("backup-job holds your CPU", with a Fix).
"""

import unittest

from tests.py.test_engine_skeleton import FakeClock, _sample_dict


def _finding(pid, culprit=None, action="pin_cpu"):
    from pitwall.model import Culprit, Evidence, Finding, Fix

    return Finding(
        kind="cpu_contention",
        severity="warn",
        pid=pid,
        comm="app",
        summary="test contention",
        evidence=[Evidence("runnable_delay_ms", 300.0, 0.5, "ms/s")],
        fix=Fix(action, pid, {}, action != "advice_only", "test"),
        confidence=0.9 if culprit else 0.6,
        culprit=Culprit(culprit, f"job-{culprit}") if culprit else None,
    )


class CulpritCooldownTest(unittest.TestCase):
    def _engine(self, box, clock):
        from pitwall.baseline import NullBaseline
        from pitwall.engine import Engine, EngineContext

        def det(window, baseline, ctx):
            return [_finding(window.pid, *box[0])]

        return Engine(baseline=NullBaseline(), detectors={"cpu_contention": det},
                      ctx=EngineContext(now=clock, cooldown_s=60.0))

    def test_named_culprit_after_unattributed_finding_is_emitted(self):
        from pitwall.model import Sample

        clock = FakeClock(100.0)
        box = [(None, "advice_only")]
        eng = self._engine(box, clock)
        self.assertEqual(len(eng.process(Sample.from_dict(_sample_dict(1)))), 1)
        box[0] = (4411, "pin_cpu")
        clock.t = 115.0
        out = eng.process(Sample.from_dict(_sample_dict(2)))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].culprit.pid, 4411)

    def test_same_culprit_is_still_deduplicated(self):
        from pitwall.model import Sample

        clock = FakeClock(100.0)
        box = [(4411, "pin_cpu")]
        eng = self._engine(box, clock)
        self.assertEqual(len(eng.process(Sample.from_dict(_sample_dict(1)))), 1)
        clock.t = 110.0
        self.assertEqual(eng.process(Sample.from_dict(_sample_dict(2))), [])

    def test_unattributed_after_named_culprit_stays_quiet(self):
        from pitwall.model import Sample

        clock = FakeClock(100.0)
        box = [(4411, "pin_cpu")]
        eng = self._engine(box, clock)
        eng.process(Sample.from_dict(_sample_dict(1)))
        box[0] = (None, "advice_only")
        clock.t = 110.0
        self.assertEqual(eng.process(Sample.from_dict(_sample_dict(2))), [])


if __name__ == "__main__":
    unittest.main()
