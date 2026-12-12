"""Observer counts syscalls correctly (D1.1). Needs root: loads BPF.

    sudo tools/test.sh --integration tests/integration/test_syscall_counts.py

Built on syscall-gen (I1.1), whose activity is known exactly. syscall-gen paces
itself with absolute-deadline sleeps, so each run also makes some pacing
syscalls of its own. The tests don't guess how many: they measure them with a
calibration run (`--kind fail` at the same rate, where every op is an error, so
count - errors = pacing) and subtract.

The first sample is always dropped: the observer may attach mid-interval or
mid-syscall (a syscall entered before attach exits "unmatched").
"""

import signal
import statistics
import subprocess
import time
import unittest

from tests.helpers import ROOT, needs_root, read_jsonl

OBSERVER = ROOT / "bazel-bin" / "observer" / "observer"
SYSCALL_GEN = ROOT / "bazel-bin" / "tests" / "fixtures" / "gen" / "syscall-gen"

try:
    from pitwall.contracts import validate_observer_line
except ImportError:  # I1.4 not merged yet
    validate_observer_line = None


def observe(target_cmd, seconds):
    """Start target_cmd, attach the observer for `seconds`, stop both.

    Returns all C1 lines the observer printed. The target is started first and
    must keep running longer than `seconds`.
    """
    target = subprocess.Popen([str(c) for c in target_cmd],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(0.2)  # let the target get past exec and into its loop
        assert target.poll() is None, f"target exited early: {target_cmd}"
        obs = subprocess.Popen([str(OBSERVER), str(target.pid)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        time.sleep(seconds)
        obs.send_signal(signal.SIGINT)
        out, err = obs.communicate(timeout=10)
        assert obs.returncode == 0, f"observer exit {obs.returncode}: {err}"
        assert target.poll() is None, "target ended before the observer stopped"
    finally:
        target.kill()
        target.wait()
    lines = read_jsonl(out) if out.strip() else []
    for line in lines:
        assert line["pid"] == target.pid, line
    return lines


def full_samples(lines):
    samples = [x for x in lines if x.get("event") == "sample"]
    return samples[1:]


def gen(kind, rate, duration, *extra):
    return [SYSCALL_GEN, "--kind", kind, "--rate", rate, "--duration", duration, *extra]


@needs_root
class SyscallCountsTest(unittest.TestCase):
    OBSERVE_S = 4.5  # -> 4 samples, 3 full ones after dropping the first

    @classmethod
    def setUpClass(cls):
        if not OBSERVER.exists():
            raise unittest.SkipTest(f"{OBSERVER} not built (bazel build //observer)")
        if not SYSCALL_GEN.exists():
            raise unittest.SkipTest(f"{SYSCALL_GEN} not built (task I1.1)")

    def run_gen(self, kind, rate, *extra):
        lines = observe(gen(kind, rate, int(self.OBSERVE_S) + 3, *extra), self.OBSERVE_S)
        samples = full_samples(lines)
        self.assertGreaterEqual(len(samples), 3, f"too few samples: {lines}")
        return lines, samples

    def assert_near(self, value, expected, tol, what):
        self.assertLessEqual(abs(value - expected), tol,
                             f"{what}: got {value}, expected {expected} ±{tol}")

    def test_getpid_rate_counted(self):
        # Calibration: same rate, every op fails, so count - errors = pacing.
        _, cal = self.run_gen("fail", 2000)
        pacing = statistics.median(s["syscall_count"] - s["syscall_errors"] for s in cal)

        _, samples = self.run_gen("getpid", 2000)
        for s in samples:
            self.assert_near(s["syscall_count"] - pacing, 2000, 100,
                             f"getpid syscalls/s (pacing {pacing} subtracted) in {s}")
            self.assertEqual(s["syscall_errors"], 0, s)

    def test_fail_errors_counted(self):
        _, samples = self.run_gen("fail", 500)
        for s in samples:
            self.assert_near(s["syscall_errors"], 500, 25, f"errors/s in {s}")

    def test_slow_sleeps_land_in_top_bucket(self):
        # Calibration: pacing sleeps at 20/s are long too (≥10 ms), count them.
        _, cal = self.run_gen("getpid", 20)
        pacing_slow = statistics.median(s["syscall_duration_histogram"][4] for s in cal)

        _, samples = self.run_gen("sleep", 20, "--sleep-us", 15000)
        for s in samples:
            hist = s["syscall_duration_histogram"]
            self.assert_near(hist[4] - pacing_slow, 20, 2,
                             f"≥10ms bucket (pacing {pacing_slow} subtracted) in {s}")

    def test_high_rate_no_lost_entries(self):
        _, samples = self.run_gen("getpid", 50000)
        for s in samples:
            self.assertEqual(s["unmatched_exits"], 0, s)
            self.assertEqual(s["start_failures"], 0, s)
            self.assertGreater(s["syscall_count"], 50000 * 0.9, s)

    def test_idle_process_is_quiet(self):
        lines = observe(["sleep", "100"], self.OBSERVE_S)
        samples = full_samples(lines)
        self.assertGreaterEqual(len(samples), 3, lines)
        for s in samples:
            self.assertLessEqual(s["syscall_count"], 2, s)

    def test_lines_follow_contract(self):
        lines, _ = self.run_gen("getpid", 1000)
        required = {"v": int, "timestamp": int, "ts_ms": int, "event": str, "pid": int,
                    "interval_ms": int, "syscall_count": int, "syscall_errors": int,
                    "unmatched_exits": int, "start_failures": int,
                    "syscall_duration_histogram": list}
        for line in lines:
            if line["event"] != "sample":
                continue
            for key, typ in required.items():
                self.assertIsInstance(line.get(key), typ, f"{key} in {line}")
            self.assertEqual(line["v"], 1)
            self.assertEqual(len(line["syscall_duration_histogram"]), 5)
            self.assertEqual(sum(line["syscall_duration_histogram"]), line["syscall_count"])
            self.assertEqual(line["timestamp"], line["ts_ms"] // 1000)
            self.assert_near(line["interval_ms"], 1000, 50, "interval_ms")
            if validate_observer_line is not None:
                self.assertEqual(validate_observer_line(line), [], line)


if __name__ == "__main__":
    unittest.main()
