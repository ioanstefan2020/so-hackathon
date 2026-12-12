"""Unit tests for the Pitwall agent skill and stable CLI JSON output (task I5.2)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from pitwall.contracts import validate_finding, validate_message
from tests.helpers import ROOT

SKILL_PATH = ROOT / ".claude" / "skills" / "pitwall" / "SKILL.md"
CALM_FIXTURE = ROOT / "tests" / "fixtures" / "samples" / "calm.jsonl"
NOISY_FIXTURE = ROOT / "tests" / "fixtures" / "samples" / "noisy-neighbor.jsonl"
SYSCALL_FIXTURE = ROOT / "tests" / "fixtures" / "samples" / "syscall-storm.jsonl"

_BASH_FENCE_RE = re.compile(r"```bash\n(.*?)```", re.DOTALL)


def _assert_valid_report(testcase: unittest.TestCase, data: object, *, expected_audience: str | None = None) -> dict:
    testcase.assertIsInstance(data, dict, f"expected JSON object, got {type(data).__name__}")
    assert isinstance(data, dict)
    testcase.assertIn("status", data)
    testcase.assertIn("findings", data)
    testcase.assertIn("messages", data)
    findings = data["findings"]
    messages = data["messages"]
    testcase.assertIsInstance(findings, list)
    testcase.assertIsInstance(messages, list)
    testcase.assertEqual(len(messages), len(findings), "each finding must have one message")

    expected_status = "degraded" if findings else "ok"
    testcase.assertEqual(
        data["status"],
        expected_status,
        f"status must be {expected_status!r} when findings count is {len(findings)}",
    )

    for idx, f in enumerate(findings):
        errs = validate_finding(f)
        testcase.assertEqual(errs, [], f"finding[{idx}] invalid C2: {errs}")
    for idx, m in enumerate(messages):
        errs = validate_message(m)
        testcase.assertEqual(errs, [], f"message[{idx}] invalid C3: {errs}")
        if expected_audience is not None:
            testcase.assertEqual(m["audience"], expected_audience)
    return data


class AgentSkillTest(unittest.TestCase):
    @unittest.skipUnless(SKILL_PATH.is_file(), "agent skill file not bundled in repo")
    def test_skill_exists_and_has_required_guidance(self):
        self.assertTrue(SKILL_PATH.is_file(), f"missing skill file: {SKILL_PATH}")
        text = SKILL_PATH.read_text(encoding="utf-8")
        self.assertIn("name: pitwall", text)
        self.assertIn("--dry-run", text)
        lower = text.lower()
        self.assertTrue(
            "ask" in lower and "human" in lower,
            "SKILL.md must instruct agents to dry-run and ask the human before applying fixes",
        )
        self.assertIn("pitwall diagnose", text)
        self.assertIn("pitwall watch", text)

    @unittest.skipUnless(SKILL_PATH.is_file(), "agent skill file not bundled in repo")
    def test_skill_fixture_bash_commands_run_and_validate(self):
        self.assertTrue(SKILL_PATH.is_file(), f"missing skill file: {SKILL_PATH}")
        text = SKILL_PATH.read_text(encoding="utf-8")
        blocks = [m.strip() for m in _BASH_FENCE_RE.findall(text)]
        fixture_blocks = [b for b in blocks if "tests/fixtures" in b]
        self.assertGreaterEqual(
            len(fixture_blocks),
            2,
            "SKILL.md must include runnable fenced bash examples referencing tests/fixtures",
        )

        for idx, block in enumerate(fixture_blocks):
            proc = subprocess.run(
                ["bash", "-euo", "pipefail", "-c", block],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"SKILL.md bash block #{idx} failed (rc={proc.returncode}):\n{block}\nstderr:\n{proc.stderr}",
            )
            out = proc.stdout.strip()
            if out.startswith("{"):
                data = json.loads(out)
                _assert_valid_report(self, data)

    def test_diagnose_json_calm_and_empty_file_are_ok(self):
        proc = subprocess.run(
            [sys.executable, "-m", "pitwall", "diagnose", str(CALM_FIXTURE), "--json"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = _assert_valid_report(self, json.loads(proc.stdout), expected_audience="ops")
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["findings"], [])
        self.assertEqual(data["messages"], [])

        with tempfile.NamedTemporaryFile("w", suffix=".jsonl") as empty:
            proc_empty = subprocess.run(
                [sys.executable, "-m", "pitwall", "diagnose", empty.name, "--json"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_empty.returncode, 0, proc_empty.stderr)
            empty_data = _assert_valid_report(self, json.loads(proc_empty.stdout))
            self.assertEqual(empty_data["status"], "ok")

    def test_diagnose_json_noisy_neighbor_degraded_with_impact(self):
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "pitwall",
                "diagnose",
                str(NOISY_FIXTURE),
                "--json",
                "--audience",
                "trader",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = _assert_valid_report(self, json.loads(proc.stdout), expected_audience="trader")
        self.assertEqual(data["status"], "degraded")
        kinds = {f["kind"] for f in data["findings"]}
        self.assertIn("cpu_contention", kinds)
        # impact model must be wired into CLI
        self.assertIn("impact", data["findings"][0])
        self.assertIn("delay_ms_per_s", data["findings"][0]["impact"])

    def test_watch_stdin_json_duration_calm_and_degraded(self):
        calm_text = CALM_FIXTURE.read_text(encoding="utf-8")
        proc_ok = subprocess.run(
            [sys.executable, "-m", "pitwall", "watch", "--stdin", "--json", "--duration", "5"],
            cwd=ROOT,
            input=calm_text,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr)
        ok_data = _assert_valid_report(self, json.loads(proc_ok.stdout), expected_audience="ops")
        self.assertEqual(ok_data["status"], "ok")

        storm_text = SYSCALL_FIXTURE.read_text(encoding="utf-8")
        proc_deg = subprocess.run(
            [
                sys.executable,
                "-m",
                "pitwall",
                "watch",
                "--stdin",
                "--json",
                "--duration",
                "5",
                "--audience",
                "dev",
            ],
            cwd=ROOT,
            input=storm_text,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_deg.returncode, 0, proc_deg.stderr)
        deg_data = _assert_valid_report(self, json.loads(proc_deg.stdout), expected_audience="dev")
        self.assertEqual(deg_data["status"], "degraded")
        self.assertIn("syscall_storm", {f["kind"] for f in deg_data["findings"]})

    def test_watch_duration_bounds_and_missing_observer(self):
        proc_bad = subprocess.run(
            [sys.executable, "-m", "pitwall", "watch", "--stdin", "--json", "--duration", "0"],
            cwd=ROOT,
            input="",
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc_bad.returncode, 0)
        self.assertTrue(proc_bad.stderr.strip())

        proc_missing = subprocess.run(
            [
                sys.executable,
                "-m",
                "pitwall",
                "watch",
                "--json",
                "--duration",
                "1",
                "--pid",
                "1",
                "--observer",
                "/nonexistent/pitwall-observer",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_missing.returncode, 2)
        self.assertTrue(proc_missing.stderr.strip())

    def test_watch_duration_stops_slow_stream_promptly(self):
        sample = json.dumps(
            {
                "v": 1,
                "timestamp": 1765300001,
                "ts_ms": 1765300001000,
                "event": "sample",
                "pid": 4242,
                "interval_ms": 1000,
                "syscall_count": 100,
                "syscall_errors": 0,
                "unmatched_exits": 0,
                "start_failures": 0,
                "syscall_duration_histogram": [100, 0, 0, 0, 0],
            }
        )
        feeder = subprocess.Popen(
            [
                sys.executable,
                "-c",
                (
                    "import sys, time\n"
                    f"line = {sample!r}\n"
                    "for _ in range(100):\n"
                    "    try:\n"
                    "        print(line, flush=True)\n"
                    "    except BrokenPipeError:\n"
                    "        break\n"
                    "    time.sleep(0.05)\n"
                ),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        t0 = time.monotonic()
        try:
            assert feeder.stdout is not None
            proc = subprocess.run(
                [sys.executable, "-m", "pitwall", "watch", "--stdin", "--json", "--duration", "0.2"],
                cwd=ROOT,
                stdin=feeder.stdout,
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
            )
            feeder.stdout.close()
        finally:
            if feeder.poll() is None:
                feeder.terminate()
                try:
                    feeder.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    feeder.kill()
                    feeder.wait()
        elapsed = time.monotonic() - t0
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertLess(elapsed, 2.0, f"watch --duration 0.2 took {elapsed:.2f}s")
        data = _assert_valid_report(self, json.loads(proc.stdout))
        self.assertEqual(data["status"], "ok")


if __name__ == "__main__":
    unittest.main()
