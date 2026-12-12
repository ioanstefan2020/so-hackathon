"""Contract tests (C1-C4) and fixture validation for pitwall.contracts."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import ROOT, read_jsonl

SAMPLES_DIR = ROOT / "tests" / "fixtures" / "samples"
MAKE_SAMPLES = ROOT / "tests" / "fixtures" / "make_samples.py"

EXPECTED_SAMPLES = (
    "calm.jsonl",
    "noisy-neighbor.jsonl",
    "syscall-storm.jsonl",
    "fsync-storm.jsonl",
    "page-fault-storm.jsonl",
    "migration-jitter.jsonl",
    "startup-faults.jsonl",
)

# Hand-written examples copied from docs/CONTRACTS.md (C1-C4).
C1_SAMPLE_EXAMPLE = {
    "v": 1,
    "timestamp": 1765300001,
    "ts_ms": 1765300001000,
    "event": "sample",
    "pid": 4242,
    "interval_ms": 1000,
    "syscall_count": 5021,
    "syscall_errors": 0,
    "unmatched_exits": 0,
    "start_failures": 0,
    "syscall_duration_histogram": [4980, 35, 6, 0, 0],
    "runnable_delay_ms": 0.4,
    "wait_culprits": [],
}

C1_SLOW_WAIT_EXAMPLE = {
    "v": 1,
    "timestamp": 1765300021,
    "ts_ms": 1765300021000,
    "event": "slow_wait",
    "pid": 4242,
    "tid": 4242,
    "cpu": 3,
    "wait_us": 2900,
    "culprit": {"pid": 4411, "comm": "backup-job"},
}

C2_FINDING_EXAMPLE = {
    "v": 1,
    "id": "cpu_contention:4242:1765300021000",
    "kind": "cpu_contention",
    "severity": "warn",
    "ts_ms": 1765300021000,
    "pid": 4242,
    "comm": "md-net-consumer",
    "summary": "runnable 31% of the time; CPU 3 held by backup-job",
    "culprit": {"pid": 4411, "comm": "backup-job"},
    "evidence": [
        {"metric": "runnable_delay_ms", "value": 310.0, "baseline": 0.5, "unit": "ms/s"},
        {"metric": "msg.p99_us", "value": 3100, "baseline": 40, "unit": "us"},
    ],
    "impact": {
        "delay_ms_per_s": 310.0,
        "stale_ratio": 0.042,
        "est_cost_per_hour": 1260.0,
        "currency": "USD",
        "assumption": "$0.10 per stale-ms per symbol (configurable)",
    },
    "fix": {
        "action": "pin_cpu",
        "target_pid": 4242,
        "params": {"cpu": 7},
        "reversible": True,
        "description": "move the feed handler to idle CPU 7",
    },
    "confidence": 0.9,
}

C3_MESSAGE_EXAMPLE = {
    "v": 1,
    "finding_id": "cpu_contention:4242:1765300021000",
    "audience": "trader",
    "title": "Your price feed is 3 ms behind",
    "body": "backup-job is sharing its CPU. Traders saw stale prices 4% of the time (≈ $1,260/hour).",
    "actions": [
        {"label": "Fix it", "action": "apply"},
        {"label": "Why?", "action": "why"},
        {"label": "Snooze 1h", "action": "snooze"},
    ],
    "severity": "warn",
}

C4_ACTION_EXAMPLE = {
    "v": 1,
    "finding_id": "cpu_contention:4242:1765300021000",
    "action": "pin_cpu",
    "status": "applied",
    "undo_token": "pin_cpu:4242:0-23",
    "dry_run": False,
    "detail": "pid 4242 → CPU 7",
    "before": {"msg.p99_us": 3100},
    "after": {"msg.p99_us": 40},
    "verdict": "improved",
}


class ContractsTest(unittest.TestCase):
    def test_contract_examples_valid(self):
        from pitwall.contracts import (
            validate_action,
            validate_finding,
            validate_message,
            validate_observer_line,
        )

        self.assertEqual(validate_observer_line(C1_SAMPLE_EXAMPLE), [])
        self.assertEqual(validate_observer_line(C1_SLOW_WAIT_EXAMPLE), [])
        self.assertEqual(validate_finding(C2_FINDING_EXAMPLE), [])
        self.assertEqual(validate_message(C3_MESSAGE_EXAMPLE), [])
        self.assertEqual(validate_action(C4_ACTION_EXAMPLE), [])

        unverified = copy.deepcopy(C4_ACTION_EXAMPLE)
        unverified["verdict"] = ""
        self.assertEqual(validate_action(unverified), [])

    def test_forward_compat_and_optional_fields(self):
        from pitwall.contracts import (
            validate_action,
            validate_finding,
            validate_message,
            validate_observer_line,
        )

        minimal_sample = {
            "v": 1,
            "timestamp": 1765300001,
            "ts_ms": 1765300001000,
            "event": "sample",
            "pid": 4242,
            "interval_ms": 1000,
            "syscall_count": 10,
            "syscall_errors": 0,
            "unmatched_exits": 0,
            "start_failures": 0,
            "syscall_duration_histogram": [10, 0, 0, 0, 0],
            "future_metric": {"nested": True},
        }
        self.assertEqual(validate_observer_line(minimal_sample), [])

        finding = copy.deepcopy(C2_FINDING_EXAMPLE)
        finding["extra_field"] = 123
        self.assertEqual(validate_finding(finding), [])

        msg = copy.deepcopy(C3_MESSAGE_EXAMPLE)
        msg["extra_field"] = "ok"
        self.assertEqual(validate_message(msg), [])

        act = copy.deepcopy(C4_ACTION_EXAMPLE)
        act["extra_field"] = [1, 2]
        self.assertEqual(validate_action(act), [])

    def test_observer_line_rejections(self):
        from pitwall.contracts import validate_observer_line

        bad_cases = []

        d = copy.deepcopy(C1_SAMPLE_EXAMPLE)
        del d["pid"]
        bad_cases.append(("missing_pid", d))

        d = copy.deepcopy(C1_SAMPLE_EXAMPLE)
        d["syscall_duration_histogram"] = [1, 2, 3, 4]
        bad_cases.append(("hist_len_4", d))

        d = copy.deepcopy(C1_SAMPLE_EXAMPLE)
        d["syscall_errors"] = -1
        bad_cases.append(("negative_count", d))

        d = copy.deepcopy(C1_SAMPLE_EXAMPLE)
        d["syscall_count"] = "5021"
        bad_cases.append(("string_for_int", d))

        d = copy.deepcopy(C1_SAMPLE_EXAMPLE)
        d["syscall_count"] = True
        bad_cases.append(("bool_for_int", d))

        d = copy.deepcopy(C1_SAMPLE_EXAMPLE)
        d["event"] = "bogus_event"
        bad_cases.append(("unknown_event", d))

        d = copy.deepcopy(C1_SAMPLE_EXAMPLE)
        d["wait_culprits"] = [{"pid": 4411, "cpu": 3, "wait_ms": 12.0}]
        bad_cases.append(("wait_culprit_missing_comm", d))

        d = copy.deepcopy(C1_SAMPLE_EXAMPLE)
        d["msg"] = {
            "count": 100,
            "p50_us": 20,
            "p99_us": 40,
            "max_us": 60,
            "stale_ratio": 1.5,
        }
        bad_cases.append(("stale_ratio_gt_1", d))

        for name, obj in bad_cases:
            with self.subTest(name=name):
                errs = validate_observer_line(obj)
                self.assertTrue(errs, f"expected errors for {name}")

        self.assertTrue(validate_observer_line("not a dict"))

    def test_finding_message_action_rejections(self):
        from pitwall.contracts import (
            validate_action,
            validate_finding,
            validate_message,
        )

        f_kind = copy.deepcopy(C2_FINDING_EXAMPLE)
        f_kind["kind"] = "cosmic_rays"
        self.assertTrue(validate_finding(f_kind))

        f_fix = copy.deepcopy(C2_FINDING_EXAMPLE)
        f_fix["fix"]["action"] = "reboot_host"
        self.assertTrue(validate_finding(f_fix))

        f_sev = copy.deepcopy(C2_FINDING_EXAMPLE)
        f_sev["severity"] = "panic"
        self.assertTrue(validate_finding(f_sev))

        m_long = copy.deepcopy(C3_MESSAGE_EXAMPLE)
        m_long["title"] = "x" * 61
        self.assertTrue(validate_message(m_long))

        m_60 = copy.deepcopy(C3_MESSAGE_EXAMPLE)
        m_60["title"] = "x" * 60
        self.assertEqual(validate_message(m_60), [])

        m_body = copy.deepcopy(C3_MESSAGE_EXAMPLE)
        m_body["body"] = "y" * 241
        self.assertTrue(validate_message(m_body))

        m_aud = copy.deepcopy(C3_MESSAGE_EXAMPLE)
        m_aud["audience"] = "ceo"
        self.assertTrue(validate_message(m_aud))

        a_status = copy.deepcopy(C4_ACTION_EXAMPLE)
        a_status["status"] = "maybe"
        self.assertTrue(validate_action(a_status))

        a_verdict = copy.deepcopy(C4_ACTION_EXAMPLE)
        a_verdict["verdict"] = "unknown"
        self.assertTrue(validate_action(a_verdict))

    def test_all_sample_fixtures_validate(self):
        from pitwall.contracts import validate_observer_line

        for name in EXPECTED_SAMPLES:
            path = SAMPLES_DIR / name
            self.assertTrue(path.exists(), f"missing sample fixture {path}")
            rows = read_jsonl(path)
            self.assertGreater(len(rows), 0, f"empty fixture {path}")
            for idx, row in enumerate(rows, 1):
                with self.subTest(file=name, line=idx):
                    errs = validate_observer_line(row)
                    self.assertEqual(errs, [], f"{name}:{idx}: {errs}")

    def test_sample_fixture_shapes(self):
        noisy = read_jsonl(SAMPLES_DIR / "noisy-neighbor.jsonl")
        self.assertGreaterEqual(len(noisy), 100)
        culprits = [
            r for r in noisy
            if r.get("event") == "sample" and r.get("wait_culprits")
        ]
        self.assertTrue(
            any(c["comm"] == "backup-job" for r in culprits for c in r["wait_culprits"]),
            "noisy-neighbor must include backup-job in wait_culprits",
        )

        startup = read_jsonl(SAMPLES_DIR / "startup-faults.jsonl")
        late_faults = [
            r.get("page_faults", 0)
            for r in startup[5:]
            if r.get("event") == "sample"
        ]
        self.assertTrue(all(pf <= 5 for pf in late_faults),
                        "startup-faults must stay calm after first 3 s")

    def test_make_samples_deterministic(self):
        self.assertTrue(MAKE_SAMPLES.exists(), f"missing {MAKE_SAMPLES}")
        with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
            subprocess.run(
                [sys.executable, str(MAKE_SAMPLES), "--out", d1],
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                [sys.executable, str(MAKE_SAMPLES), "--out", d2],
                check=True,
                capture_output=True,
                text=True,
            )
            for name in EXPECTED_SAMPLES:
                b1 = (Path(d1) / name).read_bytes()
                b2 = (Path(d2) / name).read_bytes()
                self.assertEqual(b1, b2, f"{name} differs between runs")


if __name__ == "__main__":
    unittest.main()
