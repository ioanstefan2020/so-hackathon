"""Tests for REPORT.md completeness, checker, and overhead parsers (task D5.1)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import ROOT

sys.path.insert(0, str(ROOT / "tools"))


def _make_fake_repo(
    tmp: Path,
    *,
    done_bonus: tuple[str, ...] = ("D2.1", "D2.2", "D2.3"),
    pending_bonus: tuple[str, ...] = ("D2.5",),
) -> Path:
    """Create a self-contained temp repo layout so unit tests never depend on live tasks/."""
    tasks_dir = tmp / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    for tid in done_bonus:
        (tasks_dir / f"{tid}.md").write_text(
            f"---\nid: {tid}\ntitle: {tid}\nowner: david\nstage: 2\nstatus: done\n"
            "depends: []\nskills: []\ntests: []\ntests_locked: abc\n---\n\n"
            "## Done when\n- [x] tests pass, REPORT.md bonus section\n",
            encoding="utf-8",
        )
    for tid in pending_bonus:
        (tasks_dir / f"{tid}.md").write_text(
            f"---\nid: {tid}\ntitle: {tid}\nowner: david\nstage: 2\nstatus: in-progress\n"
            "depends: []\nskills: []\ntests: []\ntests_locked: abc\n---\n\n"
            "## Done when\n- [ ] tests pass, REPORT.md bonus section\n",
            encoding="utf-8",
        )
    (tmp / "results").mkdir(exist_ok=True)
    (tmp / "results" / "feed-net-consumer.json").write_text("{}\n", encoding="utf-8")
    (tmp / "docs" / "img").mkdir(parents=True, exist_ok=True)
    (tmp / "docs" / "img" / "sample.svg").write_text("<svg/>\n", encoding="utf-8")
    return tmp


class ReportCheckTest(unittest.TestCase):
    def test_repo_report_passes_all_checks(self):
        import check_report

        errors = check_report.check_report(ROOT / "REPORT.md", root=ROOT)
        self.assertEqual(errors, [], f"REPORT.md failed checks: {errors}")

    def test_rejects_remaining_todo(self):
        import check_report

        with tempfile.TemporaryDirectory() as tmp:
            repo = _make_fake_repo(Path(tmp))
            p = repo / "REPORT.md"
            p.write_text(
                "# Report\n\n### Per-syscall (D2.1)\n### Sched (D2.2)\n### Culprit (D2.3)\n\n_TODO (D5.1)._\n",
                encoding="utf-8",
            )
            errors = check_report.check_report(p, root=repo)
            self.assertTrue(any("TODO" in e for e in errors), errors)

    def test_rejects_missing_results_file(self):
        import check_report

        with tempfile.TemporaryDirectory() as tmp:
            repo = _make_fake_repo(Path(tmp))
            p = repo / "REPORT.md"
            p.write_text(
                "# Report\n\n### Per-syscall (D2.1)\n### Sched (D2.2)\n### Culprit (D2.3)\n\n"
                "See results/nonexistent-run.json.\n",
                encoding="utf-8",
            )
            errors = check_report.check_report(p, root=repo)
            self.assertIn("referenced results file does not exist: results/nonexistent-run.json", errors)

    def test_strips_trailing_period_on_existing_result_ref(self):
        import check_report

        with tempfile.TemporaryDirectory() as tmp:
            repo = _make_fake_repo(Path(tmp))
            p = repo / "REPORT.md"
            p.write_text(
                "# Report\n\n### Per-syscall (D2.1)\n### Sched (D2.2)\n### Culprit (D2.3)\n\n"
                "See results/feed-net-consumer.json.\n",
                encoding="utf-8",
            )
            errors = check_report.check_report(p, root=repo)
            self.assertEqual(errors, [])

    def test_allows_glob_results_pattern(self):
        import check_report

        with tempfile.TemporaryDirectory() as tmp:
            repo = _make_fake_repo(Path(tmp))
            p = repo / "REPORT.md"
            p.write_text(
                "# Report\n\n### Per-syscall (D2.1)\n### Sched (D2.2)\n### Culprit (D2.3)\n\n"
                "Run `python3 tools/summarize_results.py results/*.json`.\n",
                encoding="utf-8",
            )
            errors = check_report.check_report(p, root=repo)
            self.assertEqual(errors, [])

    def test_allows_prefixed_glob_results_pattern(self):
        import check_report

        with tempfile.TemporaryDirectory() as tmp:
            repo = _make_fake_repo(Path(tmp))
            p = repo / "REPORT.md"
            p.write_text(
                "# Report\n\n### Per-syscall (D2.1)\n### Sched (D2.2)\n### Culprit (D2.3)\n\n"
                "See results/feed-*.json.\n",
                encoding="utf-8",
            )
            errors = check_report.check_report(p, root=repo)
            self.assertEqual(errors, [])

    def test_requires_headings_for_done_bonus_tasks(self):
        import check_report

        with tempfile.TemporaryDirectory() as tmp:
            repo = _make_fake_repo(Path(tmp))
            p = repo / "REPORT.md"
            p.write_text("# Report\n\n### Sched (D2.2)\n### Culprit (D2.3)\n", encoding="utf-8")
            errors = check_report.check_report(p, root=repo)
            self.assertTrue(any("D2.1" in e for e in errors), errors)

    def test_ignores_non_done_bonus_tasks(self):
        import check_report

        with tempfile.TemporaryDirectory() as tmp:
            repo = _make_fake_repo(Path(tmp), done_bonus=("D2.1",), pending_bonus=("D2.5",))
            p = repo / "REPORT.md"
            p.write_text("# Report\n\n### Per-syscall (D2.1)\n", encoding="utf-8")
            errors = check_report.check_report(p, root=repo)
            self.assertEqual(errors, [])

    def test_cli_check_report_exits_zero(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "check_report.py")],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


class MeasureOverheadParserTest(unittest.TestCase):
    def test_parse_strace_recv_us(self):
        import measure_overhead

        sample = (
            "% time     seconds  usecs/call     calls    errors syscall\n"
            "------ ----------- ----------- --------- --------- ----------------\n"
            " 92.50    0.360000           6     60000           recvfrom\n"
        )
        self.assertEqual(measure_overhead._parse_strace_recv_us(sample), "6 µs/call (60000 calls)")
        self.assertEqual(measure_overhead._parse_strace_recv_us("no recv here"), "n/a")

    def test_parse_observer_stats(self):
        import measure_overhead

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "obs.jsonl"
            lines = [
                {"event": "observer_start"},
                {"event": "sample", "cpu_time_ms": 120, "syscalls_top": [{"name": "recvfrom", "count": 20000, "total_us": 900000}]},
                {"event": "sample", "cpu_time_ms": 245, "syscalls_top": [{"name": "recvfrom", "count": 40000, "total_us": 2100000}]},
            ]
            p.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
            cpu_ms, detail = measure_overhead._parse_observer_stats(p)
            self.assertEqual(cpu_ms, 245.0)
            self.assertEqual(detail, "50.0 µs/call (60000 calls)")

            p_empty = Path(tmp) / "empty.jsonl"
            p_empty.write_text("", encoding="utf-8")
            self.assertEqual(measure_overhead._parse_observer_stats(p_empty), (None, "n/a"))

    def test_parse_bpftrace_stats(self):
        import measure_overhead

        out_avg = "@recv_us: count 60000, average 45, total 2700000\n"
        self.assertEqual(measure_overhead._parse_bpftrace_stats(out_avg), "45 µs/call (60000 calls)")

        out_short = "@dur_us: count 60012, avg 46, total 2760552\n"
        self.assertEqual(measure_overhead._parse_bpftrace_stats(out_short), "46 µs/call (60012 calls)")

        self.assertEqual(measure_overhead._parse_bpftrace_stats(""), "n/a")


if __name__ == "__main__":
    unittest.main()
