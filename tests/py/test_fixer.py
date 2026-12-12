"""Unit tests for the Pitwall fixer (task D4.1): plan, apply, guardrails, journal, undo."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from pitwall.contracts import validate_action
from pitwall.model import Culprit, Evidence, Finding, Fix
from tests.helpers import ROOT


def _spawn_sleeper(threads: int = 1) -> subprocess.Popen[str]:
    """Spawn a short-lived Python child with `threads` threads and wait until READY."""
    script = (
        "import threading, time, sys\n"
        f"for _ in range({max(0, threads - 1)}):\n"
        "    t = threading.Thread(target=time.sleep, args=(30,), daemon=True)\n"
        "    t.start()\n"
        "print('READY', flush=True)\n"
        "time.sleep(30)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None
    line = proc.stdout.readline().strip()
    if line != "READY":
        proc.kill()
        proc.wait(timeout=5)
        raise RuntimeError(f"sleeper failed to start: {line!r}")
    return proc


def _stop_proc(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
    if proc.stdout:
        proc.stdout.close()
    if proc.stderr:
        proc.stderr.close()


def _task_ids(pid: int) -> list[int]:
    return sorted(int(name) for name in os.listdir(f"/proc/{pid}/task") if name.isdigit())


def _find_kernel_thread_pid() -> int:
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        pid = int(name)
        if pid == 2:
            return 2
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
            fields = stat[stat.rfind(")") + 2 :].split()
            if int(fields[1]) == 2:
                return pid
        except OSError:
            continue
    return 2


def _make_finding(
    kind: str,
    *,
    pid: int = 4242,
    action: str = "advice_only",
    target_pid: int | None = None,
    params: dict[str, Any] | None = None,
    culprit: Culprit | None = None,
) -> Finding:
    return Finding(
        kind=kind,
        severity="warn",
        ts_ms=1765300042000,
        pid=pid,
        comm="md-net-consumer",
        summary=f"{kind} summary",
        culprit=culprit,
        evidence=[Evidence("runnable_delay_ms", 250.0, 0.5, "ms")],
        fix=Fix(
            action=action,
            target_pid=pid if target_pid is None else target_pid,
            params=dict(params or {}),
            reversible=True,
            description=f"{action} description",
        ),
        confidence=0.9,
    )


def _assert_valid_c4(tc: unittest.TestCase, result: Any) -> dict[str, Any]:
    d = result.to_dict()
    errs = validate_action(d)
    tc.assertEqual(errs, [], f"invalid C4 action result: {errs}")
    return d


class FixerTest(unittest.TestCase):
    def test_plan_for_every_finding_kind(self) -> None:
        from pitwall.fixer import apply, plan

        f_cpu = _make_finding(
            "cpu_contention",
            pid=4242,
            action="pin_cpu",
            target_pid=4242,
            params={"cpu": 3, "avoid_cpus": [1]},
            culprit=Culprit(4411, "backup-job"),
        )
        act_cpu = plan(f_cpu)
        self.assertEqual(act_cpu.action, "pin_cpu")
        self.assertEqual(act_cpu.target_pid, 4242)
        self.assertEqual(act_cpu.params["cpu"], 3)
        self.assertEqual(act_cpu.allowed_pids, frozenset({4242, 4411}))

        # Also accepts C2 dict
        act_dict = plan(f_cpu.to_dict())
        self.assertEqual(act_dict.action, "pin_cpu")
        self.assertEqual(act_dict.target_pid, 4242)
        self.assertEqual(act_dict.allowed_pids, frozenset({4242, 4411}))

        # migration_jitter -> pin_cpu current
        act_mig = plan(_make_finding("migration_jitter", action="pin_cpu", params={"cpu": "current"}))
        self.assertEqual(act_mig.action, "pin_cpu")
        self.assertEqual(act_mig.params["cpu"], "current")

        # renice & cap_cpu
        act_renice = plan(_make_finding("cpu_contention", action="renice", target_pid=4411, culprit=Culprit(4411, "backup-job")))
        self.assertEqual(act_renice.action, "renice")
        self.assertEqual(act_renice.target_pid, 4411)
        self.assertEqual(act_renice.params["nice"], 10)

        act_cap = plan(_make_finding("cpu_contention", action="cap_cpu", target_pid=4411, culprit=Culprit(4411, "backup-job")))
        self.assertEqual(act_cap.action, "cap_cpu")
        self.assertEqual(act_cap.target_pid, 4411)
        self.assertIn("cpu_max", act_cap.params)

        # All advice_only kinds (including self-contention)
        with tempfile.TemporaryDirectory() as tmp:
            journal = Path(tmp) / "actions.jsonl"
            for kind in (
                "cpu_contention",
                "page_fault_storm",
                "lock_contention",
                "blocked_io",
                "latency_regression",
                "syscall_storm",
                "fsync_per_message",
            ):
                act = plan(_make_finding(kind, action="advice_only"))
                self.assertEqual(act.action, "advice_only")
                res = apply(act, journal_path=journal)
                _assert_valid_c4(self, res)
                self.assertEqual(res.status, "refused")
                self.assertIn("nothing to apply", res.detail.lower())
            self.assertFalse(journal.exists())

    def test_dry_run_returns_planned_and_changes_nothing(self) -> None:
        from pitwall.fixer import apply, plan

        proc = _spawn_sleeper(threads=1)
        try:
            orig_aff = os.sched_getaffinity(proc.pid)
            orig_nice = os.getpriority(os.PRIO_PROCESS, proc.pid)
            target_cpu = sorted(orig_aff)[-1]
            with tempfile.TemporaryDirectory() as tmp:
                journal = Path(tmp) / "actions.jsonl"
                for action_name, params in (
                    ("pin_cpu", {"cpu": target_cpu}),
                    ("renice", {"nice": 5}),
                    ("cap_cpu", {}),
                ):
                    act = plan(_make_finding("cpu_contention", pid=proc.pid, action=action_name, params=params))
                    res = apply(act, dry_run=True, journal_path=journal)
                    _assert_valid_c4(self, res)
                    self.assertEqual(res.status, "planned")
                    self.assertTrue(res.dry_run)
                self.assertEqual(os.sched_getaffinity(proc.pid), orig_aff)
                self.assertEqual(os.getpriority(os.PRIO_PROCESS, proc.pid), orig_nice)
                self.assertFalse(journal.exists())
        finally:
            _stop_proc(proc)

    def test_pin_cpu_all_threads_and_undo_restores(self) -> None:
        from pitwall.fixer import apply, plan, undo

        proc = _spawn_sleeper(threads=3)
        try:
            tids = _task_ids(proc.pid)
            self.assertGreaterEqual(len(tids), 3)
            orig_masks = {tid: os.sched_getaffinity(tid) for tid in tids}
            target_cpu = sorted(orig_masks[proc.pid])[-1]

            with tempfile.TemporaryDirectory() as tmp:
                journal = Path(tmp) / "actions.jsonl"
                act = plan(_make_finding("cpu_contention", pid=proc.pid, action="pin_cpu", params={"cpu": target_cpu}))
                res = apply(act, journal_path=journal)
                _assert_valid_c4(self, res)
                self.assertEqual(res.status, "applied")
                self.assertFalse(res.dry_run)
                self.assertTrue(res.undo_token.startswith(f"pin_cpu:{proc.pid}:"))

                for tid in tids:
                    self.assertEqual(os.sched_getaffinity(tid), {target_cpu})

                # Duplicate application refused
                dup = apply(act, journal_path=journal)
                _assert_valid_c4(self, dup)
                self.assertEqual(dup.status, "refused")

                # Undo restores all threads
                undone = undo(res.undo_token, journal_path=journal)
                _assert_valid_c4(self, undone)
                self.assertEqual(undone.status, "undone")
                for tid in tids:
                    self.assertEqual(os.sched_getaffinity(tid), orig_masks[tid])

                # Also test params={"cpu": "current"}
                act_cur = plan(_make_finding("migration_jitter", pid=proc.pid, action="pin_cpu", params={"cpu": "current"}))
                res_cur = apply(act_cur, journal_path=journal)
                _assert_valid_c4(self, res_cur)
                self.assertEqual(res_cur.status, "applied")
                for tid in tids:
                    self.assertEqual(len(os.sched_getaffinity(tid)), 1)
                undone_cur = undo(res_cur.undo_token, journal_path=journal)
                _assert_valid_c4(self, undone_cur)
                self.assertEqual(undone_cur.status, "undone")
                for tid in tids:
                    self.assertEqual(os.sched_getaffinity(tid), orig_masks[tid])
        finally:
            _stop_proc(proc)

    @unittest.skipIf(os.geteuid() == 0, "requires non-root to verify permission error on renice undo")
    def test_renice_child_and_undo_requires_root(self) -> None:
        from pitwall.fixer import apply, plan, undo

        proc = _spawn_sleeper(threads=1)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                journal = Path(tmp) / "actions.jsonl"
                act = plan(_make_finding("cpu_contention", pid=proc.pid, action="renice", params={"nice": 5}))
                res = apply(act, journal_path=journal)
                _assert_valid_c4(self, res)
                self.assertEqual(res.status, "applied")
                self.assertEqual(os.getpriority(os.PRIO_PROCESS, proc.pid), 5)

                undone = undo(res.undo_token, journal_path=journal)
                _assert_valid_c4(self, undone)
                self.assertEqual(undone.status, "failed")
                self.assertIn("run pitwall with sudo for fixes", undone.detail.lower())
        finally:
            _stop_proc(proc)

    def test_guardrails_refuse_protected_and_unrelated_pids(self) -> None:
        from pitwall.fixer import Action, apply, plan

        proc = _spawn_sleeper(threads=1)
        unrelated = _spawn_sleeper(threads=1)
        try:
            kthread_pid = _find_kernel_thread_pid()
            with tempfile.TemporaryDirectory() as tmp:
                journal = Path(tmp) / "actions.jsonl"

                for bad_pid in (1, os.getpid(), kthread_pid):
                    act = Action(
                        finding_id=f"cpu_contention:{bad_pid}:1",
                        action="pin_cpu",
                        target_pid=bad_pid,
                        params={"cpu": 0},
                        allowed_pids=frozenset({bad_pid}),
                    )
                    res = apply(act, journal_path=journal)
                    _assert_valid_c4(self, res)
                    self.assertEqual(res.status, "refused", f"pid {bad_pid} was not refused: {res}")

                # Unrelated pid not in finding target/culprit
                act_unrel = Action(
                    finding_id=f"cpu_contention:{proc.pid}:1",
                    action="pin_cpu",
                    target_pid=unrelated.pid,
                    params={"cpu": 0},
                    allowed_pids=frozenset({proc.pid}),
                )
                res_unrel = apply(act_unrel, journal_path=journal)
                _assert_valid_c4(self, res_unrel)
                self.assertEqual(res_unrel.status, "refused")

                # Protected observer pid
                act_obs = plan(_make_finding("cpu_contention", pid=proc.pid, action="pin_cpu", params={"cpu": 0}))
                res_obs = apply(act_obs, journal_path=journal, protected_pids={proc.pid})
                _assert_valid_c4(self, res_obs)
                self.assertEqual(res_obs.status, "refused")

                self.assertFalse(journal.exists())
        finally:
            _stop_proc(proc)
            _stop_proc(unrelated)

    def test_journal_round_trip_unknown_token_and_undo_all_reverse_order(self) -> None:
        from pitwall.fixer import apply, plan, undo, undo_all

        c1 = _spawn_sleeper(threads=1)
        c2 = _spawn_sleeper(threads=1)
        try:
            orig1 = os.sched_getaffinity(c1.pid)
            orig2 = os.sched_getaffinity(c2.pid)
            cpu1 = sorted(orig1)[-1]
            cpu2 = sorted(orig2)[-1]

            with tempfile.TemporaryDirectory() as tmp:
                journal = Path(tmp) / "actions.jsonl"

                # Unknown token
                bad_undo = undo("no-such-token", journal_path=journal)
                _assert_valid_c4(self, bad_undo)
                self.assertEqual(bad_undo.status, "failed")
                self.assertIn("unknown", bad_undo.detail.lower())

                r1 = apply(
                    plan(_make_finding("cpu_contention", pid=c1.pid, action="pin_cpu", params={"cpu": cpu1})),
                    journal_path=journal,
                )
                r2 = apply(
                    plan(_make_finding("cpu_contention", pid=c2.pid, action="pin_cpu", params={"cpu": cpu2})),
                    journal_path=journal,
                )
                self.assertEqual(r1.status, "applied")
                self.assertEqual(r2.status, "applied")

                lines = [ln for ln in journal.read_text(encoding="utf-8").splitlines() if ln.strip()]
                self.assertEqual(len(lines), 2)

                undone_list = undo_all(journal_path=journal)
                self.assertEqual(len(undone_list), 2)
                for item in undone_list:
                    _assert_valid_c4(self, item)
                    self.assertEqual(item.status, "undone")
                self.assertEqual(undone_list[0].undo_token, r2.undo_token)
                self.assertEqual(undone_list[1].undo_token, r1.undo_token)

                self.assertEqual(os.sched_getaffinity(c1.pid), orig1)
                self.assertEqual(os.sched_getaffinity(c2.pid), orig2)

                # Second undo_all does nothing; undoing already-undone token is refused
                self.assertEqual(undo_all(journal_path=journal), [])
                again = undo(r1.undo_token, journal_path=journal)
                _assert_valid_c4(self, again)
                self.assertEqual(again.status, "refused")
        finally:
            _stop_proc(c1)
            _stop_proc(c2)

    @unittest.skipIf(os.geteuid() == 0, "requires non-root to verify cgroup permission failure")
    def test_cap_cpu_without_root_fails_with_permission_message(self) -> None:
        from pitwall.fixer import apply, plan

        proc = _spawn_sleeper(threads=1)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                journal = Path(tmp) / "actions.jsonl"
                act = plan(_make_finding("cpu_contention", pid=proc.pid, action="cap_cpu", params={}))
                res = apply(act, journal_path=journal)
                _assert_valid_c4(self, res)
                self.assertEqual(res.status, "failed")
                self.assertIn("run pitwall with sudo for fixes", res.detail.lower())
                self.assertFalse(journal.exists())
        finally:
            _stop_proc(proc)

    def test_cli_fix_apply_dry_run_and_undo_unknown(self) -> None:
        proc = _spawn_sleeper(threads=1)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_dir = Path(tmp)
                finding_path = tmp_dir / "finding.json"
                journal_path = tmp_dir / "actions.jsonl"
                f = _make_finding(
                    "cpu_contention",
                    pid=proc.pid,
                    action="pin_cpu",
                    params={"cpu": sorted(os.sched_getaffinity(proc.pid))[-1]},
                )
                finding_path.write_text(json.dumps(f.to_dict()), encoding="utf-8")

                p1 = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "pitwall",
                        "fix",
                        "apply",
                        str(finding_path),
                        "--dry-run",
                        "--journal",
                        str(journal_path),
                    ],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(p1.returncode, 0, p1.stderr)
                out1 = json.loads(p1.stdout)
                self.assertEqual(validate_action(out1), [])
                self.assertEqual(out1["status"], "planned")
                self.assertTrue(out1["dry_run"])

                p2 = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "pitwall",
                        "fix",
                        "undo",
                        "bogus-token",
                        "--journal",
                        str(journal_path),
                    ],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(p2.returncode, 3, p2.stderr)
                out2 = json.loads(p2.stdout)
                self.assertEqual(validate_action(out2), [])
                self.assertEqual(out2["status"], "failed")
        finally:
            _stop_proc(proc)


if __name__ == "__main__":
    unittest.main()
