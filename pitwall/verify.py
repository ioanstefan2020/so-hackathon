"""Fix verification loop: compare before/after windows and auto-undo regressions (D4.2)."""

from __future__ import annotations

import math
import statistics
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from pitwall.baseline import metric_value
from pitwall.fixer import ActionResult
from pitwall.model import Finding, Sample, get
from pitwall.window import PidWindow

# Compare 10 s before apply against 10 s after apply; give up after 20 s if data stalls.
DEFAULT_BEFORE_S = 10.0
DEFAULT_AFTER_S = 10.0
DEFAULT_TIMEOUT_S = 20.0
DEFAULT_MIN_SAMPLES = 3
# >= 30% drop in the primary bottleneck metric confirms the fix worked.
IMPROVE_THRESHOLD = 0.30
# >= 10% worsening triggers automatic rollback via undo_fn.
WORSE_THRESHOLD = 0.10
# Small tolerance so exact IEEE-754 boundaries (e.g., 0.3 -> 0.33, 1.0 -> 0.7) classify reliably.
RATIO_EPS = 1e-9

UndoFn = Callable[[str], ActionResult]


def format_ratio(before: float, after: float) -> str:
    """Format a human-readable speedup/regression ratio between before and after medians."""
    if not (math.isfinite(before) and math.isfinite(after)):
        return "no change"
    if before == after:
        return "no change"
    if before <= 0.0:
        return "increased from 0" if after > 0.0 else "no change"

    if after < before:
        pct = (before - after) / before * 100.0
        if pct < 2.0:
            return "less than 2% improvement"
        if after <= 0.0:
            return "100% reduction"
        ratio = before / after
        if ratio >= 10.0:
            return f"{int(ratio + 0.5)}× faster"
        if ratio >= 1.25:
            return f"{ratio:.1f}× faster"
        return f"{pct:.0f}% faster"

    pct = (after - before) / before * 100.0
    if pct < 2.0:
        return "less than 2% worse"
    ratio = after / before
    if ratio >= 10.0:
        return f"{int(ratio + 0.5)}× slower"
    if ratio >= 1.25:
        return f"{ratio:.1f}× slower"
    return f"{pct:.0f}% slower"


def _read_metric(sample: Sample, metric: str) -> float | None:
    val = metric_value(sample, metric)
    if val is None:
        val = get(sample, metric)
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    return f if math.isfinite(f) else None


def _valid_values(samples: list[Sample], metric: str) -> list[float]:
    out: list[float] = []
    for s in samples:
        v = _read_metric(s, metric)
        if v is not None:
            out.append(v)
    return out


def _median_metrics(samples: list[Sample], metrics: list[str]) -> dict[str, float]:
    out: dict[str, float] = {}
    for metric in metrics:
        vals = _valid_values(samples, metric)
        if vals:
            out[metric] = round(float(statistics.median(vals)), 3)
    return out


def evaluate(
    finding: Finding,
    action_result: ActionResult,
    before_samples: list[Sample],
    after_samples: list[Sample],
    *,
    undo_fn: UndoFn | None = None,
    min_samples: int = DEFAULT_MIN_SAMPLES,
    improve_threshold: float = IMPROVE_THRESHOLD,
    worse_threshold: float = WORSE_THRESHOLD,
) -> ActionResult:
    """Compare before/after sample medians for finding's evidence metrics and return C4 verdict."""
    metrics = [e.metric for e in finding.evidence] if finding.evidence else ["msg.p99_us", "runnable_delay_ms"]
    before_map = _median_metrics(before_samples, metrics)
    after_map = _median_metrics(after_samples, metrics)

    main_metric: str | None = None
    for metric in metrics:
        if metric in before_map and metric in after_map and len(_valid_values(after_samples, metric)) >= min_samples:
            main_metric = metric
            break

    if len(after_samples) < min_samples or main_metric is None:
        return replace(
            action_result,
            before=before_map or None,
            after=after_map or None,
            verdict="no_change",
            detail="not enough data to verify",
        )

    b_val = before_map[main_metric]
    a_val = after_map[main_metric]
    if b_val > 0.0:
        rel_improve = (b_val - a_val) / b_val
        rel_worse = (a_val - b_val) / b_val
        if rel_improve >= improve_threshold - RATIO_EPS:
            verdict = "improved"
        elif rel_worse >= worse_threshold - RATIO_EPS:
            verdict = "worse"
        else:
            verdict = "no_change"
    else:
        verdict = "worse" if a_val > 0.0 else "no_change"

    ratio_str = format_ratio(b_val, a_val)
    if verdict == "worse":
        status = action_result.status
        undo_note = "auto-undo requested"
        if undo_fn is not None and action_result.undo_token:
            undo_res = undo_fn(action_result.undo_token)
            if undo_res.status == "undone":
                status = "undone"
                undo_note = "auto-undone"
            else:
                undo_note = f"auto-undo failed ({undo_res.detail})"
        return replace(
            action_result,
            status=status,
            before=before_map,
            after=after_map,
            verdict="worse",
            detail=f"{undo_note}: {main_metric} {b_val:g} -> {a_val:g} ({ratio_str})",
        )

    return replace(
        action_result,
        before=before_map,
        after=after_map,
        verdict=verdict,
        detail=f"{main_metric} {b_val:g} -> {a_val:g} ({ratio_str})",
    )


@dataclass
class _PendingVerification:
    finding: Finding
    action_result: ActionResult
    before_samples: list[Sample]
    applied_wall: float
    applied_ts_ms: int
    after_samples: list[Sample] = field(default_factory=list)


class Verifier:
    """Tracks applied fixes across streaming samples and emits C4 verification verdicts."""

    def __init__(
        self,
        *,
        before_s: float = DEFAULT_BEFORE_S,
        after_s: float = DEFAULT_AFTER_S,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        min_samples: int = DEFAULT_MIN_SAMPLES,
        undo_fn: UndoFn | None = None,
        now: Callable[[], float] | None = None,
    ) -> None:
        self.before_s = float(before_s)
        self.after_s = float(after_s)
        self.timeout_s = float(timeout_s)
        self.min_samples = max(1, int(min_samples))
        self.undo_fn = undo_fn
        self._now = now if now is not None else time.monotonic
        self._pending: list[_PendingVerification] = []

    @property
    def pending_count(self) -> int:
        """Number of applied fixes awaiting verification."""
        return len(self._pending)

    def start(
        self,
        finding: Finding,
        action_result: ActionResult,
        window: PidWindow | None,
        *,
        now: float | None = None,
    ) -> bool:
        """Begin tracking an applied (non-dry-run) ActionResult; return True if scheduled."""
        if action_result.dry_run or action_result.status != "applied":
            return False

        samples = window.samples if window is not None else []
        if samples:
            applied_ts_ms = samples[-1].ts_ms
            cutoff_ms = applied_ts_ms - int(self.before_s * 1000.0)
            before_samples = [s for s in samples if s.ts_ms >= cutoff_ms]
            # "Before" is the problem, not the calm before it: when the fix
            # comes seconds after detection, most of the last before_s seconds
            # are calm and their median would hide the slowdown. Detectors fire
            # on 3 consecutive samples, so the problem began 2 intervals before
            # the finding: use every sample from there to the fix (if any).
            interval_ms = samples[-1].interval_ms or 1000
            onset_ms = finding.ts_ms - 2 * interval_ms
            problem = [s for s in samples if s.ts_ms >= onset_ms]
            if finding.ts_ms and problem:
                before_samples = problem
        else:
            applied_ts_ms = finding.ts_ms
            before_samples = []

        applied_wall = self._now() if now is None else float(now)
        self._pending.append(
            _PendingVerification(
                finding=finding,
                action_result=action_result,
                before_samples=before_samples,
                applied_wall=applied_wall,
                applied_ts_ms=applied_ts_ms,
            )
        )
        return True

    def on_sample(self, sample: Sample, *, now: float | None = None) -> list[ActionResult]:
        """Feed one new sample into active verifications and evaluate any that are ready."""
        for entry in self._pending:
            if entry.finding.pid == sample.pid and sample.ts_ms > entry.applied_ts_ms:
                entry.after_samples.append(sample)
        return self._flush(now=now)

    def tick(self, *, now: float | None = None) -> list[ActionResult]:
        """Resolve any pending verifications whose timeout has elapsed."""
        return self._flush(now=now)

    def _flush(self, *, now: float | None = None) -> list[ActionResult]:
        cur_now = self._now() if now is None else float(now)
        after_ms = int(self.after_s * 1000.0)
        still_pending: list[_PendingVerification] = []
        completed: list[ActionResult] = []

        for entry in self._pending:
            have_window = (
                len(entry.after_samples) >= self.min_samples
                and (entry.after_samples[-1].ts_ms - entry.applied_ts_ms) >= after_ms
            )
            timed_out = (cur_now - entry.applied_wall) >= self.timeout_s
            if have_window or timed_out:
                completed.append(
                    evaluate(
                        entry.finding,
                        entry.action_result,
                        entry.before_samples,
                        entry.after_samples,
                        undo_fn=self.undo_fn,
                        min_samples=self.min_samples,
                    )
                )
            else:
                still_pending.append(entry)

        self._pending = still_pending
        return completed
