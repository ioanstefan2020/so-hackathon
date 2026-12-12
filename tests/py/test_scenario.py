"""Unit tests for tools/scenario.sh (task I2.1, no root)."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
import unittest
from pathlib import Path

from tests.helpers import ROOT, run

SCENARIO_SH = ROOT / "tools" / "scenario.sh"


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    stat_p = Path(f"/proc/{pid}/stat")
    if stat_p.exists():
        parts = stat_p.read_text().rsplit(")", 1)[-1].split()
        if parts and parts[0] == "Z":
            return False
    return True


def _wait_dead(pids: list[int], timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not any(_pid_alive(p) for p in pids):
            return
        time.sleep(0.05)
    still = [p for p in pids if _pid_alive(p)]
    raise AssertionError(f"orphan pids still alive: {still}")


class ScenarioKitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        subprocess.run(
            [
                "bazel",
                "build",
                "//feed/...",
                "//tests/fixtures/gen:syscall-gen",
                "//market-data/...",
            ],
            cwd=ROOT,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def test_noisy_neighbor_timeline_affinity_comm_and_cleanup(self):
        proc = subprocess.Popen(
            [str(SCENARIO_SH), "noisy-neighbor", "--duration", "6", "--noise-at", "2"],
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        pids: list[int] = []
        try:
            assert proc.stdout is not None
            t0 = time.monotonic()
            line1 = proc.stdout.readline()
            if not line1:
                self.fail(f"no first line: {proc.stderr.read() if proc.stderr else ''}")
            first = json.loads(line1)
            self.assertEqual(first["scenario"], "noisy-neighbor")
            cpu = first["cpu"]
            consumer = first["consumer"]
            producer = first["producer"]
            self.assertIsInstance(consumer, int)
            self.assertIsInstance(producer, int)
            self.assertIsNone(first["noise"])
            pids.extend([consumer, producer])

            self.assertEqual(os.sched_getaffinity(consumer), {cpu})
            self.assertEqual(os.sched_getaffinity(producer), {cpu})

            line2 = proc.stdout.readline()
            dt_noise = time.monotonic() - t0
            self.assertTrue(line2, "missing noise_started line")
            second = json.loads(line2)
            self.assertEqual(second["event"], "noise_started")
            self.assertEqual(second["comm"], "backup-job")
            self.assertEqual(second["cpu"], cpu)
            noise = second["noise"]
            self.assertIsInstance(noise, int)
            pids.append(noise)

            self.assertGreaterEqual(dt_noise, 1.4)
            self.assertLessEqual(dt_noise, 3.5)
            self.assertEqual(os.sched_getaffinity(noise), {cpu})
            comm = Path(f"/proc/{noise}/comm").read_text().strip()
            self.assertEqual(comm, "backup-job")

            out_rest, err = proc.communicate(timeout=15)
            self.assertEqual(proc.returncode, 0, err)
            self.assertEqual(out_rest.strip(), "")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        _wait_dead(pids)

    def test_sigint_mid_run_leaves_no_orphans(self):
        proc = subprocess.Popen(
            [str(SCENARIO_SH), "noisy-neighbor", "--duration", "15", "--noise-at", "1"],
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        pids: list[int] = []
        try:
            assert proc.stdout is not None
            first = json.loads(proc.stdout.readline())
            pids.extend([first["consumer"], first["producer"]])
            second = json.loads(proc.stdout.readline())
            pids.append(second["noise"])
            proc.send_signal(signal.SIGINT)
            proc.communicate(timeout=5)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        _wait_dead(pids)

    def test_calm_net_unix_and_shm(self):
        for ipc in ("net", "unix", "shm"):
            with self.subTest(ipc=ipc):
                proc = run([SCENARIO_SH, "calm", "--duration", "3", "--ipc", ipc], cwd=ROOT)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                lines = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
                self.assertEqual(len(lines), 1, lines)
                self.assertEqual(lines[0]["scenario"], "calm")
                self.assertIsNone(lines[0]["noise"])
                _wait_dead([lines[0]["consumer"], lines[0]["producer"]])

    def test_bad_args_exit_1(self):
        nproc = os.cpu_count() or 1
        for args in (
            [],
            ["unknown-scenario"],
            ["calm", "--cpu", str(nproc)],
            ["calm", "--ipc", "tcp"],
            ["calm", "--duration"],
        ):
            with self.subTest(args=args):
                proc = run([SCENARIO_SH, *args], cwd=ROOT)
                self.assertEqual(proc.returncode, 1)
                self.assertTrue(proc.stderr.strip())


if __name__ == "__main__":
    unittest.main()
