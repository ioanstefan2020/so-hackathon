"""Unit tests for tools/summarize_results.py (task I2.2, no root)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import ROOT

SCRIPT = ROOT / "tools" / "summarize_results.py"


def _sample(ts: int, count: int, errors: int, hist: list[int], interval_ms: int = 1000, **extra) -> dict:
    d = {
        "v": 1,
        "timestamp": ts,
        "ts_ms": ts * 1000,
        "event": "sample",
        "pid": 4242,
        "interval_ms": interval_ms,
        "syscall_count": count,
        "syscall_errors": errors,
        "unmatched_exits": 0,
        "start_failures": 0,
        "syscall_duration_histogram": hist,
    }
    d.update(extra)
    return d


def _assert_valid_markdown_tables(tc: unittest.TestCase, md: str) -> None:
    tables_found = 0
    lines = md.splitlines()
    i = 0
    while i < len(lines):
        if lines[i].startswith("|"):
            block = []
            while i < len(lines) and lines[i].startswith("|"):
                block.append(lines[i])
                i += 1
            tc.assertGreaterEqual(len(block), 2, f"incomplete markdown table: {block}")
            cols = [len([c for c in row.strip("|").split("|")]) for row in block]
            tc.assertEqual(len(set(cols)), 1, f"inconsistent column count in table: {block}")
            sep_cells = [c.strip() for c in block[1].strip("|").split("|")]
            tc.assertTrue(all(c and set(c) <= set("-:") for c in sep_cells), f"bad separator row: {block[1]}")
            tables_found += 1
        else:
            i += 1
    tc.assertGreater(tables_found, 0, "expected at least one markdown table")


class SummarizeResultsTest(unittest.TestCase):
    def test_exact_averages_and_partial_sample_exclusion(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import summarize_results as sr

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "market-data-net-consumer.json"
            rows = [
                {"v": 1, "timestamp": 99, "ts_ms": 99000, "event": "observer_start", "pid": 4242, "targets": [4242], "interval_ms": 1000, "kernel": "7.0"},
                _sample(100, 50, 0, [50, 0, 0, 0, 0], interval_ms=400),  # partial first (<900)
                _sample(101, 100, 2, [80, 20, 0, 0, 0], interval_ms=1000),
                _sample(102, 200, 4, [160, 40, 0, 0, 0], interval_ms=1000),
                _sample(103, 300, 0, [240, 60, 0, 0, 0], interval_ms=1000),
                {"v": 1, "timestamp": 103, "ts_ms": 103500, "event": "thread_exit", "pid": 4242, "tid": 4243, "comm": "worker"},
                _sample(104, 10, 0, [10, 0, 0, 0, 0], interval_ms=500),  # partial last (<900)
            ]
            p.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

            s = sr.summarize_file(p)
            self.assertEqual(s.samples, 3)
            self.assertAlmostEqual(s.avg_syscalls_per_s, 200.0, places=2)
            self.assertAlmostEqual(s.avg_errors_per_s, 2.0, places=2)
            self.assertAlmostEqual(s.hist_pct[0], 80.0, places=2)
            self.assertAlmostEqual(s.hist_pct[1], 20.0, places=2)
            self.assertAlmostEqual(s.hist_pct[2], 0.0, places=2)

            md = sr.render_markdown([s])
            _assert_valid_markdown_tables(self, md)
            self.assertIn("200.0", md)

    def test_empty_file_shows_no_samples_and_valid_markdown(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import summarize_results as sr

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cpu-intensive-shm-consumer.json"
            p.write_text("", encoding="utf-8")
            s = sr.summarize_file(p)
            self.assertEqual(s.samples, 0)
            md = sr.render_markdown([s])
            self.assertIn("no samples", md)
            _assert_valid_markdown_tables(self, md)

    def test_missing_optional_fields_show_dash_not_zero(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import summarize_results as sr

        with tempfile.TemporaryDirectory() as td:
            p1 = Path(td) / "a.json"
            p2 = Path(td) / "b.json"
            p1.write_text(
                json.dumps(_sample(100, 100, 0, [100, 0, 0, 0, 0], cpu_percent=25.0, runnable_delay_ms=1.2, msg={"count": 10, "p50_us": 20, "p99_us": 50, "max_us": 80, "stale_ratio": 0.0})) + "\n",
                encoding="utf-8",
            )
            p2.write_text(
                json.dumps(_sample(100, 100, 0, [100, 0, 0, 0, 0])) + "\n",
                encoding="utf-8",
            )
            md = sr.render_markdown([sr.summarize_file(p1), sr.summarize_file(p2)])
            _assert_valid_markdown_tables(self, md)
            b_row = [ln for ln in md.splitlines() if ln.startswith("| b.json ")][0]
            self.assertIn("–", b_row)

    def test_cli_runs_on_mixed_files_and_validates_markdown(self):
        with tempfile.TemporaryDirectory() as td:
            p1 = Path(td) / "io-intensive-net-consumer.json"
            p2 = Path(td) / "io-intensive-shm-consumer.json"
            p1.write_text(json.dumps(_sample(100, 500, 0, [400, 100, 0, 0, 0])) + "\n")
            p2.write_text(json.dumps(_sample(100, 50, 0, [50, 0, 0, 0, 0])) + "\n")
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), str(p1), str(p2)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            _assert_valid_markdown_tables(self, proc.stdout)
            self.assertIn("io-intensive", proc.stdout)


if __name__ == "__main__":
    unittest.main()
