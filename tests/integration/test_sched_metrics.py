"""Scheduler metrics (D2.2): CPU time, switches, runnable delay, off-CPU
split, migrations, threads. Needs root: loads BPF.

    sudo tools/test.sh --integration tests/integration/test_sched_metrics.py

Driven by syscall-gen (I1.1), which makes known amounts of CPU and switching.
Rates are checked per second of each full interval (the first and last
intervals are partial and skipped).
"""

import os
import subprocess
import time
import unittest

from tests.helpers import ROOT, needs_root, read_jsonl

OBSERVER = ROOT / "bazel-bin" / "observer" / "observer"
SYSCALL_GEN = ROOT / "bazel-bin" / "tests" / "fixtures" / "gen" / "syscall-gen"
PIN_CPU = 2

SCHED_KEYS = {
    "cpu_time_ms": int, "cpu_percent": (int, float), "context_switches": int,
    "voluntary_switches": int, "involuntary_switches": int,
    "runnable_delay_ms": (int, float), "runnable_delay_histogram_us": list,
    "off_cpu_blocked_ms": (int, float), "off_cpu_runnable_ms": (int, float),
    "cpu_migrations": int,
}


def observe(*args, timeout=40):
    p = subprocess.run([str(OBSERVER), *map(str, args)], capture_output=True, text=True,
                       timeout=timeout)
    assert p.returncode == 0, f"observer exit {p.returncode}: {p.stderr}"
    return [x for x in read_jsonl(p.stdout) if x["event"] == "sample"]


def per_s(sample, key):
    return sample[key] * 1000.0 / sample["interval_ms"]


@needs_root
class SchedMetricsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not OBSERVER.exists():
            raise unittest.SkipTest(f"{OBSERVER} not built")
        if not SYSCALL_GEN.exists():
            raise unittest.SkipTest("syscall-gen not built (task I1.1)")
        if (os.cpu_count() or 1) <= PIN_CPU:
            raise unittest.SkipTest(f"needs at least {PIN_CPU + 1} CPUs")

    def gen(self, *args, duration=4):
        samples = observe("--", SYSCALL_GEN, *args, "--duration", duration)
        self.assert_shape(samples)
        full = samples[1:-1]
        self.assertTrue(full, f"no full interval in {samples}")
        return full

    def assert_shape(self, samples):
        self.assertTrue(samples)
        last_cpu = 0
        for s in samples:
            for k, typ in SCHED_KEYS.items():
                self.assertIsInstance(s.get(k), typ, f"{k} in {s}")
            self.assertEqual(len(s["runnable_delay_histogram_us"]), 5, s)
            self.assertEqual(s["context_switches"],
                             s["voluntary_switches"] + s["involuntary_switches"], s)
            for k in ("cpu_percent", "runnable_delay_ms", "off_cpu_blocked_ms",
                      "off_cpu_runnable_ms"):
                self.assertGreaterEqual(s[k], 0, f"{k} in {s}")
            # runnable delay is the runnable part of off-CPU time
            self.assertAlmostEqual(s["runnable_delay_ms"], s["off_cpu_runnable_ms"],
                                   delta=0.01, msg=s)
            # cumulative: never goes down
            self.assertGreaterEqual(s["cpu_time_ms"], last_cpu, s)
            last_cpu = s["cpu_time_ms"]

    def test_spin_alone_is_100_percent_no_wait(self):
        for s in self.gen("--kind", "spin", "--pin", PIN_CPU):
            self.assertAlmostEqual(s["cpu_percent"], 100, delta=10, msg=s)
            self.assertLess(per_s(s, "runnable_delay_ms"), 5, s)

    def test_two_spinners_on_one_cpu_share_it(self):
        other = subprocess.Popen([str(SYSCALL_GEN), "--kind", "spin", "--pin", str(PIN_CPU),
                                  "--duration", "8", "--comm", "noisy"],
                                 stdout=subprocess.DEVNULL)
        try:
            time.sleep(0.3)  # the neighbour is already running
            full = self.gen("--kind", "spin", "--pin", PIN_CPU)
        finally:
            other.terminate()
            other.wait(timeout=10)
        for s in full:
            self.assertAlmostEqual(s["cpu_percent"], 50, delta=10, msg=s)
            self.assertAlmostEqual(per_s(s, "runnable_delay_ms"), 500, delta=100, msg=s)
            self.assertGreater(s["involuntary_switches"], 0, s)

    def test_sleep_100_per_s_blocks_once_per_nanosleep(self):
        # Each "sleep" op is a nanosleep, then the pacing nanosleep: two
        # blocking calls per op, so 200 voluntary switches per second.
        for s in self.gen("--kind", "sleep", "--rate", 100):
            self.assertAlmostEqual(per_s(s, "voluntary_switches"), 200, delta=20, msg=s)
            sleeps = next(e["count"] for e in s["syscalls_top"]
                          if e["name"] == "clock_nanosleep")
            self.assertAlmostEqual(s["voluntary_switches"], sleeps, delta=0.1 * sleeps, msg=s)
            self.assertGreater(s["off_cpu_blocked_ms"], 500, s)  # mostly asleep
            self.assertLess(s["cpu_percent"], 20, s)

    def test_hop_50_per_s_is_50_migrations(self):
        for s in self.gen("--kind", "hop", "--cpus", f"1,{PIN_CPU}", "--rate", 50):
            self.assertAlmostEqual(per_s(s, "cpu_migrations"), 50, delta=10, msg=s)

    def test_four_spinning_threads_plus_main(self):
        full = self.gen("--kind", "spin", "--threads", 4, duration=3)
        for s in full:
            self.assertEqual(s.get("threads"), 5, s)  # 4 workers + main (joining)


if __name__ == "__main__":
    unittest.main()
