"""Memory metrics (D2.4): minor/major page faults and RSS without reading /proc.
Needs root: loads BPF.

    sudo tools/test.sh --integration tests/integration/test_memory_metrics.py
"""

import mmap
import os
import subprocess
import sys
import tempfile
import time
import unittest

from pitwall.contracts import validate_observer_line
from tests.helpers import ROOT, needs_root, read_jsonl

OBSERVER = ROOT / "bazel-bin" / "observer" / "observer"
SYSCALL_GEN = ROOT / "bazel-bin" / "tests" / "fixtures" / "gen" / "syscall-gen"


def observe(*args, timeout=40):
    p = subprocess.run(
        [str(OBSERVER), *map(str, args)],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    assert p.returncode == 0, f"observer exit {p.returncode}: {p.stderr}"
    return read_jsonl(p.stdout)


def samples(records):
    return [r for r in records if r["event"] == "sample"]


@needs_root
class MemoryMetricsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not OBSERVER.exists():
            raise unittest.SkipTest(f"{OBSERVER} not built")
        if not SYSCALL_GEN.exists():
            raise unittest.SkipTest("syscall-gen not built (task I1.1)")

    def assert_valid_memory(self, records):
        self.assertTrue(records)
        for r in records:
            errs = validate_observer_line(r)
            self.assertEqual(errs, [], f"contract violation in {r}: {errs}")
        ss = samples(records)
        self.assertTrue(ss, records)
        for s in ss:
            for k in ("page_faults", "minor_page_faults", "major_page_faults", "rss_bytes"):
                self.assertIn(k, s, f"missing {k} in {s}")
                self.assertIsInstance(s[k], int, f"{k} in {s}")
                self.assertGreaterEqual(s[k], 0, f"{k} in {s}")
            self.assertEqual(
                s["page_faults"],
                s["minor_page_faults"] + s["major_page_faults"],
                s,
            )
        return ss

    def test_touch_minor_faults(self):
        records = observe("--", SYSCALL_GEN, "--kind", "touch", "--rate", "5000", "--duration", "4")
        ss = self.assert_valid_memory(records)
        full = [s for s in ss[1:-1] if s["interval_ms"] >= 900]
        self.assertGreaterEqual(len(full), 2, ss)
        for s in full:
            minor_rate = s["minor_page_faults"] * 1000.0 / s["interval_ms"]
            self.assertGreaterEqual(minor_rate, 4500.0, f"minor_rate={minor_rate}/s in {s}")
            self.assertLessEqual(minor_rate, 5500.0, f"minor_rate={minor_rate}/s in {s}")
            self.assertLessEqual(s["major_page_faults"], 5, s)
            self.assertGreater(s["rss_bytes"], 0, s)

    def test_rss_grows_during_touch(self):
        script = (
            "import mmap, time\n"
            "pg = 4096\n"
            "m = mmap.mmap(-1, 100 * 1024 * 1024)\n"
            "m.madvise(getattr(mmap, 'MADV_NOHUGEPAGE', 14))\n"
            "time.sleep(0.3)\n"
            "off = 0\n"
            "t = time.monotonic_ns()\n"
            "end = t + 3_500_000_000\n"
            "while t < end:\n"
            "    for _ in range(50):\n"
            "        m[off] = 1\n"
            "        off += pg\n"
            "    t += 10_000_000\n"
            "    dt = t - time.monotonic_ns()\n"
            "    if dt > 0:\n"
            "        time.sleep(dt / 1e9)\n"
        )
        records = observe("--", sys.executable, "-c", script)
        ss = self.assert_valid_memory(records)
        full = [s for s in ss[1:-1] if s["interval_ms"] >= 900]
        self.assertGreaterEqual(len(full), 2, ss)
        expected_bps = 5000 * 4096
        for i in range(1, len(full)):
            cur = full[i]
            prev = full[i - 1]
            growth_bps = (cur["rss_bytes"] - prev["rss_bytes"]) * 1000.0 / cur["interval_ms"]
            self.assertGreaterEqual(
                growth_bps, expected_bps * 0.85, f"rss growth={growth_bps} B/s in {cur}"
            )
            self.assertLessEqual(
                growth_bps, expected_bps * 1.15, f"rss growth={growth_bps} B/s in {cur}"
            )
            minor_rate = cur["minor_page_faults"] * 1000.0 / cur["interval_ms"]
            self.assertGreaterEqual(minor_rate, 4250.0, f"minor_rate={minor_rate}/s in {cur}")
            self.assertLessEqual(minor_rate, 5750.0, f"minor_rate={minor_rate}/s in {cur}")

    def test_major_faults_uncached_mmap(self):
        fd, path = tempfile.mkstemp(dir="/var/tmp", prefix="pitwall-major-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(b"\x5a" * (4 * 1024 * 1024))
                f.flush()
                os.fsync(f.fileno())
            os.chmod(path, 0o644)
            os.sync()
            with open("/proc/sys/vm/drop_caches", "w") as dc:
                dc.write("1\n")

            script = (
                "import mmap, sys, time\n"
                "with open(sys.argv[1], 'rb') as f:\n"
                "    m = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)\n"
                "    m.madvise(getattr(mmap, 'MADV_RANDOM', 1))\n"
                "    acc = 0\n"
                "    for off in range(0, len(m), 4096):\n"
                "        acc += m[off]\n"
                "    time.sleep(0.2)\n"
            )
            records = observe("--", sys.executable, "-c", script, path)
            ss = self.assert_valid_memory(records)
            total_major = sum(s["major_page_faults"] for s in ss)
            self.assertGreater(total_major, 0, f"expected major faults > 0, got {ss}")
        finally:
            if os.path.exists(path):
                os.unlink(path)

    def test_idle_process_stable_rss(self):
        proc = subprocess.Popen(["sleep", "10"])
        try:
            time.sleep(0.3)
            records = observe("-d", "4", proc.pid)
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=10)

        ss = self.assert_valid_memory(records)
        full = [s for s in ss if s["interval_ms"] >= 900]
        self.assertGreaterEqual(len(full), 3, ss)
        for s in full:
            self.assertEqual(s["page_faults"], 0, s)
            self.assertEqual(s["minor_page_faults"], 0, s)
            self.assertEqual(s["major_page_faults"], 0, s)
            self.assertGreater(s["rss_bytes"], 0, s)
        rss_vals = [s["rss_bytes"] for s in full]
        lo, hi = min(rss_vals), max(rss_vals)
        self.assertLessEqual((hi - lo) / lo, 0.01, f"rss drifted: {rss_vals}")


if __name__ == "__main__":
    unittest.main()
