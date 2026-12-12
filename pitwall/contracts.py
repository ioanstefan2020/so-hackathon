"""Contract validators for Pitwall JSON boundaries C1-C4 (docs/CONTRACTS.md)."""

from __future__ import annotations

import math
from typing import Any

VALID_EVENTS = frozenset(
    {
        "sample",
        "thread_start",
        "thread_exit",
        "slow_wait",
        "target_exit",
        "observer_start",
    }
)

VALID_FINDING_KINDS = frozenset(
    {
        "cpu_contention",
        "syscall_storm",
        "fsync_per_message",
        "page_fault_storm",
        "migration_jitter",
        "lock_contention",
        "blocked_io",
        "latency_regression",
    }
)

VALID_SEVERITIES = frozenset({"info", "warn", "critical"})
VALID_FIX_ACTIONS = frozenset({"pin_cpu", "renice", "cap_cpu", "advice_only"})
VALID_AUDIENCES = frozenset({"trader", "ops", "dev"})
VALID_ACTION_STATUSES = frozenset({"planned", "applied", "failed", "undone", "refused"})
VALID_VERDICTS = frozenset({"", "improved", "no_change", "worse"})


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _check_int(
    d: dict[str, Any], key: str, errs: list[str], *, min_val: int = 0, required: bool = True
) -> None:
    if key not in d:
        if required:
            errs.append(f"missing required int '{key}'")
        return
    v = d[key]
    if not _is_int(v):
        errs.append(f"'{key}' must be int, got {type(v).__name__}")
        return
    if v < min_val:
        errs.append(f"'{key}' must be >= {min_val}, got {v}")


def _check_num(
    d: dict[str, Any],
    key: str,
    errs: list[str],
    *,
    min_val: float = 0.0,
    max_val: float | None = None,
    required: bool = True,
) -> None:
    if key not in d:
        if required:
            errs.append(f"missing required number '{key}'")
        return
    v = d[key]
    if not _is_num(v):
        errs.append(f"'{key}' must be finite number, got {type(v).__name__}")
        return
    if v < min_val:
        errs.append(f"'{key}' must be >= {min_val}, got {v}")
    if max_val is not None and v > max_val:
        errs.append(f"'{key}' must be <= {max_val}, got {v}")


def _check_str(
    d: dict[str, Any],
    key: str,
    errs: list[str],
    *,
    non_empty: bool = False,
    max_len: int | None = None,
    allowed: frozenset[str] | None = None,
    required: bool = True,
) -> None:
    if key not in d:
        if required:
            errs.append(f"missing required string '{key}'")
        return
    v = d[key]
    if not isinstance(v, str):
        errs.append(f"'{key}' must be str, got {type(v).__name__}")
        return
    if non_empty and not v:
        errs.append(f"'{key}' must be non-empty")
    if max_len is not None and len(v) > max_len:
        errs.append(f"'{key}' length {len(v)} exceeds max {max_len}")
    if allowed is not None and v not in allowed:
        errs.append(f"'{key}' invalid value {v!r}")


def _check_hist5(d: dict[str, Any], key: str, errs: list[str], *, required: bool) -> None:
    if key not in d:
        if required:
            errs.append(f"missing required histogram '{key}'")
        return
    v = d[key]
    if not isinstance(v, list) or len(v) != 5:
        errs.append(f"'{key}' must be a list of 5 ints")
        return
    for i, b in enumerate(v):
        if not _is_int(b) or b < 0:
            errs.append(f"'{key}[{i}]' must be non-negative int")


def _validate_sample_fields(d: dict[str, Any], errs: list[str]) -> None:
    for req in ("interval_ms", "syscall_count", "syscall_errors", "unmatched_exits", "start_failures"):
        _check_int(d, req, errs, min_val=0, required=True)
    _check_hist5(d, "syscall_duration_histogram", errs, required=True)

    for opt_int in (
        "cpu_time_ms",
        "context_switches",
        "voluntary_switches",
        "involuntary_switches",
        "cpu_migrations",
        "page_faults",
        "minor_page_faults",
        "major_page_faults",
        "rss_bytes",
        "threads",
    ):
        _check_int(d, opt_int, errs, min_val=0, required=False)

    for opt_num in ("cpu_percent", "runnable_delay_ms", "off_cpu_blocked_ms", "off_cpu_runnable_ms"):
        _check_num(d, opt_num, errs, min_val=0.0, required=False)

    _check_hist5(d, "runnable_delay_histogram_us", errs, required=False)

    if "syscalls_top" in d:
        top = d["syscalls_top"]
        if not isinstance(top, list):
            errs.append("'syscalls_top' must be a list")
        else:
            for idx, item in enumerate(top):
                if not isinstance(item, dict):
                    errs.append(f"'syscalls_top[{idx}]' must be object")
                    continue
                _check_str(item, "name", errs, non_empty=True)
                _check_int(item, "nr", errs, min_val=0)
                _check_int(item, "count", errs, min_val=0)
                _check_int(item, "errors", errs, min_val=0)
                _check_num(item, "total_us", errs, min_val=0.0)
                _check_num(item, "max_us", errs, min_val=0.0)

    if "wait_culprits" in d:
        culprits = d["wait_culprits"]
        if not isinstance(culprits, list):
            errs.append("'wait_culprits' must be a list")
        else:
            for idx, item in enumerate(culprits):
                if not isinstance(item, dict):
                    errs.append(f"'wait_culprits[{idx}]' must be object")
                    continue
                _check_int(item, "pid", errs, min_val=1)
                _check_str(item, "comm", errs, non_empty=True)
                _check_int(item, "cpu", errs, min_val=0)
                _check_num(item, "wait_ms", errs, min_val=0.0)

    if "msg" in d:
        msg = d["msg"]
        if not isinstance(msg, dict):
            errs.append("'msg' must be object")
        else:
            _check_int(msg, "count", errs, min_val=0)
            _check_num(msg, "p50_us", errs, min_val=0.0)
            _check_num(msg, "p99_us", errs, min_val=0.0)
            _check_num(msg, "max_us", errs, min_val=0.0)
            _check_num(msg, "stale_ratio", errs, min_val=0.0, max_val=1.0)


def validate_observer_line(d: Any) -> list[str]:
    """Validate one parsed observer JSONL record against contract C1."""
    if not isinstance(d, dict):
        return [f"expected object, got {type(d).__name__}"]

    errs: list[str] = []
    _check_int(d, "v", errs, min_val=1)
    if _is_int(d.get("v")) and d["v"] != 1:
        errs.append(f"unsupported contract version v={d['v']}")
    _check_int(d, "timestamp", errs, min_val=0)
    _check_int(d, "ts_ms", errs, min_val=0)
    _check_str(d, "event", errs, allowed=VALID_EVENTS)

    event = d.get("event")
    if event == "observer_start":
        if "pid" in d:
            _check_int(d, "pid", errs, min_val=1)
        targets = d.get("targets")
        if not isinstance(targets, list) or not targets:
            errs.append("'targets' must be a non-empty list of pids")
        else:
            for idx, t in enumerate(targets):
                if not _is_int(t) or t < 1:
                    errs.append(f"'targets[{idx}]' must be int >= 1")
        _check_int(d, "interval_ms", errs, min_val=1)
        _check_str(d, "kernel", errs, non_empty=True)
    else:
        _check_int(d, "pid", errs, min_val=1)

    if event == "sample":
        _validate_sample_fields(d, errs)
    elif event in ("thread_start", "thread_exit"):
        _check_int(d, "tid", errs, min_val=1)
        _check_str(d, "comm", errs, non_empty=True)
    elif event == "slow_wait":
        _check_int(d, "tid", errs, min_val=1)
        _check_int(d, "cpu", errs, min_val=0)
        _check_num(d, "wait_us", errs, min_val=0.0)
        culprit = d.get("culprit")
        if not isinstance(culprit, dict):
            errs.append("'culprit' must be object")
        else:
            _check_int(culprit, "pid", errs, min_val=1)
            _check_str(culprit, "comm", errs, non_empty=True)
    elif event == "target_exit":
        if "exit_code" in d and not _is_int(d["exit_code"]):
            errs.append("'exit_code' must be int")

    return errs


def validate_finding(d: Any) -> list[str]:
    """Validate one Pitwall Finding object against contract C2."""
    if not isinstance(d, dict):
        return [f"expected object, got {type(d).__name__}"]

    errs: list[str] = []
    _check_int(d, "v", errs, min_val=1)
    if _is_int(d.get("v")) and d["v"] != 1:
        errs.append(f"unsupported contract version v={d['v']}")
    _check_str(d, "id", errs, non_empty=True)
    _check_str(d, "kind", errs, allowed=VALID_FINDING_KINDS)
    _check_str(d, "severity", errs, allowed=VALID_SEVERITIES)
    _check_int(d, "ts_ms", errs, min_val=0)
    _check_int(d, "pid", errs, min_val=1)
    _check_str(d, "comm", errs, non_empty=True)
    _check_str(d, "summary", errs, non_empty=True)
    _check_num(d, "confidence", errs, min_val=0.0, max_val=1.0)

    if "culprit" in d and d["culprit"] is not None:
        c = d["culprit"]
        if not isinstance(c, dict):
            errs.append("'culprit' must be object or null")
        else:
            _check_int(c, "pid", errs, min_val=1)
            _check_str(c, "comm", errs, non_empty=True)

    ev = d.get("evidence")
    if not isinstance(ev, list) or not ev:
        errs.append("'evidence' must be a non-empty list")
    else:
        for idx, item in enumerate(ev):
            if not isinstance(item, dict):
                errs.append(f"'evidence[{idx}]' must be object")
                continue
            _check_str(item, "metric", errs, non_empty=True)
            _check_num(item, "value", errs, min_val=-math.inf)
            _check_num(item, "baseline", errs, min_val=-math.inf)
            _check_str(item, "unit", errs)

    if "impact" in d and d["impact"] is not None:
        imp = d["impact"]
        if not isinstance(imp, dict):
            errs.append("'impact' must be object or null")
        else:
            _check_num(imp, "delay_ms_per_s", errs, min_val=0.0)
            # absent when there is no per-message data (D3.3)
            _check_num(imp, "stale_ratio", errs, min_val=0.0, max_val=1.0, required=False)
            _check_num(imp, "est_cost_per_hour", errs, min_val=0.0, required=False)
            _check_str(imp, "currency", errs, non_empty=True)
            _check_str(imp, "assumption", errs, non_empty=True)

    fix = d.get("fix")
    if not isinstance(fix, dict):
        errs.append("'fix' must be object")
    else:
        _check_str(fix, "action", errs, allowed=VALID_FIX_ACTIONS)
        _check_int(fix, "target_pid", errs, min_val=1)
        if not isinstance(fix.get("params"), dict):
            errs.append("'fix.params' must be object")
        if not isinstance(fix.get("reversible"), bool):
            errs.append("'fix.reversible' must be bool")
        _check_str(fix, "description", errs, non_empty=True)

    return errs


def validate_message(d: Any) -> list[str]:
    """Validate one Narrator Message object against contract C3."""
    if not isinstance(d, dict):
        return [f"expected object, got {type(d).__name__}"]

    errs: list[str] = []
    _check_int(d, "v", errs, min_val=1)
    if _is_int(d.get("v")) and d["v"] != 1:
        errs.append(f"unsupported contract version v={d['v']}")
    _check_str(d, "finding_id", errs, non_empty=True)
    _check_str(d, "audience", errs, allowed=VALID_AUDIENCES)
    _check_str(d, "title", errs, non_empty=True, max_len=60)
    _check_str(d, "body", errs, non_empty=True, max_len=240)
    _check_str(d, "severity", errs, allowed=VALID_SEVERITIES)

    actions = d.get("actions")
    if not isinstance(actions, list):
        errs.append("'actions' must be a list")
    else:
        for idx, item in enumerate(actions):
            if not isinstance(item, dict):
                errs.append(f"'actions[{idx}]' must be object")
                continue
            _check_str(item, "label", errs, non_empty=True)
            _check_str(item, "action", errs, non_empty=True)

    return errs


def validate_action(d: Any) -> list[str]:
    """Validate one Fixer/Verifier Action result against contract C4."""
    if not isinstance(d, dict):
        return [f"expected object, got {type(d).__name__}"]

    errs: list[str] = []
    _check_int(d, "v", errs, min_val=1)
    if _is_int(d.get("v")) and d["v"] != 1:
        errs.append(f"unsupported contract version v={d['v']}")
    _check_str(d, "finding_id", errs, non_empty=True)
    _check_str(d, "action", errs, allowed=VALID_FIX_ACTIONS)
    _check_str(d, "status", errs, allowed=VALID_ACTION_STATUSES)
    _check_str(d, "undo_token", errs)
    if not isinstance(d.get("dry_run"), bool):
        errs.append("'dry_run' must be bool")
    _check_str(d, "detail", errs)
    for k in ("before", "after"):
        if k in d and d[k] is not None and not isinstance(d[k], dict):
            errs.append(f"'{k}' must be object or null")
    _check_str(d, "verdict", errs, allowed=VALID_VERDICTS)

    return errs
