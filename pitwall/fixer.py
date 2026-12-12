"""Safe, reversible remediation actions with guardrails and an undo journal (contract C4)."""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from pitwall.model import Finding

DEFAULT_JOURNAL_PATH = Path.home() / ".cache" / "pitwall" / "actions.jsonl"
CGROUP_ROOT = Path("/sys/fs/cgroup")
ALLOWED_ACTIONS = frozenset({"pin_cpu", "renice", "cap_cpu", "advice_only"})
DEFAULT_RENICE = 10
DEFAULT_CAP_CPU_MAX = "20000 100000"
# Linux kernel task flag marking kernel threads in /proc/<pid>/stat.
PF_KTHREAD = 0x00200000
SUDO_HINT = "run pitwall with sudo for fixes"


@dataclass(frozen=True)
class Action:
    """Planned remediation extracted from a C2 Finding."""

    finding_id: str
    action: str
    target_pid: int
    params: dict[str, Any] = field(default_factory=dict)
    allowed_pids: frozenset[int] = field(default_factory=frozenset)
    description: str = ""
    reversible: bool = True


@dataclass(frozen=True)
class ActionResult:
    """Contract C4 result returned by apply(), undo(), and undo_all()."""

    finding_id: str
    action: str
    status: str
    undo_token: str = ""
    dry_run: bool = False
    detail: str = ""
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    verdict: str = ""
    v: int = 1

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a contract C4 JSON-compatible dict."""
        d: dict[str, Any] = {
            "v": self.v,
            "finding_id": self.finding_id,
            "action": self.action,
            "status": self.status,
            "undo_token": self.undo_token,
            "dry_run": self.dry_run,
            "detail": self.detail,
            "verdict": self.verdict,
        }
        if self.before is not None:
            d["before"] = dict(self.before)
        if self.after is not None:
            d["after"] = dict(self.after)
        return d


def plan(finding: Finding | dict[str, Any]) -> Action:
    """Extract a validated Action plan from a Finding instance or C2 dict."""
    if isinstance(finding, Finding):
        finding_id = finding.id or f"{finding.kind}:{finding.pid}:{finding.ts_ms}"
        base_pid = int(finding.pid)
        culprit_pid = int(finding.culprit.pid) if finding.culprit is not None else None
        action_name = str(finding.fix.action)
        target_pid = int(finding.fix.target_pid)
        params = dict(finding.fix.params)
        description = str(finding.fix.description)
        reversible = bool(finding.fix.reversible)
    else:
        kind = str(finding.get("kind", "unknown"))
        base_pid = int(finding.get("pid", 0))
        ts_ms = int(finding.get("ts_ms", 0))
        finding_id = str(finding.get("id") or f"{kind}:{base_pid}:{ts_ms}")
        culprit = finding.get("culprit")
        culprit_pid = (
            int(culprit["pid"])
            if isinstance(culprit, dict) and isinstance(culprit.get("pid"), int)
            else None
        )
        fix = finding.get("fix") or {}
        action_name = str(fix.get("action", "advice_only"))
        target_pid = int(fix.get("target_pid", base_pid))
        params = dict(fix.get("params") or {})
        description = str(fix.get("description", ""))
        reversible = bool(fix.get("reversible", True))

    allowed = {p for p in (base_pid, culprit_pid) if p is not None and p > 0}
    if action_name == "renice" and "nice" not in params:
        params["nice"] = DEFAULT_RENICE
    elif action_name == "cap_cpu" and "cpu_max" not in params:
        params["cpu_max"] = DEFAULT_CAP_CPU_MAX

    return Action(
        finding_id=finding_id,
        action=action_name,
        target_pid=target_pid,
        params=params,
        allowed_pids=frozenset(allowed),
        description=description,
        reversible=reversible,
    )


def _read_proc_stat(pid: int) -> list[str] | None:
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return None
    rparen = text.rfind(")")
    if rparen < 0:
        return None
    return text[rparen + 2 :].split()


def _is_kernel_thread(pid: int) -> bool:
    if pid == 2:
        return True
    fields = _read_proc_stat(pid)
    if fields is None or len(fields) < 7:
        return False
    try:
        ppid = int(fields[1])
        flags = int(fields[6])
    except ValueError:
        return False
    return ppid == 2 or (flags & PF_KTHREAD) != 0


def _is_observer_process(pid: int) -> bool:
    try:
        comm = Path(f"/proc/{pid}/comm").read_text(encoding="utf-8").strip()
        if comm == "observer":
            return True
    except OSError:
        pass
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
        argv0 = cmdline.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
        if Path(argv0).name == "observer":
            return True
    except OSError:
        pass
    return False


def _load_journal(journal_path: Path) -> list[dict[str, Any]]:
    if not journal_path.exists():
        return []
    entries: list[dict[str, Any]] = []
    for line in journal_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            entries.append(obj)
    return entries


def _append_journal(journal_path: Path, record: dict[str, Any]) -> None:
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    with journal_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, separators=(",", ":")) + "\n")


def _active_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    undone_tokens = {
        str(e["undo_token"])
        for e in entries
        if e.get("event") == "undo" and e.get("undo_token")
    }
    return [
        e
        for e in entries
        if e.get("event") == "apply"
        and e.get("undo_token")
        and str(e["undo_token"]) not in undone_tokens
    ]


def _unique_token(base: str, entries: list[dict[str, Any]]) -> str:
    seen = {str(e.get("undo_token", "")) for e in entries}
    if base not in seen:
        return base
    idx = 2
    while f"{base}#{idx}" in seen:
        idx += 1
    return f"{base}#{idx}"


def _format_cpu_mask(cpus: set[int] | list[int]) -> str:
    ordered = sorted(cpus)
    if not ordered:
        return "none"
    ranges: list[str] = []
    start = prev = ordered[0]
    for cpu in ordered[1:]:
        if cpu == prev + 1:
            prev = cpu
        else:
            ranges.append(f"{start}" if start == prev else f"{start}-{prev}")
            start = prev = cpu
    ranges.append(f"{start}" if start == prev else f"{start}-{prev}")
    return ",".join(ranges)


def _task_ids(pid: int) -> list[int]:
    task_dir = Path(f"/proc/{pid}/task")
    tids = [int(name) for name in os.listdir(task_dir) if name.isdigit()]
    return sorted(tids) if tids else [pid]


def _resolve_cpu(pid: int, raw_cpu: Any) -> int:
    if raw_cpu == "current":
        fields = _read_proc_stat(pid)
        if fields is not None and len(fields) > 36:
            try:
                cpu = int(fields[36])
                if cpu >= 0:
                    return cpu
            except ValueError:
                pass
        return min(os.sched_getaffinity(pid))
    if isinstance(raw_cpu, bool) or not isinstance(raw_cpu, int) or raw_cpu < 0:
        raise ValueError(f"invalid cpu target: {raw_cpu!r}")
    return raw_cpu


def _read_cgroup_v2_path(pid: int) -> str:
    text = Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.startswith("0::"):
            return line[3:].strip() or "/"
    raise ValueError(f"no cgroup v2 hierarchy entry for pid {pid}")


def _check_guardrails(
    action: Action,
    *,
    entries: list[dict[str, Any]],
    protected_pids: set[int] | None,
) -> str | None:
    if action.action not in ALLOWED_ACTIONS:
        return f"refused: unsupported action {action.action!r}"
    if action.action == "advice_only":
        return "advice_only: nothing to apply"
    pid = action.target_pid
    if pid <= 0:
        return f"refused: invalid target pid {pid}"
    if pid == 1:
        return "refused: never modify pid 1"
    if _is_kernel_thread(pid):
        return f"refused: pid {pid} is a kernel thread"
    if pid == os.getpid():
        return f"refused: never modify pitwall itself (pid {pid})"
    if protected_pids and pid in protected_pids:
        return f"refused: pid {pid} is a protected observer/tool process"
    if _is_observer_process(pid):
        return f"refused: pid {pid} is the observer process"
    if pid not in action.allowed_pids:
        return f"refused: pid {pid} is not the finding's target or culprit"
    for active in _active_entries(entries):
        if active.get("action") == action.action and active.get("target_pid") == pid:
            return f"refused: same action ({action.action}) already applied to pid {pid}"
    return None


def _refused(action: Action, reason: str, *, dry_run: bool) -> ActionResult:
    return ActionResult(
        finding_id=action.finding_id,
        action=action.action,
        status="refused",
        dry_run=dry_run,
        detail=reason,
    )


def _failed(action: Action, reason: str, *, dry_run: bool = False) -> ActionResult:
    return ActionResult(
        finding_id=action.finding_id,
        action=action.action,
        status="failed",
        dry_run=dry_run,
        detail=reason,
    )


def _apply_pin_cpu(
    action: Action, *, dry_run: bool, journal_path: Path, entries: list[dict[str, Any]]
) -> ActionResult:
    pid = action.target_pid
    cpu = _resolve_cpu(pid, action.params.get("cpu"))
    if dry_run:
        os.sched_getaffinity(pid)
        return ActionResult(
            finding_id=action.finding_id,
            action="pin_cpu",
            status="planned",
            dry_run=True,
            detail=f"would pin pid {pid} to CPU {cpu}",
        )

    tids = _task_ids(pid)
    saved_masks: dict[str, list[int]] = {}
    for tid in tids:
        try:
            saved_masks[str(tid)] = sorted(os.sched_getaffinity(tid))
        except ProcessLookupError:
            continue
    if not saved_masks:
        raise ProcessLookupError(f"pid {pid} exited before affinity could be read")

    applied_tids: list[int] = []
    try:
        for tid_str in saved_masks:
            tid = int(tid_str)
            os.sched_setaffinity(tid, {cpu})
            applied_tids.append(tid)
    except OSError:
        for tid in applied_tids:
            try:
                os.sched_setaffinity(tid, saved_masks[str(tid)])
            except OSError:
                pass
        raise

    main_mask = saved_masks.get(str(pid)) or next(iter(saved_masks.values()))
    token = _unique_token(f"pin_cpu:{pid}:{_format_cpu_mask(main_mask)}", entries)
    _append_journal(
        journal_path,
        {
            "event": "apply",
            "ts": time.time(),
            "finding_id": action.finding_id,
            "action": "pin_cpu",
            "target_pid": pid,
            "undo_token": token,
            "state": {"pid": pid, "masks": saved_masks, "cpu": cpu},
        },
    )
    return ActionResult(
        finding_id=action.finding_id,
        action="pin_cpu",
        status="applied",
        undo_token=token,
        dry_run=False,
        detail=f"pid {pid} -> CPU {cpu} ({len(applied_tids)} threads)",
    )


def _apply_renice(
    action: Action, *, dry_run: bool, journal_path: Path, entries: list[dict[str, Any]]
) -> ActionResult:
    pid = action.target_pid
    raw_nice = action.params.get("nice", DEFAULT_RENICE)
    if isinstance(raw_nice, bool) or not isinstance(raw_nice, int) or not (-20 <= raw_nice <= 19):
        return _failed(action, f"invalid nice value: {raw_nice!r}", dry_run=dry_run)

    old_nice = os.getpriority(os.PRIO_PROCESS, pid)
    if dry_run:
        return ActionResult(
            finding_id=action.finding_id,
            action="renice",
            status="planned",
            dry_run=True,
            detail=f"would renice pid {pid} from {old_nice} to {raw_nice}",
        )

    tids = _task_ids(pid)
    saved_nices: dict[str, int] = {}
    for tid in tids:
        try:
            saved_nices[str(tid)] = os.getpriority(os.PRIO_PROCESS, tid)
        except ProcessLookupError:
            continue
    if not saved_nices:
        raise ProcessLookupError(f"pid {pid} exited before priority could be read")

    for tid_str in saved_nices:
        os.setpriority(os.PRIO_PROCESS, int(tid_str), raw_nice)

    token = _unique_token(f"renice:{pid}:{old_nice}", entries)
    _append_journal(
        journal_path,
        {
            "event": "apply",
            "ts": time.time(),
            "finding_id": action.finding_id,
            "action": "renice",
            "target_pid": pid,
            "undo_token": token,
            "state": {"pid": pid, "nices": saved_nices, "old_nice": old_nice, "new_nice": raw_nice},
        },
    )
    return ActionResult(
        finding_id=action.finding_id,
        action="renice",
        status="applied",
        undo_token=token,
        dry_run=False,
        detail=f"pid {pid} nice {old_nice} -> {raw_nice}",
    )


def _apply_cap_cpu(
    action: Action,
    *,
    dry_run: bool,
    journal_path: Path,
    entries: list[dict[str, Any]],
    cgroup_root: Path,
) -> ActionResult:
    pid = action.target_pid
    cpu_max = str(action.params.get("cpu_max", DEFAULT_CAP_CPU_MAX))
    orig_cg = _read_cgroup_v2_path(pid)
    cg_dir = cgroup_root / f"pitwall-{pid}"
    if dry_run:
        return ActionResult(
            finding_id=action.finding_id,
            action="cap_cpu",
            status="planned",
            dry_run=True,
            detail=f"would cap pid {pid} via {cg_dir} ({cpu_max})",
        )

    created = False
    try:
        if not cg_dir.exists():
            cg_dir.mkdir(parents=False, exist_ok=False)
            created = True
        (cg_dir / "cpu.max").write_text(f"{cpu_max}\n", encoding="utf-8")
        (cg_dir / "cgroup.procs").write_text(f"{pid}\n", encoding="utf-8")
    except PermissionError:
        if created:
            try:
                cg_dir.rmdir()
            except OSError:
                pass
        raise

    token = _unique_token(f"cap_cpu:{pid}:{cg_dir.name}", entries)
    _append_journal(
        journal_path,
        {
            "event": "apply",
            "ts": time.time(),
            "finding_id": action.finding_id,
            "action": "cap_cpu",
            "target_pid": pid,
            "undo_token": token,
            "state": {"pid": pid, "orig_cgroup": orig_cg, "cg_dir": str(cg_dir), "cpu_max": cpu_max},
        },
    )
    return ActionResult(
        finding_id=action.finding_id,
        action="cap_cpu",
        status="applied",
        undo_token=token,
        dry_run=False,
        detail=f"pid {pid} capped in {cg_dir} ({cpu_max})",
    )


def apply(
    action: Action,
    *,
    dry_run: bool = False,
    journal_path: Path = DEFAULT_JOURNAL_PATH,
    protected_pids: set[int] | None = None,
    cgroup_root: Path = CGROUP_ROOT,
) -> ActionResult:
    """Validate guardrails and apply (or dry-run) a planned Action."""
    entries = _load_journal(journal_path)
    refusal = _check_guardrails(action, entries=entries, protected_pids=protected_pids)
    if refusal is not None:
        return _refused(action, refusal, dry_run=dry_run)

    try:
        if action.action == "pin_cpu":
            return _apply_pin_cpu(action, dry_run=dry_run, journal_path=journal_path, entries=entries)
        if action.action == "renice":
            return _apply_renice(action, dry_run=dry_run, journal_path=journal_path, entries=entries)
        if action.action == "cap_cpu":
            return _apply_cap_cpu(
                action,
                dry_run=dry_run,
                journal_path=journal_path,
                entries=entries,
                cgroup_root=cgroup_root,
            )
    except PermissionError as exc:
        return _failed(action, f"{SUDO_HINT}: {exc}", dry_run=dry_run)
    except (ProcessLookupError, FileNotFoundError) as exc:
        return _failed(action, f"target pid {action.target_pid} not found: {exc}", dry_run=dry_run)
    except (OSError, ValueError) as exc:
        return _failed(action, str(exc), dry_run=dry_run)

    return _refused(action, f"unsupported action: {action.action}", dry_run=dry_run)


def undo(
    token: str,
    *,
    journal_path: Path = DEFAULT_JOURNAL_PATH,
    cgroup_root: Path = CGROUP_ROOT,
) -> ActionResult:
    """Reverse a previously applied action identified by its undo_token."""
    entries = _load_journal(journal_path)
    apply_entry: dict[str, Any] | None = None
    for entry in entries:
        if entry.get("event") == "apply" and entry.get("undo_token") == token:
            apply_entry = entry

    if apply_entry is None:
        return ActionResult(
            finding_id="unknown",
            action="advice_only",
            status="failed",
            undo_token=token,
            detail=f"unknown undo token: {token}",
        )

    finding_id = str(apply_entry.get("finding_id", "unknown"))
    action_name = str(apply_entry.get("action", "advice_only"))
    already_undone = any(
        e.get("event") == "undo" and e.get("undo_token") == token for e in entries
    )
    if already_undone:
        return ActionResult(
            finding_id=finding_id,
            action=action_name,
            status="refused",
            undo_token=token,
            detail=f"token already undone: {token}",
        )

    state = apply_entry.get("state") or {}
    pid = int(state.get("pid", apply_entry.get("target_pid", 0)))

    try:
        if action_name == "pin_cpu":
            masks: dict[str, list[int]] = state.get("masks") or {}
            fallback = masks.get(str(pid)) or next(iter(masks.values()), [])
            seen_tids: set[int] = set()
            for tid_str, mask in masks.items():
                tid = int(tid_str)
                seen_tids.add(tid)
                try:
                    os.sched_setaffinity(tid, set(mask))
                except ProcessLookupError:
                    pass
            if fallback and Path(f"/proc/{pid}/task").exists():
                for tid in _task_ids(pid):
                    if tid not in seen_tids:
                        try:
                            os.sched_setaffinity(tid, set(fallback))
                        except ProcessLookupError:
                            pass
            detail = f"restored CPU affinity for pid {pid}"

        elif action_name == "renice":
            nices: dict[str, int] = state.get("nices") or {str(pid): int(state.get("old_nice", 0))}
            for tid_str, old_val in nices.items():
                try:
                    os.setpriority(os.PRIO_PROCESS, int(tid_str), int(old_val))
                except ProcessLookupError:
                    pass
            detail = f"restored priority for pid {pid} to {state.get('old_nice', 0)}"

        elif action_name == "cap_cpu":
            orig_cg = str(state.get("orig_cgroup", "/")).lstrip("/")
            cg_dir = Path(str(state.get("cg_dir", cgroup_root / f"pitwall-{pid}")))
            target_procs = (cgroup_root / orig_cg / "cgroup.procs") if orig_cg else (cgroup_root / "cgroup.procs")
            if Path(f"/proc/{pid}").exists():
                target_procs.write_text(f"{pid}\n", encoding="utf-8")
            if cg_dir.exists():
                cg_dir.rmdir()
            detail = f"restored cgroup for pid {pid}"
        else:
            return ActionResult(
                finding_id=finding_id,
                action=action_name,
                status="failed",
                undo_token=token,
                detail=f"unsupported undo action: {action_name}",
            )
    except PermissionError as exc:
        return ActionResult(
            finding_id=finding_id,
            action=action_name,
            status="failed",
            undo_token=token,
            detail=f"{SUDO_HINT}: {exc}",
        )
    except (OSError, ValueError) as exc:
        return ActionResult(
            finding_id=finding_id,
            action=action_name,
            status="failed",
            undo_token=token,
            detail=str(exc),
        )

    _append_journal(
        journal_path,
        {
            "event": "undo",
            "ts": time.time(),
            "finding_id": finding_id,
            "action": action_name,
            "target_pid": pid,
            "undo_token": token,
        },
    )
    return ActionResult(
        finding_id=finding_id,
        action=action_name,
        status="undone",
        undo_token=token,
        detail=detail,
    )


def undo_all(
    *,
    journal_path: Path = DEFAULT_JOURNAL_PATH,
    cgroup_root: Path = CGROUP_ROOT,
) -> list[ActionResult]:
    """Undo every active action in reverse chronological order."""
    active = _active_entries(_load_journal(journal_path))
    results: list[ActionResult] = []
    for entry in reversed(active):
        token = str(entry["undo_token"])
        results.append(undo(token, journal_path=journal_path, cgroup_root=cgroup_root))
    return results
