"""Launch mode must time a short command from the moment it is released.

Before the fix, the interval clock started only after the observer had seeded
RSS (a walk over every task on the machine, tens of ms), so a command that
finished in that time (market-data) was reported with interval_ms 0.
Needs root: loads BPF.

    sudo tools/test.sh --integration tests/integration/test_launch_interval.py
"""

import subprocess
import time
import unittest

from tests.helpers import ROOT, needs_root, read_jsonl

OBSERVER = ROOT / "bazel-bin" / "observer" / "observer"


@needs_root
class LaunchIntervalTest(unittest.TestCase):
    def run_short(self, seconds):
        t0 = time.monotonic()
        p = subprocess.run([str(OBSERVER), "-i", "1000", "--", "sleep", str(seconds)],
                           capture_output=True, text=True, timeout=20)
        wall_ms = (time.monotonic() - t0) * 1000
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = read_jsonl(p.stdout)
        samples = [x for x in lines if x["event"] == "sample"]
        self.assertEqual(len(samples), 1, lines)
        return samples[0], wall_ms

    def test_short_command_interval_covers_its_whole_run(self):
        # sleep 0.03 runs ~30 ms: the reported interval must include all of it.
        s, wall_ms = self.run_short(0.03)
        self.assertGreaterEqual(s["interval_ms"], 28)
        self.assertLessEqual(s["interval_ms"], wall_ms + 1)
        self.assertGreater(s["syscall_count"], 0)

    def test_interval_never_zero_for_a_command_that_ran(self):
        s, _ = self.run_short(0.005)
        self.assertGreaterEqual(s["interval_ms"], 5)


if __name__ == "__main__":
    unittest.main()
