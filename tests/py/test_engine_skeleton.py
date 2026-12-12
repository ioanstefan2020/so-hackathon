"""Unit tests for the Pitwall engine skeleton (task I3.1)."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import ROOT

CALM_FIXTURE = ROOT / "tests" / "fixtures" / "samples" / "calm.jsonl"


def _sample_dict(ts: int = 1765300001, pid: int = 4242, **extra) -> dict:
    d = {
        "v": 1,
        "timestamp": ts,
        "ts_ms": ts * 1000,
        "event": "sample",
        "pid": pid,
        "interval_ms": 1000,
        "syscall_count": 100,
        "syscall_errors": 0,
        "unmatched_exits": 0,
        "start_failures": 0,
        "syscall_duration_histogram": [100, 0, 0, 0, 0],
    }
    d.update(extra)
    return d


class FakeClock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


class EngineSkeletonTest(unittest.TestCase):
    def test_reader_tolerates_blank_garbage_unknown_and_truncated(self):
        from pitwall.model import Sample
        from pitwall.reader import ReaderStats, iter_records

        s1 = json.dumps(_sample_dict(1, future_field="ok"))
        s2 = json.dumps(_sample_dict(2, runnable_delay_ms=1.5))
        stream = io.StringIO(
            "\n"
            "not json at all\n"
            f"{s1}\n"
            "   \n"
            f"{s2}\n"
            '{"v":1,"timestamp":3,"event":"sam'
        )
        stats = ReaderStats()
        items = list(iter_records(stream, stats=stats))
        self.assertEqual(len(items), 2)
        self.assertTrue(all(isinstance(x, Sample) for x in items))
        self.assertEqual(items[0].timestamp, 1)
        self.assertEqual(items[1].runnable_delay_ms, 1.5)
        self.assertEqual(stats.valid, 2)
        self.assertEqual(stats.skipped, 2)

    def test_model_optional_fields_none_and_get_helper(self):
        from pitwall.model import Sample, get

        s_min = Sample.from_dict(_sample_dict(10))
        self.assertIsNone(s_min.msg)
        self.assertIsNone(s_min.runnable_delay_ms)
        self.assertIsNone(s_min.wait_culprits)
        self.assertIsNone(get(s_min, "msg.p99_us"))
        self.assertIsNone(get(s_min, "runnable_delay_ms"))

        s_full = Sample.from_dict(
            _sample_dict(11, msg={"count": 5, "p50_us": 10, "p99_us": 42, "max_us": 80, "stale_ratio": 0.0})
        )
        self.assertEqual(get(s_full, "msg.p99_us"), 42)
        self.assertEqual(get({"msg": {"p99_us": 99}}, "msg.p99_us"), 99)
        self.assertEqual(get(s_min, "msg.p99_us", -1), -1)

    def test_window_keeps_last_n_per_pid_isolated(self):
        from pitwall.model import Sample
        from pitwall.window import WindowStore

        store = WindowStore(maxlen=3)
        for ts in range(1, 6):
            store.push(Sample.from_dict(_sample_dict(ts, pid=100)))
        store.push(Sample.from_dict(_sample_dict(1, pid=200)))

        w100 = store.get(100)
        w200 = store.get(200)
        self.assertIsNotNone(w100)
        self.assertIsNotNone(w200)
        assert w100 is not None and w200 is not None
        self.assertEqual([s.timestamp for s in w100.last(10)], [3, 4, 5])
        self.assertEqual([s.timestamp for s in w100.last(2)], [4, 5])
        self.assertEqual([s.timestamp for s in w200.last(10)], [1])
        self.assertIsNone(store.get(999))

    def test_detector_registry_discover_and_duplicate_error(self):
        from pitwall.detectors import detector, discover, get_detectors

        with tempfile.TemporaryDirectory() as tmpdir:
            pkg_dir = Path(tmpdir) / "tmp_det_pkg"
            pkg_dir.mkdir()
            (pkg_dir / "__init__.py").write_text("")
            (pkg_dir / "sample_det.py").write_text(
                "from pitwall.detectors import detector\n"
                '@detector("test_tmp_kind")\n'
                "def detect(window, baseline, ctx):\n"
                "    return []\n"
            )
            sys.path.insert(0, tmpdir)
            try:
                discover(pkg_dir, package="tmp_det_pkg")
                reg = get_detectors()
                self.assertIn("test_tmp_kind", reg)

                with self.assertRaises(ValueError):
                    @detector("test_tmp_kind")
                    def dup_detect(window, baseline, ctx):
                        return []
            finally:
                sys.path.remove(tmpdir)
                for m in list(sys.modules):
                    if m == "tmp_det_pkg" or m.startswith("tmp_det_pkg."):
                        sys.modules.pop(m, None)
                from pitwall.detectors import unregister_detector

                unregister_detector("test_tmp_kind")

    def test_engine_cooldown_escalation_and_reset(self):
        from pitwall.baseline import NullBaseline
        from pitwall.engine import Engine, EngineContext
        from pitwall.model import Evidence, Finding, Fix, Sample

        clock = FakeClock(100.0)
        sev_box = ["warn"]

        def fake_detector(window, baseline, ctx):
            return [
                Finding(
                    kind="cpu_contention",
                    severity=sev_box[0],
                    pid=window.pid,
                    comm="app",
                    summary="test contention",
                    evidence=[Evidence("runnable_delay_ms", 300.0, 0.5, "ms/s")],
                    fix=Fix("pin_cpu", window.pid, {"cpu": 1}, True, "pin to cpu 1"),
                    confidence=0.9,
                )
            ]

        eng = Engine(
            baseline=NullBaseline(),
            detectors={"cpu_contention": fake_detector},
            ctx=EngineContext(now=clock, cooldown_s=60.0),
        )

        # 3 identical findings within 60 s -> 1 emitted
        out1 = eng.process(Sample.from_dict(_sample_dict(1)))
        clock.t = 110.0
        out2 = eng.process(Sample.from_dict(_sample_dict(2)))
        clock.t = 120.0
        out3 = eng.process(Sample.from_dict(_sample_dict(3)))
        self.assertEqual(len(out1), 1)
        self.assertEqual(out2, [])
        self.assertEqual(out3, [])

        # Severity rises warn -> critical inside cooldown -> emitted
        sev_box[0] = "critical"
        clock.t = 130.0
        out4 = eng.process(Sample.from_dict(_sample_dict(4)))
        self.assertEqual(len(out4), 1)
        self.assertEqual(out4[0].severity, "critical")

        # After cooldown -> emitted again
        sev_box[0] = "warn"
        clock.t = 200.0
        out5 = eng.process(Sample.from_dict(_sample_dict(5)))
        self.assertEqual(len(out5), 1)

    def test_cli_diagnose_calm_and_missing_file(self):
        proc = subprocess.run(
            [sys.executable, "-m", "pitwall", "diagnose", str(CALM_FIXTURE), "--json"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data, {"status": "ok", "findings": [], "messages": []})

        missing = ROOT / "tests" / "fixtures" / "samples" / "does-not-exist.jsonl"
        proc2 = subprocess.run(
            [sys.executable, "-m", "pitwall", "diagnose", str(missing)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc2.returncode, 2)
        self.assertTrue(proc2.stderr.strip())

    def test_terminal_output_formats_finding(self):
        from pitwall.model import Evidence, Finding, Fix
        from pitwall.output.terminal import format_finding

        f = Finding(
            kind="cpu_contention",
            severity="warn",
            ts_ms=1765300021000,
            pid=4242,
            comm="md-net-consumer",
            summary="runnable 31% of the time",
            evidence=[Evidence("runnable_delay_ms", 310.0, 0.5, "ms/s")],
            fix=Fix("pin_cpu", 4242, {"cpu": 7}, True, "move to idle CPU 7"),
            confidence=0.9,
        )
        text = format_finding(f)
        self.assertIn("cpu_contention", text)
        self.assertIn("4242", text)
        self.assertIn("move to idle CPU 7", text)


if __name__ == "__main__":
    unittest.main()
