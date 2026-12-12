"""Per-syscall breakdown, `syscalls_top` (D2.1). Needs root: loads BPF.

    sudo tools/test.sh --integration tests/integration/test_syscall_top.py

The card's checks use syscall-gen (I1.1) and skip until it exists. Each one has
a twin driven by a tiny Python program (launch mode, so nothing is missed).
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import ROOT, needs_root, read_jsonl

OBSERVER = ROOT / "bazel-bin" / "observer" / "observer"
SYSCALL_GEN = ROOT / "bazel-bin" / "tests" / "fixtures" / "gen" / "syscall-gen"
TOP_KEYS = {"name": str, "nr": int, "count": int, "errors": int, "total_us": int, "max_us": int}


def observe(*args, timeout=30):
    p = subprocess.run([str(OBSERVER), *map(str, args)], capture_output=True, text=True,
                       timeout=timeout)
    assert p.returncode == 0, f"observer exit {p.returncode}: {p.stderr}"
    return [x for x in read_jsonl(p.stdout) if x["event"] == "sample"]


def py(code):
    return ["--", sys.executable, "-c", code]


def entry(sample, name):
    return next((e for e in sample["syscalls_top"] if e["name"] == name), None)


def totals(samples, name):
    """Sum count/errors/total_us of one syscall over all samples."""
    out = {"count": 0, "errors": 0, "total_us": 0}
    for s in samples:
        e = entry(s, name)
        if e:
            for k in out:
                out[k] += e[k]
    return out


@needs_root
class SyscallTopTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not OBSERVER.exists():
            raise unittest.SkipTest(f"{OBSERVER} not built")

    def assert_top_shape(self, samples):
        self.assertTrue(samples)
        for s in samples:
            top = s["syscalls_top"]
            self.assertLessEqual(len(top), 8, s)
            for e in top:
                for k, typ in TOP_KEYS.items():
                    self.assertIsInstance(e.get(k), typ, f"{k} in {e}")
                self.assertGreater(e["count"], 0, e)
                self.assertLessEqual(e["errors"], e["count"], e)
                self.assertLessEqual(e["max_us"], max(e["total_us"], 0) + 1, e)
            times = [e["total_us"] for e in top]
            self.assertEqual(times, sorted(times, reverse=True), s)
            self.assertLessEqual(sum(e["count"] for e in top), s["syscall_count"], s)

    # --- with syscall-gen (card) ---------------------------------------------

    def gen(self, *args):
        if not SYSCALL_GEN.exists():
            self.skipTest("syscall-gen not built (task I1.1)")
        return observe("--", SYSCALL_GEN, *args)

    def test_gen_getpid_is_top(self):
        samples = self.gen("--kind", "getpid", "--rate", 2000, "--duration", 3)
        self.assert_top_shape(samples)
        full = samples[1:-1]  # first/last intervals are partial
        self.assertTrue(full, samples)
        for s in full:
            e = entry(s, "getpid")
            self.assertIsNotNone(e, s)
            self.assertLessEqual(abs(e["count"] - 2000), 100, e)
        self.assertEqual(max(s["syscalls_top"][0]["count"] for s in full),
                         max(entry(s, "getpid")["count"] for s in full))

    def test_gen_fsync_present(self):
        samples = self.gen("--kind", "fsync", "--rate", 50, "--duration", 2)
        self.assert_top_shape(samples)
        t = totals(samples, "fsync")
        self.assertGreater(t["count"], 0, samples)
        self.assertGreater(t["total_us"], 0, samples)

    def test_gen_fail_close_errors(self):
        samples = self.gen("--kind", "fail", "--rate", 500, "--duration", 2)
        t = totals(samples, "close")
        # 1000 close(-1) errors, plus a few real closes at startup
        self.assertLessEqual(abs(t["errors"] - 1000), 50, t)
        self.assertGreaterEqual(t["errors"], 0.9 * t["count"], t)

    # --- same checks, no syscall-gen needed ------------------------------------

    def test_getpid_counted_by_name(self):
        samples = observe("-i", 200, *py("import os\nfor _ in range(30000): os.getpid()"))
        self.assert_top_shape(samples)
        # CPython caches nothing for os.getpid(): one syscall per call
        self.assertGreaterEqual(totals(samples, "getpid")["count"], 30000)

    def test_fsync_present_with_time(self):
        # On disk, not /tmp (often tmpfs, where fsync is free and wouldn't
        # make the top 8 by time).
        with tempfile.TemporaryDirectory(dir=ROOT) as d:
            os.chmod(d, 0o777)  # the command runs as the sudo user, not root
            f = Path(d) / "f"
            code = (f"import os\nfd = os.open({str(f)!r}, os.O_WRONLY | os.O_CREAT)\n"
                    "for _ in range(40):\n    os.write(fd, b'x' * 512)\n    os.fsync(fd)\n")
            samples = observe("-i", 200, *py(code))
        self.assert_top_shape(samples)
        t = totals(samples, "fsync")
        self.assertEqual(t["count"], 40, samples)
        self.assertGreater(t["total_us"], 0)

    def test_close_errors_counted(self):
        code = "import os\nfor _ in range(5000):\n    try: os.close(-1)\n    except OSError: pass\n"
        samples = observe("-i", 200, *py(code))
        t = totals(samples, "close")
        # 5000 close(-1) errors, plus the interpreter's own real closes
        self.assertEqual(t["errors"], 5000, t)
        self.assertGreaterEqual(t["errors"], 0.9 * t["count"], t)

    def test_busy_reader_writer(self):
        samples = observe("-i", 200, "--", "dd", "if=/dev/zero", "of=/dev/null", "bs=1",
                          "count=200000")
        self.assert_top_shape(samples)
        r, w = totals(samples, "read"), totals(samples, "write")
        self.assertGreaterEqual(r["count"], 200000)
        self.assertGreaterEqual(w["count"], 200000)

    def test_idle_interval_has_empty_list(self):
        samples = observe("-i", 300, *py("import time\ntime.sleep(1.5)"))
        quiet = [s for s in samples if s["syscall_count"] == 0]
        self.assertTrue(quiet, f"expected an interval with no syscalls: {samples}")
        for s in quiet:
            self.assertEqual(s["syscalls_top"], [], s)


if __name__ == "__main__":
    unittest.main()
