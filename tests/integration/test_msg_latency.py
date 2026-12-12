"""Per-message latency + stale ratio (D2.5): end-to-end on socket variants
with unmodified market-data consumers. Needs root: loads BPF.

    sudo tools/test.sh --integration tests/integration/test_msg_latency.py
"""

import json
import os
import pwd
import signal
import subprocess
import time
import unittest

from pitwall.contracts import validate_observer_line
from tests.helpers import ROOT, needs_root, read_jsonl

OBSERVER = ROOT / "bazel-bin" / "observer" / "observer"
SCENARIO = ROOT / "tools" / "scenario.sh"
GEN = ROOT / "bazel-bin" / "tests" / "fixtures" / "gen" / "syscall-gen"


def as_sudo_user():
    """Popen arguments that run a command as the user who called sudo."""
    uid = int(os.environ.get("SUDO_UID") or 0)
    if not uid:
        return {}
    pw = pwd.getpwuid(uid)
    env = {
        "HOME": pw.pw_dir,
        "USER": pw.pw_name,
        "LOGNAME": pw.pw_name,
        "PATH": "/usr/local/bin:/usr/bin:/bin",
    }
    return {"user": uid, "group": pw.pw_gid, "extra_groups": [], "env": env}


def run_msg_scenario(name, ipc, observe_s, noise_at=2, msg_layout=None):
    """Run scenario.sh and attach observer to the unmodified consumer."""
    duration = noise_at + observe_s + 3
    sc = subprocess.Popen(
        [
            "bash",
            "-lc",
            'cd "$1" && shift && exec "$@"',
            "scenario",
            ROOT,
            SCENARIO,
            name,
            "--ipc",
            ipc,
            "--rate",
            "1000",
            "--duration",
            str(duration),
            "--noise-at",
            str(noise_at),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        start_new_session=True,
        **as_sudo_user(),
    )
    extra_noise = None
    try:
        info = json.loads(sc.stdout.readline())
        cmd = [str(OBSERVER), "-d", str(observe_s)]
        if msg_layout is not None:
            cmd += ["--msg-layout", msg_layout]
        cmd.append(str(info["consumer"]))

        obs = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        noise, noise_ms = None, None
        if name != "calm":
            noise = json.loads(sc.stdout.readline())
            if (os.cpu_count() or 1) > 1:
                other_cpu = 0 if info["cpu"] != 0 else 1
                os.sched_setaffinity(info["producer"], {other_cpu})
            os.setpriority(os.PRIO_PROCESS, noise["noise"], -20)
            extra_noise = subprocess.Popen(
                [
                    "nice",
                    "-n",
                    "-20",
                    str(GEN),
                    "--kind",
                    "spin",
                    "--threads",
                    "2",
                    "--pin",
                    str(info["cpu"]),
                    "--comm",
                    "backup-job",
                    "--duration",
                    str(duration),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            noise_ms = time.time() * 1000
        out, err = obs.communicate(timeout=observe_s + 30)
        assert obs.returncode == 0, f"observer exit {obs.returncode}: {err}"
    finally:
        if extra_noise is not None:
            if extra_noise.poll() is None:
                extra_noise.terminate()
            extra_noise.wait(timeout=15)
        if sc.poll() is None:
            os.killpg(sc.pid, signal.SIGTERM)
        sc.wait(timeout=15)
        sc.stdout.close()
    return read_jsonl(out), info, noise, noise_ms


def samples(records):
    return [r for r in records if r["event"] == "sample"]


@needs_root
class MsgLatencyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not OBSERVER.exists():
            raise unittest.SkipTest(f"{OBSERVER} not built")

    def assert_valid_stream(self, records):
        self.assertTrue(records)
        for r in records:
            errs = validate_observer_line(r)
            self.assertEqual(errs, [], f"contract violation in {r}: {errs}")

    def _assert_calm(self, ipc):
        records, _, _, _ = run_msg_scenario(
            "calm", ipc=ipc, observe_s=5, msg_layout=ipc
        )
        self.assert_valid_stream(records)
        full = [s for s in samples(records) if s["interval_ms"] >= 900][1:]
        self.assertGreaterEqual(len(full), 3, samples(records))
        for s in full:
            msg = s.get("msg")
            self.assertIsInstance(msg, dict, f"missing msg in {s}")
            rate = msg["count"] * 1000.0 / s["interval_ms"]
            self.assertGreaterEqual(rate, 800.0, f"rate={rate} in {s}")
            self.assertLessEqual(rate, 1200.0, f"rate={rate} in {s}")
            self.assertGreaterEqual(msg["p50_us"], 0, s)
            self.assertLessEqual(msg["p50_us"], msg["p99_us"], s)
            self.assertLessEqual(msg["p99_us"], msg["max_us"], s)
            self.assertLess(msg["p99_us"], 1000, f"p99={msg['p99_us']}us calm")
            self.assertLess(msg["stale_ratio"], 0.01, f"stale={msg['stale_ratio']} calm")

    def _assert_noisy(self, ipc):
        records, _, _, noise_ms = run_msg_scenario(
            "noisy-neighbor", ipc=ipc, observe_s=7, noise_at=2, msg_layout=ipc
        )
        self.assert_valid_stream(records)
        noisy = [
            s
            for s in samples(records)
            if s["interval_ms"] >= 900
            and s["ts_ms"] - s["interval_ms"] >= noise_ms + 100
        ]
        self.assertGreaterEqual(len(noisy), 3, samples(records))
        for s in noisy:
            msg = s.get("msg")
            self.assertIsInstance(msg, dict, f"missing msg in {s}")
            self.assertGreater(msg["count"], 0, s)
            self.assertGreaterEqual(msg["p50_us"], 0, s)
            self.assertLessEqual(msg["p50_us"], msg["p99_us"], s)
            self.assertLessEqual(msg["p99_us"], msg["max_us"], s)
            self.assertGreater(
                msg["p99_us"], 1000, f"p99={msg['p99_us']}us noisy"
            )
            self.assertGreater(
                msg["stale_ratio"], 0.1, f"stale={msg['stale_ratio']} noisy"
            )

    def test_net_calm(self):
        self._assert_calm("net")

    def test_net_noisy_neighbor(self):
        self._assert_noisy("net")

    def test_unix_calm(self):
        self._assert_calm("unix")

    def test_unix_noisy_neighbor(self):
        self._assert_noisy("unix")

    def test_shm_without_msg_layout_omits_msg(self):
        records, _, _, _ = run_msg_scenario(
            "calm", ipc="shm", observe_s=3, msg_layout=None
        )
        self.assert_valid_stream(records)
        ss = samples(records)
        self.assertTrue(ss, records)
        for s in ss:
            self.assertNotIn("msg", s, s)


if __name__ == "__main__":
    unittest.main()
