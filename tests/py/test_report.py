"""Tests for REPORT.md completeness and checker (task D5.1)."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import ROOT

sys.path.insert(0, str(ROOT / "tools"))


class ReportCheckTest(unittest.TestCase):
    def test_repo_report_passes_all_checks(self):
        import check_report

        errors = check_report.check_report(ROOT / "REPORT.md", root=ROOT)
        self.assertEqual(errors, [], f"REPORT.md failed checks: {errors}")

    def test_rejects_remaining_todo(self):
        import check_report

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "REPORT.md"
            p.write_text(
                "# Report\n\n### Per-syscall (D2.1)\n### Sched (D2.2)\n### Culprit (D2.3)\n\n_TODO (D5.1)._\n",
                encoding="utf-8",
            )
            errors = check_report.check_report(p, root=ROOT)
            self.assertTrue(any("TODO" in e for e in errors), errors)

    def test_rejects_missing_results_file(self):
        import check_report

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "REPORT.md"
            p.write_text(
                "# Report\n\n### Per-syscall (D2.1)\n### Sched (D2.2)\n### Culprit (D2.3)\n\nSee results/nonexistent-run.json.\n",
                encoding="utf-8",
            )
            errors = check_report.check_report(p, root=ROOT)
            self.assertTrue(any("nonexistent-run.json" in e for e in errors), errors)

    def test_allows_glob_results_pattern(self):
        import check_report

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "REPORT.md"
            p.write_text(
                "# Report\n\n### Per-syscall (D2.1)\n### Sched (D2.2)\n### Culprit (D2.3)\n\n"
                "Run `python3 tools/summarize_results.py results/*.json`.\n",
                encoding="utf-8",
            )
            errors = check_report.check_report(p, root=ROOT)
            self.assertEqual(errors, [])

    def test_requires_headings_for_done_bonus_tasks(self):
        import check_report

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "REPORT.md"
            p.write_text("# Report\n\n### Sched (D2.2)\n### Culprit (D2.3)\n", encoding="utf-8")
            errors = check_report.check_report(p, root=ROOT)
            self.assertTrue(any("D2.1" in e for e in errors), errors)

    def test_cli_check_report_exits_zero(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "check_report.py")],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
