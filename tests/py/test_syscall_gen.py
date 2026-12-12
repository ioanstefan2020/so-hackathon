"""Unit tests for tests/fixtures/gen/syscall-gen (task I1.1, no root)."""

from __future__ import annotations

import json
import os
import resource
import signal
import subprocess
import time
import unittest
from pathlib import Path

from tests.helpers import bazel_bin, needs_strace, run


def _parse_strace_c(stderr: str, syscall_name: str) -> tuple[int, int]:
    """Return (calls, errors) for `syscall_name` from `strace -f -c` output."""
    for line in stderr.splitlines():
        parts = line.split()
        if parts and parts[-1] == syscall_name:
            calls = int(parts[3])
            errors = int(parts[4]) if len(parts) >= 6 else 0
            return calls, errors
    return 0, 0


class SyscallGenTest(unittest.TestCase):
    BIN: Path

    @classmethod
    def setUpClass(cls):
        cls.BIN = bazel_bin("//tests/fixtures/gen:syscall-gen")

    @needs_strace
    def test_getpid_exact_count_and_rate(self):
        proc = run(
            [
                "strace",
                "-f",
                "-c",
                "-e",
                "trace=getpid",
                self.BIN,
                "--kind",
                "getpid",
                "--rate",
                "1000",
                "--duration",
                "2",
            ]
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout.strip())
        self.assertEqual(data["kind"], "getpid")
        ops = data["ops"]
        self.assertGreaterEqual(ops, 1900)
        self.assertLessEqual(ops, 2100)
        calls, errors = _parse_strace_c(proc.stderr, "getpid")
        self.assertEqual(calls, ops, f"strace calls={calls} != ops={ops}\n{proc.stderr}")
        self.assertEqual(errors, 0)

    @needs_strace
    def test_fail_reports_exact_close_errors(self):
        proc = run(
            [
                "strace",
                "-f",
                "-c",
                "-e",
                "trace=close",
                self.BIN,
                "--kind",
                "fail",
                "--rate",
                "400",
                "--duration",
                "1",
            ]
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout.strip())
        self.assertEqual(data["kind"], "fail")
        ops = data["ops"]
        self.assertGreaterEqual(ops, 350)
        _, errors = _parse_strace_c(proc.stderr, "close")
        self.assertEqual(errors, ops, f"strace errors={errors} != ops={ops}\n{proc.stderr}")

    def test_sleep_ops_and_wall_time(self):
        t0 = time.monotonic()
        proc = run(
            [
                self.BIN,
                "--kind",
                "sleep",
                "--sleep-us",
                "10000",
                "--rate",
                "20",
                "--duration",
                "1",
            ]
        )
        dt = time.monotonic() - t0
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout.strip())
        self.assertEqual(data["kind"], "sleep")
        self.assertGreaterEqual(data["ops"], 18)
        self.assertLessEqual(data["ops"], 22)
        self.assertGreaterEqual(dt, 0.8)
        self.assertLessEqual(dt, 1.3)

    def test_spin_burns_user_cpu(self):
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        proc = run([self.BIN, "--kind", "spin", "--duration", "1"])
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout.strip())
        self.assertEqual(data["kind"], "spin")
        utime = after.ru_utime - before.ru_utime
        self.assertGreaterEqual(utime, 0.8, f"expected >=0.8s user CPU, got {utime:.3f}s")

    def test_touch_triggers_minor_page_faults(self):
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        proc = run([self.BIN, "--kind", "touch", "--rate", "5000", "--duration", "1"])
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout.strip())
        self.assertEqual(data["kind"], "touch")
        ops = data["ops"]
        self.assertGreaterEqual(ops, 4000)
        minflt = after.ru_minflt - before.ru_minflt
        self.assertGreaterEqual(minflt, int(0.9 * ops), f"minflt={minflt}, ops={ops}")

    def test_comm_and_pin_while_running(self):
        p = subprocess.Popen(
            [
                str(self.BIN),
                "--kind",
                "sleep",
                "--sleep-us",
                "50000",
                "--rate",
                "10",
                "--duration",
                "3",
                "--comm",
                "backup-job",
                "--pin",
                "0",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            time.sleep(0.2)
            self.assertIsNone(p.poll(), "process exited prematurely")
            comm = Path(f"/proc/{p.pid}/comm").read_text().strip()
            self.assertEqual(comm, "backup-job")
            self.assertEqual(os.sched_getaffinity(p.pid), {0})
        finally:
            p.send_signal(signal.SIGTERM)
            out, err = p.communicate(timeout=5)
        self.assertEqual(p.returncode, 0, err)
        data = json.loads(out.strip())
        self.assertEqual(data["pid"], p.pid)

    def test_sigterm_exits_cleanly_with_json(self):
        p = subprocess.Popen(
            [str(self.BIN), "--kind", "getpid", "--rate", "200", "--duration", "10"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            time.sleep(0.35)
            p.send_signal(signal.SIGTERM)
            out, err = p.communicate(timeout=5)
        except Exception:
            p.kill()
            p.wait()
            raise
        self.assertEqual(p.returncode, 0, err)
        data = json.loads(out.strip())
        self.assertEqual(data["kind"], "getpid")
        self.assertGreater(data["ops"], 0)
        self.assertEqual(data["pid"], p.pid)

    def test_extra_kinds_and_threads(self):
        cpus = sorted(os.sched_getaffinity(0))
        cpu_pair = f"{cpus[0]},{cpus[-1]}"
        for args in (
            ["--kind", "hop", "--cpus", cpu_pair, "--rate", "20", "--duration", "1"],
            ["--kind", "write-small", "--rate", "500", "--duration", "1"],
            ["--kind", "fsync", "--rate", "40", "--duration", "1"],
            ["--kind", "getpid", "--rate", "500", "--duration", "1", "--threads", "2"],
        ):
            with self.subTest(args=args):
                proc = run([self.BIN, *args])
                self.assertEqual(proc.returncode, 0, proc.stderr)
                data = json.loads(proc.stdout.strip())
                self.assertGreater(data["ops"], 0)

    def test_bad_args_exit_1(self):
        for bad in (
            [],
            ["--kind", "nope"],
            ["--kind", "getpid", "--rate", "0"],
            ["--kind", "getpid", "--rate"],
            ["--kind", "getpid", "--duration", "-1"],
            ["--kind", "getpid", "--threads", "0"],
            ["--unknown"],
        ):
            with self.subTest(bad=bad):
                proc = run([self.BIN, *bad])
                self.assertEqual(proc.returncode, 1)
                self.assertTrue(proc.stderr.strip(), f"expected stderr for {bad}")


if __name__ == "__main__":
    unittest.main()
