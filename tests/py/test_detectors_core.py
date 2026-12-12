"""Unit tests for the core Pitwall detectors (task D3.2)."""

from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path
from typing import Any

from pitwall.baseline import RobustBaseline
from pitwall.contracts import validate_finding
from pitwall.detectors import discover
from pitwall.engine import Engine, EngineContext
from pitwall.model import Culprit, Event, Finding, Sample
from pitwall.reader import read_file
from pitwall.window import PidWindow
from tests.helpers import ROOT

SAMPLES_DIR = ROOT / "tests" / "fixtures" / "samples"
TARGET_PID = 4242
CULPRIT_PID = 4411
BASE_TS = 1765300000

CORE_KINDS = frozenset(
    {
        "cpu_contention",
        "page_fault_storm",
        "migration_jitter",
        "lock_contention",
        "blocked_io",
        "latency_regression",
    }
)


class SampleClock:
    """Clock synced to each record's ts_ms during replay."""

    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def load_dicts(name: str) -> list[dict[str, Any]]:
    """Load raw JSONL dicts from a fixture file under tests/fixtures/samples/."""
    path = SAMPLES_DIR / name
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def dicts_to_records(rows: list[dict[str, Any]]) -> list[Sample | Event]:
    """Convert C1 JSON dicts into Sample/Event instances."""
    out: list[Sample | Event] = []
    for d in rows:
        if d.get("event") == "sample":
            out.append(Sample.from_dict(d))
        else:
            out.append(Event.from_dict(d))
    return out


def run_records(
    records: list[Sample | Event],
    *,
    baseline: RobustBaseline | None = None,
    cooldown_s: float = 60.0,
    ncpus: int | None = None,
) -> list[Finding]:
    """Run records through the full Engine with all discovered detectors and validate findings."""
    clock = SampleClock()
    ctx = EngineContext(now=clock, cooldown_s=cooldown_s)
    if ncpus is not None:
        setattr(ctx, "ncpus", ncpus)
    eng = Engine(
        baseline=baseline if baseline is not None else RobustBaseline(),
        ctx=ctx,
    )
    findings: list[Finding] = []
    for rec in records:
        clock.t = rec.ts_ms / 1000.0
        findings.extend(eng.process(rec))
    for f in findings:
        errs = validate_finding(f.to_dict())
        assert errs == [], f"invalid C2 finding {f.kind}: {errs}"
    return findings


def run_fixture(
    name: str,
    *,
    baseline: RobustBaseline | None = None,
    cooldown_s: float = 60.0,
    ncpus: int | None = None,
) -> list[Finding]:
    """Run a fixture JSONL file through the full Engine."""
    return run_records(
        list(read_file(SAMPLES_DIR / name)),
        baseline=baseline,
        cooldown_s=cooldown_s,
        ncpus=ncpus,
    )


def _calm_copy(limit: int = 70) -> list[dict[str, Any]]:
    return copy.deepcopy(load_dicts("calm.jsonl")[:limit])


class CoreDetectorsTest(unittest.TestCase):
    def test_all_core_detectors_discovered(self) -> None:
        reg = discover()
        self.assertTrue(CORE_KINDS.issubset(reg.keys()), f"missing detectors: {CORE_KINDS - set(reg)}")

    def test_calm_fixture_zero_findings(self) -> None:
        findings = run_fixture("calm.jsonl")
        self.assertEqual(findings, [], f"calm.jsonl produced unexpected findings: {[f.kind for f in findings]}")

    def test_noisy_neighbor_fixture(self) -> None:
        findings = run_fixture("noisy-neighbor.jsonl", cooldown_s=60.0)
        self.assertEqual({f.kind for f in findings}, {"cpu_contention"})
        self.assertEqual(len(findings), 1)
        f = findings[0]
        self.assertEqual(f.culprit, Culprit(CULPRIT_PID, "backup-job"))
        self.assertEqual(f.fix.action, "pin_cpu")
        self.assertEqual(f.fix.target_pid, TARGET_PID)
        self.assertTrue(f.fix.reversible)
        self.assertNotEqual(f.fix.params.get("cpu"), 3)
        self.assertIn(3, f.fix.params.get("avoid_cpus", []))
        alts = {a["action"]: a for a in f.fix.params.get("alternatives", [])}
        self.assertIn("renice", alts)
        self.assertIn("cap_cpu", alts)
        self.assertEqual(alts["renice"]["target_pid"], CULPRIT_PID)
        self.assertEqual(alts["cap_cpu"]["target_pid"], CULPRIT_PID)
        self.assertGreaterEqual(f.confidence, 0.8)
        self.assertEqual(f.confidence, 0.9)
        self.assertGreaterEqual(f.ts_ms, (BASE_TS + 42) * 1000)
        self.assertLessEqual(f.ts_ms, (BASE_TS + 45) * 1000)
        self.assertIn("runnable_delay_ms", {e.metric for e in f.evidence})

        # No findings after problem stops at sec 70.
        all_findings = run_fixture("noisy-neighbor.jsonl", cooldown_s=0.0)
        self.assertGreater(len(all_findings), 0)
        self.assertEqual({x.kind for x in all_findings}, {"cpu_contention"})
        after_fix = [x for x in all_findings if x.ts_ms > (BASE_TS + 71) * 1000]
        self.assertEqual(after_fix, [], f"unexpected findings after fix: {after_fix}")

        # Picks highest CPU not in avoid_cpus when ncpus=4.
        findings_4cpu = run_fixture("noisy-neighbor.jsonl", cooldown_s=60.0, ncpus=4)
        self.assertEqual(len(findings_4cpu), 1)
        self.assertEqual(findings_4cpu[0].fix.params["cpu"], 2)

    def test_page_fault_storm_fixture(self) -> None:
        findings = run_fixture("page-fault-storm.jsonl")
        self.assertEqual({f.kind for f in findings}, {"page_fault_storm"})
        self.assertEqual(len(findings), 1)
        f = findings[0]
        self.assertEqual(f.fix.action, "advice_only")
        self.assertGreaterEqual(f.confidence, 0.8)

    def test_migration_jitter_fixture(self) -> None:
        findings = run_fixture("migration-jitter.jsonl")
        self.assertEqual({f.kind for f in findings}, {"migration_jitter"})
        self.assertEqual(len(findings), 1)
        f = findings[0]
        self.assertEqual(f.fix.action, "pin_cpu")
        self.assertEqual(f.fix.target_pid, TARGET_PID)
        self.assertEqual(f.fix.params.get("cpu"), "current")
        self.assertTrue(f.fix.reversible)

    def test_startup_faults_cold_and_warm_baseline(self) -> None:
        # Cold baseline
        self.assertEqual(run_fixture("startup-faults.jsonl"), [])

        # Warm baseline trained on calm.jsonl (same PID)
        warm = RobustBaseline()
        for rec in read_file(SAMPLES_DIR / "calm.jsonl"):
            if isinstance(rec, Sample):
                warm.update(rec)
        findings_warm = run_fixture("startup-faults.jsonl", baseline=warm)
        self.assertNotIn("page_fault_storm", [f.kind for f in findings_warm])

        # Warm baseline + high msg.p99_us during secs 0..2 still suppressed (<10 s startup rule)
        warm2 = RobustBaseline()
        for rec in read_file(SAMPLES_DIR / "calm.jsonl"):
            if isinstance(rec, Sample):
                warm2.update(rec)
        rows = load_dicts("startup-faults.jsonl")
        for sec in range(3):
            rows[sec]["msg"]["p99_us"] = 2000
        findings_warm2 = run_records(dicts_to_records(rows), baseline=warm2)
        self.assertNotIn("page_fault_storm", [f.kind for f in findings_warm2])

    def test_syscall_storm_and_fsync_storm_no_spurious_core_findings(self) -> None:
        ss = run_fixture("syscall-storm.jsonl")
        self.assertEqual({f.kind for f in ss}, {"syscall_storm"})
        fs = run_fixture("fsync-storm.jsonl")
        self.assertEqual({f.kind for f in fs}, {"fsync_per_message"})

    def test_cpu_contention_self_contention(self) -> None:
        rows = _calm_copy()
        for d in rows[40:]:
            d["runnable_delay_ms"] = 250.0
            d["off_cpu_runnable_ms"] = 250.0
            d["wait_culprits"] = [{"pid": TARGET_PID, "comm": "md-net-consumer", "cpu": 3, "wait_ms": 235.0}]
            d["msg"]["p99_us"] = 2500
        findings = run_records(dicts_to_records(rows))
        self.assertEqual({f.kind for f in findings}, {"cpu_contention"})
        self.assertEqual(len(findings), 1)
        f = findings[0]
        self.assertIn("self-contention", f.summary.lower())
        self.assertEqual(f.fix.action, "advice_only")
        self.assertIsNone(f.culprit)

    def test_cpu_contention_no_dominant_culprit(self) -> None:
        rows = _calm_copy()
        for d in rows[40:]:
            d["runnable_delay_ms"] = 240.0
            d["off_cpu_runnable_ms"] = 240.0
            d["wait_culprits"] = [
                {"pid": 5001, "comm": "worker-a", "cpu": 1, "wait_ms": 70.0},
                {"pid": 5002, "comm": "worker-b", "cpu": 2, "wait_ms": 70.0},
                {"pid": 5003, "comm": "worker-c", "cpu": 3, "wait_ms": 70.0},
            ]
        findings = run_records(dicts_to_records(rows))
        self.assertEqual({f.kind for f in findings}, {"cpu_contention"})
        self.assertEqual(len(findings), 1)
        f = findings[0]
        self.assertIsNone(f.culprit)
        self.assertEqual(f.fix.action, "advice_only")
        self.assertEqual(f.confidence, 0.6)

    def test_cpu_contention_medium_confidence(self) -> None:
        rows = _calm_copy()
        for d in rows[40:]:
            d["runnable_delay_ms"] = 200.0
            d["off_cpu_runnable_ms"] = 200.0
            d["wait_culprits"] = [
                {"pid": CULPRIT_PID, "comm": "backup-job", "cpu": 3, "wait_ms": 130.0},
                {"pid": 5002, "comm": "other-job", "cpu": 3, "wait_ms": 70.0},
            ]
        findings = run_records(dicts_to_records(rows))
        self.assertEqual({f.kind for f in findings}, {"cpu_contention"})
        self.assertEqual(len(findings), 1)
        f = findings[0]
        self.assertEqual(f.culprit, Culprit(CULPRIT_PID, "backup-job"))
        self.assertEqual(f.fix.action, "pin_cpu")
        self.assertEqual(f.confidence, 0.8)

    def test_cpu_contention_all_cpus_contended_falls_back_to_renice(self) -> None:
        rows = _calm_copy()
        for d in rows[40:]:
            d["runnable_delay_ms"] = 250.0
            d["off_cpu_runnable_ms"] = 250.0
            d["wait_culprits"] = [{"pid": CULPRIT_PID, "comm": "backup-job", "cpu": 0, "wait_ms": 230.0}]
        findings = run_records(dicts_to_records(rows), ncpus=1)
        self.assertEqual({f.kind for f in findings}, {"cpu_contention"})
        self.assertEqual(len(findings), 1)
        f = findings[0]
        self.assertEqual(f.fix.action, "renice")
        self.assertEqual(f.fix.target_pid, CULPRIT_PID)

    def test_page_fault_storm_without_msg_fires_at_0_6(self) -> None:
        rows = _calm_copy()
        for i, d in enumerate(rows):
            d.pop("msg", None)
            if i >= 40:
                d["minor_page_faults"] = 7000
                d["page_faults"] = 7000
        findings = run_records(dicts_to_records(rows))
        self.assertEqual({f.kind for f in findings}, {"page_fault_storm"})
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].confidence, 0.6)

    def test_page_fault_storm_requires_latency_when_msg_present(self) -> None:
        rows = _calm_copy()
        for d in rows[40:]:
            d["minor_page_faults"] = 7000
            d["page_faults"] = 7000
        findings = run_records(dicts_to_records(rows))
        self.assertNotIn("page_fault_storm", [f.kind for f in findings])

    def test_migration_jitter_without_msg_uses_runnable_delay(self) -> None:
        rows = _calm_copy()
        for i, d in enumerate(rows):
            d.pop("msg", None)
            if i >= 40:
                d["cpu_migrations"] = 450
                d["runnable_delay_ms"] = 40.0
                d["off_cpu_runnable_ms"] = 40.0
                d["wait_culprits"] = []
        findings = run_records(dicts_to_records(rows))
        self.assertEqual({f.kind for f in findings}, {"migration_jitter"})
        self.assertEqual(len(findings), 1)

    def test_lock_contention(self) -> None:
        rows = _calm_copy()
        for d in rows[40:]:
            d["voluntary_switches"] = 5000
            d["context_switches"] = 5005
            d["syscalls_top"] = [
                {"name": "futex", "nr": 202, "count": 4800, "errors": 0, "total_us": 450000, "max_us": 5000},
                *d["syscalls_top"][:2],
            ]
        findings = run_records(dicts_to_records(rows))
        self.assertEqual({f.kind for f in findings}, {"lock_contention"})
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].fix.action, "advice_only")

    def test_blocked_io_read(self) -> None:
        rows = _calm_copy()
        for d in rows[40:]:
            d["off_cpu_blocked_ms"] = 990.0
            d["syscalls_top"] = [
                {"name": "read", "nr": 0, "count": 200, "errors": 0, "total_us": 600000, "max_us": 8000},
                *d["syscalls_top"][:2],
            ]
        findings = run_records(dicts_to_records(rows))
        self.assertEqual({f.kind for f in findings}, {"blocked_io"})
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].fix.action, "advice_only")

    def test_blocked_io_yields_to_fsync_per_message(self) -> None:
        rows = _calm_copy()
        for d in rows[40:]:
            d["off_cpu_blocked_ms"] = 990.0
            d["syscalls_top"] = [
                {"name": "fsync", "nr": 74, "count": 950, "errors": 0, "total_us": 640000, "max_us": 12000},
                *d["syscalls_top"][:2],
            ]
        findings = run_records(dicts_to_records(rows))
        self.assertEqual({f.kind for f in findings}, {"fsync_per_message"})

    def test_latency_regression(self) -> None:
        rows = _calm_copy()
        for d in rows[40:]:
            d["msg"]["p99_us"] = 3000
        findings = run_records(dicts_to_records(rows))
        self.assertEqual({f.kind for f in findings}, {"latency_regression"})
        self.assertEqual(len(findings), 1)
        f = findings[0]
        self.assertEqual(f.fix.action, "advice_only")
        self.assertEqual(f.confidence, 0.6)
        self.assertEqual(f.evidence[0].metric, "msg.p99_us")
        self.assertEqual(len(f.evidence), 4)

    def test_two_sample_blip_produces_nothing(self) -> None:
        def mutate_cpu(d: dict[str, Any]) -> None:
            d["runnable_delay_ms"] = 250.0
            d["wait_culprits"] = [{"pid": CULPRIT_PID, "comm": "backup-job", "cpu": 3, "wait_ms": 235.0}]
            d["msg"]["p99_us"] = 2500

        def mutate_faults(d: dict[str, Any]) -> None:
            d["minor_page_faults"] = 7000
            d["page_faults"] = 7000
            d["msg"]["p99_us"] = 2000

        def mutate_mig(d: dict[str, Any]) -> None:
            d["cpu_migrations"] = 480
            d["runnable_delay_ms"] = 42.0
            d["msg"]["p99_us"] = 1650

        def mutate_lock(d: dict[str, Any]) -> None:
            d["voluntary_switches"] = 5000
            d["context_switches"] = 5005
            d["syscalls_top"][0] = {"name": "futex", "nr": 202, "count": 4800, "errors": 0, "total_us": 450000, "max_us": 5000}

        def mutate_io(d: dict[str, Any]) -> None:
            d["off_cpu_blocked_ms"] = 990.0
            d["syscalls_top"][0] = {"name": "read", "nr": 0, "count": 200, "errors": 0, "total_us": 600000, "max_us": 8000}

        def mutate_lat(d: dict[str, Any]) -> None:
            d["msg"]["p99_us"] = 3000

        for label, fn in (
            ("cpu_contention", mutate_cpu),
            ("page_fault_storm", mutate_faults),
            ("migration_jitter", mutate_mig),
            ("lock_contention", mutate_lock),
            ("blocked_io", mutate_io),
            ("latency_regression", mutate_lat),
        ):
            rows = _calm_copy()
            for sec in (40, 41):
                fn(rows[sec])
            findings = run_records(dicts_to_records(rows))
            self.assertEqual(findings, [], f"2-sample blip for {label} emitted {findings}")

    def test_baseline_not_ready_produces_nothing(self) -> None:
        for fixture in ("noisy-neighbor.jsonl", "page-fault-storm.jsonl", "migration-jitter.jsonl"):
            findings = run_fixture(fixture, baseline=RobustBaseline(warmup_n=1000))
            self.assertEqual(findings, [], f"not-ready baseline emitted on {fixture}: {findings}")

    def test_minimal_samples_and_zero_interval_no_crash(self) -> None:
        reg = discover()
        ctx = EngineContext()
        base = RobustBaseline(warmup_n=1)
        win = PidWindow(TARGET_PID)
        for sec in range(3):
            s = Sample.from_dict(
                {
                    "v": 1,
                    "timestamp": BASE_TS + sec,
                    "ts_ms": (BASE_TS + sec) * 1000,
                    "event": "sample",
                    "pid": TARGET_PID,
                    "interval_ms": 0,
                    "syscall_count": 100,
                    "syscall_errors": 0,
                    "unmatched_exits": 0,
                    "start_failures": 0,
                    "syscall_duration_histogram": [100, 0, 0, 0, 0],
                }
            )
            base.update(s)
            win.append(s)
        for kind in CORE_KINDS:
            out = reg[kind](win, base, ctx)
            self.assertEqual(out, [], f"{kind} fired on minimal zero-interval samples: {out}")


if __name__ == "__main__":
    unittest.main()
