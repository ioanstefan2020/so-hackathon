"""Plain-language C3 message templates for findings (C2), actions (C4), and Why? (task I4.1)."""

from __future__ import annotations

import re
from typing import Any

from pitwall.impact import fmt_money, fmt_ms
from pitwall.model import Finding

MAX_TITLE_LEN = 60
MAX_BODY_LEN = 240

# Plain-word descriptions per finding kind; trader/ops avoid kernel jargon.
_TRADER_TITLES: dict[str, str] = {
    "cpu_contention": "Your price feed is {delay} behind",
    "syscall_storm": "Your price feed is slowed by tiny writes",
    "fsync_per_message": "Your price feed is waiting on disk flushes",
    "page_fault_storm": "Your price feed is paused by memory pressure",
    "migration_jitter": "Your price feed is bouncing across cores",
    "lock_contention": "Your price feed is waiting on internal locks",
    "blocked_io": "Your price feed is waiting on disk I/O",
    "latency_regression": "Your price feed is {delay} slower than normal",
}

_TRADER_CAUSES: dict[str, str] = {
    "cpu_contention": "{culprit} is sharing its CPU",
    "syscall_storm": "{comm} is sending many tiny updates instead of batching",
    "fsync_per_message": "{comm} is flushing to disk on nearly every update",
    "page_fault_storm": "{comm} is allocating memory during live traffic",
    "migration_jitter": "{comm} is moving between CPU cores too often",
    "lock_contention": "{comm} threads are waiting on shared locks",
    "blocked_io": "{comm} is stalled waiting for disk reads or writes",
    "latency_regression": "{comm} latency climbed above its normal baseline",
}

_OPS_TITLES: dict[str, str] = {
    "cpu_contention": "{comm} waiting for CPU ({delay})",
    "syscall_storm": "{comm} flooding small I/O calls",
    "fsync_per_message": "{comm} flushing disk per message",
    "page_fault_storm": "{comm} slowed by memory allocation",
    "migration_jitter": "{comm} moving across CPUs ({delay})",
    "lock_contention": "{comm} waiting on internal locks",
    "blocked_io": "{comm} stalled on disk I/O ({delay})",
    "latency_regression": "{comm} latency elevated ({delay})",
}

_OPS_CAUSES: dict[str, str] = {
    "cpu_contention": "{comm} waits {delay}/s because {culprit} shares its CPU.",
    "syscall_storm": "{comm} makes excessive small I/O calls instead of batching.",
    "fsync_per_message": "{comm} flushes to disk too often, adding {delay}/s delay.",
    "page_fault_storm": "{comm} keeps hitting new memory pages, adding {delay}/s.",
    "migration_jitter": "{comm} moves between cores repeatedly, adding {delay}/s.",
    "lock_contention": "{comm} spends {delay}/s waiting on internal locks.",
    "blocked_io": "{comm} waits {delay}/s on disk storage.",
    "latency_regression": "{comm} is {delay}/s slower than normal.",
}

_PLAIN_METRIC_LABELS: dict[str, str] = {
    "runnable_delay_ms": "CPU wait",
    "off_cpu_runnable_ms": "CPU wait",
    "msg.p99_us": "tail message latency",
    "msg.p50_us": "median message latency",
    "syscalls_per_s": "kernel call rate",
    "syscall_count": "kernel call rate",
    "fsync_per_s": "disk flush rate",
    "futex_per_s": "lock waits",
    "cpu_migrations": "CPU core moves",
    "cpu_migrations_per_s": "CPU core moves",
    "minor_page_faults": "memory page allocations",
    "minor_page_faults_per_s": "memory page allocations",
    "major_page_faults": "disk-backed memory loads",
    "major_page_faults_per_s": "disk-backed memory loads",
    "voluntary_switches_per_s": "wait switches",
    "involuntary_switches_per_s": "CPU preemptions",
    "off_cpu_blocked_ms": "I/O wait time",
}

_JARGON_SUBS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bsyscall(?:s|_per_s|_count)?\b", re.IGNORECASE), "kernel call"),
    (re.compile(r"\bfutex(?:_per_s)?\b", re.IGNORECASE), "lock wait"),
    (re.compile(r"\brunnable\b", re.IGNORECASE), "waiting for CPU"),
    (re.compile(r"\bpage fault(?:s)?\b", re.IGNORECASE), "memory load"),
    (re.compile(r"\btgid\b", re.IGNORECASE), "process"),
    (re.compile(r"\bebpf\b", re.IGNORECASE), "kernel probe"),
    (re.compile(r"\bhistogram\b", re.IGNORECASE), "distribution"),
    (re.compile(r"\bsched\b", re.IGNORECASE), "scheduler"),
)


def _sanitize_detail(detail: str, audience: str) -> str:
    if not detail or audience == "dev":
        return detail
    out = detail
    for raw_key, plain in _PLAIN_METRIC_LABELS.items():
        out = out.replace(raw_key, plain)
    for pat, repl in _JARGON_SUBS:
        out = pat.sub(repl, out)
    return " ".join(out.split())


def _truncate(text: str, limit: int) -> str:
    clean = " ".join(text.replace("!", ".").split())
    if len(clean) <= limit:
        return clean
    cut = clean[: limit - 1].rsplit(" ", 1)[0]
    if not cut:
        cut = clean[: limit - 1]
    return cut.rstrip(" ,;:") + "…"


def _as_dict(finding: Finding | dict[str, Any]) -> dict[str, Any]:
    if isinstance(finding, Finding):
        return finding.to_dict()
    return dict(finding)


def _impact_parts(d: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
    imp = d.get("impact")
    if not isinstance(imp, dict):
        return (None, None, None)
    delay_raw = imp.get("delay_ms_per_s")
    delay_str = fmt_ms(float(delay_raw)) if isinstance(delay_raw, (int, float)) and delay_raw > 0 else None
    stale_raw = imp.get("stale_ratio")
    stale_str = f"{float(stale_raw) * 100:.0f}%" if isinstance(stale_raw, (int, float)) and stale_raw > 0 else None
    cost_raw = imp.get("est_cost_per_hour")
    currency = str(imp.get("currency") or "USD")
    cost_str = (
        fmt_money(float(cost_raw), currency)
        if isinstance(cost_raw, (int, float)) and cost_raw > 0
        else None
    )
    return (delay_str, stale_str, cost_str)


def _format_num_unit(val: float, unit: str) -> str:
    if unit in ("us", "µs"):
        return fmt_ms(val / 1000.0)
    if unit in ("ms", "ms/s"):
        return fmt_ms(val)
    if unit == "ratio":
        return f"{val * 100:.0f}%"
    if abs(val - round(val)) < 1e-6:
        return f"{int(round(val)):,} {unit}".strip()
    return f"{val:.2f} {unit}".strip()


def _fix_phrase(fix: dict[str, Any], audience: str) -> str:
    action = str(fix.get("action") or "advice_only")
    params = fix.get("params") if isinstance(fix.get("params"), dict) else {}
    desc = str(fix.get("description") or "").strip()
    rev = " (reversible)" if fix.get("reversible") and action != "advice_only" else ""
    if audience == "dev":
        if action == "pin_cpu" and "cpu" in params:
            cpu_val = str(params["cpu"])
            if cpu_val == "current":
                return "Fix: pin_cpu -> current CPU"
            return f"Fix: pin_cpu -> CPU {cpu_val}"
        return f"Fix: {action} ({desc})" if desc else f"Fix: {action}"
    if action == "pin_cpu" and "cpu" in params:
        cpu_val = str(params["cpu"])
        if cpu_val == "current":
            return f"Fix: keep pinned to current CPU{rev}"
        return f"Fix: move to idle CPU {cpu_val}{rev}"
    if action == "advice_only" and desc:
        return f"Advice: {desc}"
    return f"Fix: {desc}{rev}" if desc else "Inspect process."


def _actions_for(fix: dict[str, Any], confidence: float) -> list[dict[str, str]]:
    action = str(fix.get("action") or "advice_only")
    out: list[dict[str, str]] = []
    if confidence >= 0.7 and action != "advice_only":
        out.append({"label": "Fix it", "action": "apply"})
    out.append({"label": "Why?", "action": "why"})
    out.append({"label": "Snooze 1h", "action": "snooze"})
    return out


def narrate_finding(finding: Finding | dict[str, Any], audience: str = "trader") -> dict[str, Any]:
    """Render a C2 finding into a calm, audience-specific C3 message."""
    if audience not in ("trader", "ops", "dev"):
        raise ValueError(f"unknown audience: {audience!r}")

    d = _as_dict(finding)
    kind = str(d.get("kind") or "latency_regression")
    comm = str(d.get("comm") or f"pid-{d.get('pid', 0)}")
    severity = str(d.get("severity") or "warn")
    confidence = float(d.get("confidence") if d.get("confidence") is not None else 1.0)
    culprit_obj = d.get("culprit")
    culprit_name = (
        str(culprit_obj.get("comm"))
        if isinstance(culprit_obj, dict) and culprit_obj.get("comm")
        else None
    )
    culprit_pid = (
        culprit_obj.get("pid")
        if isinstance(culprit_obj, dict) and culprit_obj.get("pid")
        else None
    )
    culprit_md = f"`{culprit_name}`" if culprit_name else "another job"
    delay_str, stale_str, cost_str = _impact_parts(d)
    delay_title = delay_str or "noticeably"
    delay_ops = delay_str or "extra time"
    fix = d.get("fix") if isinstance(d.get("fix"), dict) else {}
    fix_params = fix.get("params") if isinstance(fix.get("params"), dict) else {}
    is_self_contention = (
        kind == "cpu_contention"
        and culprit_name is None
        and fix_params.get("reason") == "self_contention"
    )
    prefix = "This is probably happening because " if confidence < 0.7 else ""

    if audience == "trader":
        title_tmpl = _TRADER_TITLES.get(kind, "Your price feed is slowed down")
        title = title_tmpl.format(delay=delay_title, comm=comm)
        if is_self_contention:
            cause = f"`{comm}` threads are competing with each other for CPU"
        else:
            cause_tmpl = _TRADER_CAUSES.get(kind, "{comm} is experiencing contention")
            cause = cause_tmpl.format(comm=f"`{comm}`", culprit=culprit_md, delay=delay_title)
        if prefix:
            cause = (prefix + cause).rstrip(".") + "."
        else:
            cause = cause.rstrip(".") + "."
        if stale_str and cost_str:
            cost_part = f" Traders saw stale prices {stale_str} of the time (about {cost_str}/hour)."
        elif stale_str:
            cost_part = f" Traders saw stale prices {stale_str} of the time."
        elif delay_str:
            cost_part = f" Added delay is {delay_str} per second."
        else:
            cost_part = ""
        body = f"{cause}{cost_part}"

    elif audience == "ops":
        title_tmpl = _OPS_TITLES.get(kind, "{comm} slowed down")
        if delay_str is None:
            title_tmpl = title_tmpl.replace(" ({delay})", "")
        title = title_tmpl.format(comm=comm, delay=delay_title)
        if is_self_contention:
            if delay_str:
                cause = f"`{comm}` threads wait {delay_str}/s competing with each other for CPU."
            else:
                cause = f"`{comm}` threads are competing with each other for CPU."
        else:
            cause_tmpl = _OPS_CAUSES.get(kind, "{comm} is slowed by {delay}/s.")
            if delay_str is None:
                cause_tmpl = cause_tmpl.replace("{delay}/s", "noticeable delay")
            cause = cause_tmpl.format(comm=f"`{comm}`", culprit=culprit_md, delay=delay_ops)
        if prefix:
            cause = prefix + cause[0].lower() + cause[1:] if cause else prefix
        body = f"{cause} {_fix_phrase(fix, 'ops')}."

    else:  # dev
        ev_list = d.get("evidence") if isinstance(d.get("evidence"), list) else []
        ev_bits = []
        for item in ev_list[:2]:
            if isinstance(item, dict):
                m = item.get("metric", "metric")
                val = item.get("value")
                base = item.get("baseline")
                unit = str(item.get("unit") or "")
                if isinstance(val, (int, float)) and isinstance(base, (int, float)):
                    ev_bits.append(f"{m} {_format_num_unit(float(val), unit)} vs {_format_num_unit(float(base), unit)}")
        culprit_dev = f" culprit {culprit_name} (pid {culprit_pid})" if culprit_name and culprit_pid else ""
        title = f"{kind} on {comm} (pid {d.get('pid', 0)})"
        ev_text = "; ".join(ev_bits) if ev_bits else str(d.get("summary") or kind)
        conf_note = "probably: " if confidence < 0.7 else ""
        body = f"{conf_note}{ev_text}{culprit_dev}. {_fix_phrase(fix, 'dev')}."

    return {
        "v": 1,
        "finding_id": str(d.get("id") or f"{kind}:{d.get('pid', 0)}:{d.get('ts_ms', 0)}"),
        "audience": audience,
        "title": _truncate(title, MAX_TITLE_LEN),
        "body": _truncate(body, MAX_BODY_LEN),
        "actions": _actions_for(fix, confidence),
        "severity": severity if severity in ("info", "warn", "critical") else "warn",
    }


def explain_why(finding: Finding | dict[str, Any]) -> str:
    """Return a plain-language evidence breakdown answering 'Why?'."""
    d = _as_dict(finding)
    comm = str(d.get("comm") or f"pid-{d.get('pid', 0)}")
    kind = str(d.get("kind") or "issue")
    parts: list[str] = [f"Why {comm} flagged {kind}:"]

    culprit = d.get("culprit")
    if isinstance(culprit, dict) and culprit.get("comm"):
        parts.append(f"culprit `{culprit['comm']}` (pid {culprit.get('pid', '?')}).")

    ev_list = d.get("evidence") if isinstance(d.get("evidence"), list) else []
    for item in ev_list:
        if not isinstance(item, dict):
            continue
        metric = str(item.get("metric") or "metric")
        val = item.get("value")
        base = item.get("baseline")
        unit = str(item.get("unit") or "")
        if isinstance(val, (int, float)) and isinstance(base, (int, float)):
            parts.append(
                f"{metric}: {_format_num_unit(float(val), unit)} vs normal {_format_num_unit(float(base), unit)}."
            )

    imp = d.get("impact")
    if isinstance(imp, dict) and imp.get("assumption"):
        parts.append(str(imp["assumption"]))

    fix = d.get("fix")
    if isinstance(fix, dict) and fix.get("description"):
        parts.append(f"Suggested action: {fix['description']}.")

    return " ".join(parts)


def _metric_pair_text(before: Any, after: Any, audience: str) -> str:
    if not isinstance(before, dict) or not isinstance(after, dict):
        return ""
    for key, bval in before.items():
        if key not in after:
            continue
        aval = after[key]
        if not isinstance(bval, (int, float)) or not isinstance(aval, (int, float)):
            continue
        unit = "us" if key.endswith("_us") else ("ms" if key.endswith("_ms") else "")
        b_str = _format_num_unit(float(bval), unit)
        a_str = _format_num_unit(float(aval), unit)
        label = key if audience == "dev" else _PLAIN_METRIC_LABELS.get(key, "latency")
        speedup = ""
        if aval > 0 and bval > aval * 1.5:
            speedup = f" ({bval / aval:.0f}x faster)"
        return f"{label} {b_str} -> {a_str}{speedup}."
    return ""


def narrate_action(action: dict[str, Any], audience: str = "trader") -> dict[str, Any]:
    """Render a C4 action/verification result into a calm C3 message."""
    if audience not in ("trader", "ops", "dev"):
        raise ValueError(f"unknown audience: {audience!r}")

    finding_id = str(action.get("finding_id") or "unknown")
    status = str(action.get("status") or "applied")
    verdict = str(action.get("verdict") or "")
    raw_detail = str(action.get("detail") or "").strip()
    safe_detail = _sanitize_detail(raw_detail, audience)
    undo_token = str(action.get("undo_token") or "").strip()
    before = action.get("before")
    after = action.get("after")
    delta_text = _metric_pair_text(before, after, audience)

    if status == "refused":
        severity = "warn"
        title = "Fix refused by safety guardrail"
        body = f"Refused: {safe_detail or 'target is protected'}. No changes were made."
        actions = [{"label": "Why?", "action": "why"}]
    elif status == "failed":
        severity = "warn"
        title = "Couldn't apply fix"
        body = f"Pitwall couldn't apply the fix: {safe_detail or 'insufficient permissions (try sudo)'}."
        actions = [{"label": "Why?", "action": "why"}]
    elif status == "undone" and verdict == "worse":
        severity = "warn"
        title = "Undone because latency got worse"
        body = f"Undone because it got worse. {delta_text or safe_detail}".strip()
        actions = [{"label": "Why?", "action": "why"}]
    elif status == "undone":
        severity = "info"
        title = "Change undone"
        body = f"Undone. {safe_detail or 'Previous state restored.'}"
        actions = [{"label": "Why?", "action": "why"}]
    elif verdict == "worse":
        severity = "warn"
        title = "Latency got worse; rollback failed"
        body = f"Latency got worse and automatic rollback failed. {delta_text} {safe_detail}".strip()
        actions = [{"label": "Why?", "action": "why"}]
    elif status == "planned":
        severity = "info"
        title = "Dry run: fix planned"
        body = f"Planned only (dry run): {safe_detail or action.get('action', 'fix')}."
        actions = [{"label": "Why?", "action": "why"}]
    elif verdict == "no_change":
        severity = "info"
        title = "Fix applied, no change measured"
        undo_note = f" Undo token: {undo_token}." if audience == "dev" and undo_token else " Undo anytime."
        body = f"Applied fix with no measurable change yet. {delta_text or safe_detail}{undo_note}".strip()
        actions = [{"label": "Undo", "action": "undo"}, {"label": "Why?", "action": "why"}]
    elif status == "applied" and not verdict:
        severity = "info"
        title = "Fix applied; checking latency"
        body = f"Applied {safe_detail or 'fix'}. Checking whether latency improves. Undo anytime."
        actions = [{"label": "Undo", "action": "undo"}]
    else:
        severity = "info"
        title = "Fixed. Latency is back to normal"
        body = f"Fixed. {delta_text or safe_detail} Undo anytime.".strip()
        actions = [{"label": "Undo", "action": "undo"}]

    return {
        "v": 1,
        "finding_id": finding_id,
        "audience": audience,
        "title": _truncate(title, MAX_TITLE_LEN),
        "body": _truncate(body, MAX_BODY_LEN),
        "actions": actions,
        "severity": severity,
    }
