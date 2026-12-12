"""Tests for collecting results with the final observer (tools/collect-results.sh)
and for summarizing runs too short for a full 1 s sample (market-data)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import summarize_results as sr  # noqa: E402


def _sample(interval_ms: int, count: int, errors: int, hist: list[int], **extra) -> str:
    obj = {
        "v": 1,
        "timestamp": 100,
        "ts_ms": 100000,
        "event": "sample",
        "pid": 4242,
        "interval_ms": interval_ms,
        "syscall_count": count,
        "syscall_errors": errors,
        "unmatched_exits": 0,
        "start_failures": 0,
        "syscall_duration_histogram": hist,
    }
    obj.update(extra)
    return json.dumps(obj)


def _write(td: str, name: str, lines: list[str]) -> Path:
    p = Path(td) / name
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


class PartialOnlySummaryTest(unittest.TestCase):
    def test_partial_only_run_is_summarized_over_its_whole_length(self):
        with tempfile.TemporaryDirectory() as td:
            p = _write(
                td,
                "market-data-net-consumer.json",
                [
                    _sample(40, 20000, 2, [19000, 900, 100, 0, 0], cpu_percent=90.0),
                    _sample(10, 1000, 0, [1000, 0, 0, 0, 0], cpu_percent=50.0),
                    json.dumps({"v": 1, "event": "target_exit", "pid": 4242, "exit_code": 0}),
                ],
            )
            s = sr.summarize_file(p)
        self.assertTrue(s.partial_only)
        self.assertEqual(s.samples, 2)
        self.assertEqual(s.total_ms, 50)
        self.assertAlmostEqual(s.avg_syscalls_per_s, 21000 / 0.05)
        self.assertAlmostEqual(s.avg_errors_per_s, 2 / 0.05)
        self.assertAlmostEqual(s.hist_pct[0], 100.0 * 20000 / 21000)
        self.assertAlmostEqual(s.avg_cpu_percent, 70.0)

    def test_full_samples_still_win_over_partial_ones(self):
        with tempfile.TemporaryDirectory() as td:
            p = _write(
                td,
                "feed-net-consumer.json",
                [_sample(300, 999, 0, [999, 0, 0, 0, 0]), _sample(1000, 100, 0, [100, 0, 0, 0, 0])],
            )
            s = sr.summarize_file(p)
        self.assertFalse(s.partial_only)
        self.assertEqual(s.samples, 1)
        self.assertAlmostEqual(s.avg_syscalls_per_s, 100.0)

    def test_render_marks_partial_runs_and_fills_ipc_comparison(self):
        with tempfile.TemporaryDirectory() as td:
            p = _write(td, "market-data-shm-consumer.json", [_sample(40, 400, 0, [400, 0, 0, 0, 0])])
            md = sr.render_markdown([sr.summarize_file(p)])
        self.assertIn("1 partial (40 ms)", md)
        self.assertIn("| market-data | consumer | 10000.0 |", md)
        self.assertNotIn("no samples", md)

    def test_empty_file_still_shows_no_samples(self):
        with tempfile.TemporaryDirectory() as td:
            p = _write(td, "market-data-unix-consumer.json", [])
            s = sr.summarize_file(p)
        self.assertEqual(s.samples, 0)
        self.assertFalse(s.partial_only)
        self.assertIn("no samples", sr.render_markdown([s]))


class ReportCheckerArtifactsTest(unittest.TestCase):
    def test_artifacts_paths_are_checked_including_subfolders(self):
        import check_report as cr

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "tasks").mkdir()
            (root / "artifacts" / "results" / "scenarios").mkdir(parents=True)
            (root / "artifacts" / "results" / "scenarios" / "nn-net-consumer.json").write_text("{}\n")
            report = root / "REPORT.md"
            report.write_text(
                "# R\n\nSee artifacts/results/scenarios/nn-net-consumer.json and "
                "artifacts/results/missing-net-consumer.json.\n",
                encoding="utf-8",
            )
            errors = cr.check_report(report, root=root)
        self.assertIn("referenced results file does not exist: artifacts/results/missing-net-consumer.json", errors)
        self.assertEqual(sum("does not exist" in e for e in errors), 1, errors)


class PartialOnlyPlotTest(unittest.TestCase):
    """market-data runs last 2-150 ms: one short sample, never a full interval."""

    def _write_runs(self, td):
        md = _write(td, "market-data-shm-consumer.json", [_sample(3, 278, 15, [270, 6, 2, 0, 0])])
        cpu = _write(td, "cpu-intensive-shm-consumer.json",
                     [_sample(1000, 100, 0, [100, 0, 0, 0, 0]), _sample(1000, 0, 0, [0, 0, 0, 0, 0])])
        return md, cpu

    def test_partial_only_run_feeds_the_histogram(self):
        import plot_results as pr

        with tempfile.TemporaryDirectory() as td:
            md, cpu = self._write_runs(td)
            s = pr.parse_stream(md)
            self.assertTrue(s.partial_only)
            self.assertAlmostEqual(s.hist_pct[0], 100.0 * 270 / 278)
            svg = pr.render_histogram_svg([s, pr.parse_stream(cpu)])
        self.assertIn("market-data", svg)
        self.assertEqual(svg.count("no data"), 0, "market-data facet should have bars")
        self.assertIn("whole run", svg)

    def test_partial_only_run_is_not_drawn_as_a_rate_over_time(self):
        import plot_results as pr

        with tempfile.TemporaryDirectory() as td:
            md, cpu = self._write_runs(td)
            svg = pr.render_syscalls_over_time_svg([pr.parse_stream(md), pr.parse_stream(cpu)])
        # 278 syscalls in 3 ms would plot as 92,667/s: leave market-data out.
        self.assertNotIn("92", svg.split("cpu-intensive")[0] if "cpu-intensive" in svg else "")
        self.assertNotIn(">market-data<", svg)

    def test_full_samples_still_win(self):
        import plot_results as pr

        with tempfile.TemporaryDirectory() as td:
            p = _write(td, "feed-net-consumer.json",
                       [_sample(100, 10, 0, [0, 10, 0, 0, 0]), _sample(1000, 50, 0, [50, 0, 0, 0, 0])])
            s = pr.parse_stream(p)
        self.assertFalse(s.partial_only)
        self.assertEqual(len(s.samples), 1)
        self.assertAlmostEqual(s.hist_pct[0], 100.0)


class CollectResultsDryRunTest(unittest.TestCase):
    def _dry_run(self) -> subprocess.CompletedProcess:
        env = dict(os.environ, NO_COLOR="1")
        return subprocess.run(
            [str(ROOT / "tools" / "collect-results.sh"), "--dry-run"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )

    def test_dry_run_needs_no_root_and_lists_every_run(self):
        res = self._dry_run()
        self.assertEqual(res.returncode, 0, res.stderr)
        out = res.stdout
        for workload in ("market-data", "cpu-intensive", "io-intensive"):
            for ipc in ("shm", "unix", "net"):
                for role in ("consumer", "producer"):
                    self.assertIn(f"./run.sh {workload} {ipc} {role}", out)
        for ipc in ("shm", "unix", "net"):
            for role in ("consumer", "producer"):
                self.assertIn(f"tools/run-feed.sh {ipc} {role}", out)
        self.assertIn("results/scenarios/noisy-neighbor-observer.json", out)
        self.assertIn("results/scenarios/noisy-neighbor-pitwall.txt", out)

    def test_bad_argument_is_a_usage_error(self):
        res = subprocess.run(
            [str(ROOT / "tools" / "collect-results.sh"), "--bogus"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(res.returncode, 1)
        self.assertIn("Usage", res.stderr)


if __name__ == "__main__":
    unittest.main()
