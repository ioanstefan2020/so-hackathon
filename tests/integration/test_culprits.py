"""Wait culprits (D2.3): who held the CPU while the target waited, and
slow_wait events. Needs root: loads BPF.

    sudo tools/test.sh --integration tests/integration/test_culprits.py

Uses the scenario kit (I2.1): a paced feed producer and the unmodified
market-data consumer pinned to one CPU; in noisy-neighbor, a CPU spinner
called "backup-job" joins that CPU after --noise-at seconds. The observer
watches the consumer only.
"""

import json
import os
import pwd
import signal
import subprocess
import time
import unittest

from tests.helpers import ROOT, needs_root, read_jsonl

OBSERVER = ROOT / "bazel-bin" / "observer" / "observer"
SCENARIO = ROOT / "tools" / "scenario.sh"
CULPRIT_KEYS = {"pid": int, "comm": str, "cpu": int, "wait_ms": (int, float)}


def as_sudo_user():
    """Popen arguments that run a command as the user who called sudo.

    scenario.sh runs `bazel build`: as root, bazel isn't on PATH (sudo's
    secure_path) and would use root's cache. A login shell (bash -lc) finds
    the user's bazel, as tools/test.sh does.
    """
    uid = int(os.environ.get("SUDO_UID") or 0)
    if not uid:
        return {}
    pw = pwd.getpwuid(uid)
    env = {"HOME": pw.pw_dir, "USER": pw.pw_name, "LOGNAME": pw.pw_name,
           "PATH": "/usr/local/bin:/usr/bin:/bin"}
    return {"user": uid, "group": pw.pw_gid, "extra_groups": [], "env": env}


def run_scenario(name, observe_s, noise_at=2):
    """Start the scenario, observe its consumer for observe_s seconds.

    The noise gets the top CPU priority (nice -20). On kernel 7.0 (EEVDF) a
    nice-0 CPU hog barely delays the consumer: it sleeps 99.6% of the time,
    so it gets the CPU back at every wakeup (~0.8 ms/s of wait, same as
    calm). Measured: nice -10 and SCHED_RR hogs don't change that either;
    nice -20 gives ~200 ms/s.

    Returns (records, scenario info, noise info or None, noise start in ms).
    """
    duration = noise_at + observe_s + 3
    sc = subprocess.Popen(["bash", "-lc", 'cd "$1" && shift && exec "$@"', "scenario", ROOT,
                           SCENARIO, name, "--duration", str(duration),
                           "--noise-at", str(noise_at)],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                          start_new_session=True, **as_sudo_user())
    try:
        info = json.loads(sc.stdout.readline())
        obs = subprocess.Popen([str(OBSERVER), "-d", str(observe_s), str(info["consumer"])],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        noise, noise_ms = None, None
        if name != "calm":
            noise = json.loads(sc.stdout.readline())
            os.setpriority(os.PRIO_PROCESS, noise["noise"], -20)
            noise_ms = time.time() * 1000
        out, err = obs.communicate(timeout=observe_s + 30)
        assert obs.returncode == 0, f"observer exit {obs.returncode}: {err}"
    finally:
        if sc.poll() is None:
            os.killpg(sc.pid, signal.SIGTERM)
        sc.wait(timeout=15)
        sc.stdout.close()
    return read_jsonl(out), info, noise, noise_ms


def samples(records):
    return [r for r in records if r["event"] == "sample"]


def total_wait(sample):
    return sum(c["wait_ms"] for c in sample["wait_culprits"])


@needs_root
class CulpritsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not OBSERVER.exists():
            raise unittest.SkipTest(f"{OBSERVER} not built")

    def assert_shape(self, records):
        ss = samples(records)
        self.assertTrue(ss, records)
        for s in ss:
            wc = s.get("wait_culprits")
            self.assertIsInstance(wc, list, s)
            self.assertLessEqual(len(wc), 5, s)
            for c in wc:
                for k, typ in CULPRIT_KEYS.items():
                    self.assertIsInstance(c.get(k), typ, f"{k} in {c}")
                self.assertGreater(c["wait_ms"], 0, c)
            waits = [c["wait_ms"] for c in wc]
            self.assertEqual(waits, sorted(waits, reverse=True), s)
            # what is charged to culprits is part of the runnable delay
            self.assertLessEqual(total_wait(s), s["runnable_delay_ms"] + 0.01, s)
        for e in records:
            if e["event"] == "slow_wait":
                for k in ("tid", "cpu", "wait_us"):
                    self.assertIsInstance(e.get(k), int, e)
                self.assertGreaterEqual(e["wait_us"], 1000, e)  # default threshold

    def test_noisy_neighbor_names_backup_job(self):
        records, info, noise, noise_ms = run_scenario("noisy-neighbor", observe_s=7)
        self.assert_shape(records)
        self.assertEqual(noise["comm"], "backup-job")

        noisy = [s for s in samples(records)
                 if s["interval_ms"] >= 900 and s["ts_ms"] - s["interval_ms"] >= noise_ms + 100]
        self.assertGreaterEqual(len(noisy), 3, samples(records))
        backup = total = delay = 0.0
        for s in noisy:
            self.assertTrue(s["wait_culprits"], s)
            top = s["wait_culprits"][0]
            self.assertEqual(top["comm"], "backup-job", s)
            self.assertEqual(top["pid"], noise["noise"], s)
            self.assertEqual(top["cpu"], info["cpu"], s)
            backup += sum(c["wait_ms"] for c in s["wait_culprits"] if c["comm"] == "backup-job")
            total += total_wait(s)
            delay += s["runnable_delay_ms"]
        self.assertGreaterEqual(backup / total, 0.8, noisy)
        # the slice history is long enough to explain most of the wait
        self.assertGreaterEqual(total / delay, 0.5, noisy)

        slow = [e for e in records if e["event"] == "slow_wait"
                and e["ts_ms"] >= noise_ms + 100]
        self.assertTrue(slow, "no slow_wait while backup-job was running")
        for e in slow:
            self.assertEqual(e["pid"], info["consumer"], e)
            self.assertEqual(e.get("culprit", {}).get("comm"), "backup-job", e)
            self.assertEqual(e["culprit"]["pid"], noise["noise"], e)

    def test_calm_has_almost_no_culprit_wait(self):
        records, _, _, _ = run_scenario("calm", observe_s=5)
        self.assert_shape(records)
        full = [s for s in samples(records) if s["interval_ms"] >= 900][1:]
        self.assertTrue(full, samples(records))
        for s in full:
            self.assertLess(total_wait(s) * 1000.0 / s["interval_ms"], 5, s)
        slow = [e for e in records if e["event"] == "slow_wait"]
        self.assertEqual(slow, [])


if __name__ == "__main__":
    unittest.main()
