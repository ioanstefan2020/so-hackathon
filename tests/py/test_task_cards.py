"""The plan itself is tested: every task card must be well-formed."""

import subprocess
import sys
import unittest

from tests.helpers import ROOT

sys.path.insert(0, str(ROOT / "tools"))
import tasks  # noqa: E402


class TaskCardsTest(unittest.TestCase):
    def test_cards_validate(self):
        self.assertEqual(tasks.validate(), [])

    def test_every_owner_has_ready_work_or_is_done(self):
        by_id = {c["id"]: c for c in tasks.all_cards()}
        any_open = False
        any_active = False
        for owner in tasks.OWNERS:
            mine = [c for c in by_id.values() if c["owner"] == owner]
            open_ = [c for c in mine if c["status"] != "done"]
            if not open_:
                continue
            any_open = True
            in_progress = [c for c in open_ if c["status"] == "in-progress"]
            ready = tasks.ready_tasks(owner)
            if in_progress or ready:
                any_active = True
                continue
            waiting_on_other = all(
                any(
                    by_id[d]["status"] != "done" and by_id[d]["owner"] != owner
                    for d in c.get("depends", [])
                )
                for c in open_
            )
            self.assertTrue(
                waiting_on_other,
                f"{owner} has open tasks but none ready",
            )
        if any_open:
            self.assertTrue(any_active, "board deadlocked: no owner has ready or active work")

    def test_skills_on_cards_exist(self):
        skills_dir = ROOT / ".claude" / "skills"
        known = {p.name for p in skills_dir.iterdir()} if skills_dir.is_dir() else set()
        # project + external / plugin skills not vendored in-repo
        known |= {
            "pitwall",
            "c-ebpf-patterns",
            "task-workflow",
            "observer-dev",
            "pitwall-patterns",
            "test-first",
            "handoff",
            "pitwall-voice",
            "claude-api",
            "dataviz",
            "frontend-design",
            "c-review",
            "bazel",
            "concurrency-debugging",
            "ebpf-skill",
            "kernel-internals",
            "linux-perf",
            "sanitizers",
            "static-analysis",
            "strace-ltrace",
        }
        for c in tasks.all_cards():
            for s in c.get("skills", []):
                self.assertIn(s, known, f"{c['id']}: unknown skill {s}")

    def test_cli_list_runs(self):
        out = subprocess.run([sys.executable, str(ROOT / "tools" / "tasks.py"), "list"],
                             capture_output=True, text=True, check=True)
        self.assertIn("D1.1", out.stdout)


if __name__ == "__main__":
    unittest.main()
