"""Observer runtime (D1.2): CLI, launch mode, several targets, exit detection,
precise intervals. Needs root: loads BPF.

    sudo tools/test.sh --integration tests/integration/test_observer_runtime.py

Targets are plain programs where any will do (dd = busy, tail -f = idle) so
most tests don't wait for syscall-gen (I1.1); the ones that need it skip.
"""

import os
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from tests.helpers import ROOT, needs_root, read_jsonl

OBSERVER = ROOT / "bazel-bin" / "observer" / "observer"
SYSCALL_GEN = ROOT / "bazel-bin" / "tests" / "fixtures" / "gen" / "syscall-gen"

try:
    from pitwall.contracts import validate_observer_line
except ImportError:  # I1.4 not merged yet
    validate_observer_line = None

BASE = {"v": int, "timestamp": int, "ts_ms": int, "event": str, "pid": int}
EVENTS = {"sample", "thread_start", "thread_exit", "slow_wait", "target_exit", "observer_start"}
BUSY = ["dd", "if=/dev/zero", "of=/dev/null", "bs=1"]
IDLE = ["tail", "-f", "/dev/null"]


def observer(*args, timeout=20):
    """Run the observer to completion; returns (rc, lines, stderr, seconds)."""
    t0 = time.monotonic()
    p = subprocess.run([str(OBSERVER), *map(str, args)], capture_output=True,
                       text=True, timeout=timeout)
    return p.returncode, read_jsonl(p.stdout) if p.stdout.strip() else [], p.stderr, \
        time.monotonic() - t0


def spawn(cmd):
    return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def samples(lines, pid=None):
    return [x for x in lines if x["event"] == "sample" and (pid is None or x["pid"] == pid)]


def events(lines, name):
    return [x for x in lines if x["event"] == name]


def free_pid():
    """A pid that no process has right now."""
    p = subprocess.Popen(["true"])
    p.wait()
    pid = p.pid
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return pid
        pid += 7919


@needs_root
class ObserverRuntimeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not OBSERVER.exists():
            raise unittest.SkipTest(f"{OBSERVER} not built (bazel build //observer)")

    def setUp(self):
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            p.kill()
            p.wait()

    def start(self, cmd):
        p = spawn(cmd)
        self.procs.append(p)
        time.sleep(0.1)
        self.assertIsNone(p.poll(), f"{cmd} exited early")
        return p

    def assert_c1(self, lines):
        self.assertTrue(lines, "no output")
        self.assertEqual(lines[0]["event"], "observer_start", lines[0])
        for line in lines:
            for key, typ in BASE.items():
                self.assertIsInstance(line.get(key), typ, f"{key} in {line}")
            self.assertEqual(line["v"], 1, line)
            self.assertIn(line["event"], EVENTS, line)
            self.assertEqual(line["timestamp"], line["ts_ms"] // 1000, line)
            if line["event"] == "sample":
                hist = line["syscall_duration_histogram"]
                self.assertEqual(len(hist), 5, line)
                self.assertEqual(sum(hist), line["syscall_count"], line)
            if line["event"] == "observer_start":
                self.assertIsInstance(line["targets"], list, line)
                self.assertIsInstance(line["interval_ms"], int, line)
                self.assertIsInstance(line["kernel"], str, line)
            if validate_observer_line is not None:
                self.assertEqual(validate_observer_line(line), [], line)

    # --- launch mode -------------------------------------------------------

    def test_launch_catches_startup_syscall_gen(self):
        if not SYSCALL_GEN.exists():
            self.skipTest("syscall-gen not built (task I1.1)")
        rc, lines, err, secs = observer("-i", 200, "--", SYSCALL_GEN, "--kind", "getpid",
                                        "--rate", 1000, "--duration", 1)
        self.assertEqual(rc, 0, err)
        self.assert_c1(lines)
        pid = lines[0]["targets"][0]
        self.assertGreater(samples(lines, pid)[0]["syscall_count"], 0, lines)
        self.assertEqual(len(events(lines, "target_exit")), 1, lines)
        self.assertLess(secs, 1 + 2 + 1, "observer must exit within 2 s of the target")

    def test_launch_short_command_is_not_missed(self):
        rc, lines, err, secs = observer("-i", 200, "--", "/bin/true")
        self.assertEqual(rc, 0, err)
        self.assert_c1(lines)
        pid = lines[0]["targets"][0]
        got = samples(lines, pid)
        self.assertTrue(got, f"no sample for a command shorter than one interval: {lines}")
        self.assertGreater(sum(s["syscall_count"] for s in got), 10, got)
        exits = events(lines, "target_exit")
        self.assertEqual([(e["pid"], e.get("exit_code")) for e in exits], [(pid, 0)])
        self.assertEqual(lines[-1]["event"], "target_exit")
        self.assertLess(secs, 3)

    def test_launch_reports_exit_code(self):
        rc, lines, err, _ = observer("-i", 200, "--", "sh", "-c", "exit 3")
        self.assertEqual(rc, 0, err)
        self.assertEqual(events(lines, "target_exit")[-1].get("exit_code"), 3, lines)

    def test_launch_drops_root_privileges(self):
        uid = os.environ.get("SUDO_UID")
        if not uid:
            self.skipTest("not run through sudo; nothing to drop to")
        with tempfile.TemporaryDirectory() as d:
            os.chmod(d, 0o777)
            out = Path(d) / "uid"
            rc, _, err, _ = observer("--", "sh", "-c", f"id -u > {out}")
            self.assertEqual(rc, 0, err)
            self.assertEqual(out.read_text().strip(), uid, "CMD must run as the sudo user")

    def test_launch_missing_command_exits_3(self):
        rc, _, err, _ = observer("--", "/nonexistent/no-such-cmd")
        self.assertEqual(rc, 3, err)
        self.assertTrue(err.strip(), "expected a message on stderr")

    def test_launch_child_stdout_stays_out_of_json(self):
        rc, lines, err, _ = observer("-i", 200, "--", "sh", "-c", "echo hello-from-child")
        self.assertEqual(rc, 0, err)
        self.assert_c1(lines)  # read_jsonl would already have failed on "hello"
        self.assertIn("hello-from-child", err)

    def test_process_tree_children_are_followed(self):
        # `; true` forces sh to fork dd instead of exec'ing it.
        script = "dd if=/dev/zero of=/dev/null bs=1 count=100000 2>/dev/null; true"
        rc, lines, err, _ = observer("-i", 200, "--", "sh", "-c", script)
        self.assertEqual(rc, 0, err)
        self.assert_c1(lines)
        parent = lines[0]["targets"][0]
        child = [s for s in samples(lines) if s["pid"] != parent]
        self.assertTrue(child, f"no sample for the forked dd: {lines}")
        # dd bs=1 count=100000: one read + one write per byte
        self.assertGreater(sum(s["syscall_count"] for s in child), 200000)
        self.assertEqual(len(events(lines, "target_exit")), 2, lines)

    # --- attaching to pids -------------------------------------------------

    def test_two_pids_one_sample_each_per_interval(self):
        a, b = self.start(BUSY), self.start(BUSY)
        rc, lines, err, _ = observer("-i", 200, "-d", 2, a.pid, b.pid)
        self.assertEqual(rc, 0, err)
        self.assert_c1(lines)
        self.assertEqual(lines[0]["targets"], [a.pid, b.pid])
        sa, sb = samples(lines, a.pid), samples(lines, b.pid)
        self.assertEqual({s["pid"] for s in samples(lines)}, {a.pid, b.pid})
        self.assertGreaterEqual(len(sa), 8, lines)
        self.assertEqual(len(sa), len(sb), lines)
        for s in sa + sb:
            self.assertGreater(s["syscall_count"], 0, s)

    def test_duration_stops_after_n_samples(self):
        p = self.start(IDLE)
        rc, lines, err, secs = observer("-d", 3, p.pid)
        self.assertEqual(rc, 0, err)
        self.assertIn(len(samples(lines)), (2, 3, 4), lines)
        self.assertGreater(secs, 2.5)
        self.assertLess(secs, 5)
        self.assertFalse(events(lines, "target_exit"), "target is still alive")

    def test_interval_is_precise(self):
        p = self.start(BUSY)
        rc, lines, err, _ = observer("-i", 200, "-d", 2, p.pid)
        self.assertEqual(rc, 0, err)
        got = samples(lines)
        self.assertGreaterEqual(len(got), 8, lines)
        for s in got:
            self.assertLessEqual(abs(s["interval_ms"] - 200), 20, s)
        # absolute deadlines: no drift across the run
        span = got[-1]["ts_ms"] - got[0]["ts_ms"]
        self.assertLessEqual(abs(span - 200 * (len(got) - 1)), 40, got)

    def test_target_killed_midrun(self):
        p = self.start(IDLE)
        obs = subprocess.Popen([str(OBSERVER), "-i", "200", str(p.pid)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        time.sleep(1)
        p.kill()
        p.wait()
        t0 = time.monotonic()
        out, err = obs.communicate(timeout=10)
        self.assertLess(time.monotonic() - t0, 2, "observer must exit within 2 s")
        self.assertEqual(obs.returncode, 0, err)
        lines = read_jsonl(out)
        self.assert_c1(lines)
        self.assertEqual(lines[-1]["event"], "target_exit", lines[-1])
        self.assertEqual(lines[-1]["pid"], p.pid)
        self.assertEqual(lines[-1].get("signal"), signal.SIGKILL, lines[-1])

    def test_one_of_two_targets_exits(self):
        a, b = self.start(IDLE), self.start(IDLE)
        obs = subprocess.Popen([str(OBSERVER), "-i", "200", "-d", "2", str(a.pid), str(b.pid)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        time.sleep(0.7)
        a.kill()
        a.wait()
        out, err = obs.communicate(timeout=10)
        self.assertEqual(obs.returncode, 0, err)
        lines = read_jsonl(out)
        self.assertEqual([e["pid"] for e in events(lines, "target_exit")], [a.pid])
        exit_at = next(i for i, x in enumerate(lines) if x["event"] == "target_exit")
        self.assertFalse(samples(lines[exit_at:], a.pid), "no samples after target_exit")
        self.assertGreater(len(samples(lines[exit_at:], b.pid)), 3, "b is still watched")

    # --- errors and output ---------------------------------------------------

    def test_nonexistent_pid_exits_3(self):
        rc, lines, err, _ = observer(free_pid())
        self.assertEqual(rc, 3, err)
        self.assertTrue(err.strip(), "expected a message on stderr")
        self.assertEqual(lines, [])

    def test_bad_flag_exits_1(self):
        rc, _, err, _ = observer("--no-such-flag", 1)
        self.assertEqual(rc, 1)
        self.assertTrue(err.strip())

    def test_output_file(self):
        p = self.start(IDLE)
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "out.jsonl"
            rc, lines, err, _ = observer("-i", 200, "-d", 1, "-o", out, p.pid)
            self.assertEqual(rc, 0, err)
            self.assertEqual(lines, [], "stdout must be empty with -o")
            written = read_jsonl(out)
        self.assert_c1(written)
        self.assertGreaterEqual(len(samples(written)), 4)

    def test_quiet_mode_is_silent(self):
        p = self.start(IDLE)
        rc, lines, err, _ = observer("-q", "-i", 200, "-d", 1, p.pid)
        self.assertEqual(rc, 0, err)
        self.assertEqual(err, "")
        self.assertTrue(samples(lines))


if __name__ == "__main__":
    unittest.main()
