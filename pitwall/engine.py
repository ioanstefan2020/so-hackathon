"""Pitwall analysis engine: window -> baseline -> detectors -> cooldown -> impact."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from pitwall.baseline import Baseline, NullBaseline
from pitwall.detectors import DetectorFn, discover, get_detectors
from pitwall.model import Event, Finding, Sample
from pitwall.reader import ReaderStats, read_file
from pitwall.window import PidWindow, WindowStore

SEVERITY_RANK = {"info": 0, "warn": 1, "critical": 2}

ImpactFn = Callable[[Finding, PidWindow, Baseline], Finding]


def identity_impact(finding: Finding, window: PidWindow, baseline: Baseline) -> Finding:
    """Default no-op impact hook until D3.3 plugs in."""
    return finding


@dataclass
class EngineContext:
    """Configuration and injected clock passed to detectors and the engine."""

    now: Callable[[], float] = time.monotonic
    cooldown_s: float = 60.0
    threshold: float = 3.0
    window_size: int = 60


class Engine:
    """Stateful stream processor turning C1 records into deduplicated C2 Findings."""

    def __init__(
        self,
        *,
        baseline: Baseline | None = None,
        detectors: dict[str, DetectorFn] | None = None,
        impact_fn: ImpactFn | None = None,
        ctx: EngineContext | None = None,
        verifier: Any | None = None,
        on_verified: Callable[[Any, dict[str, Any]], None] | None = None,
        audience: str = "ops",
        narrate_fn: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        self.ctx = ctx or EngineContext()
        self.baseline: Baseline = baseline if baseline is not None else NullBaseline()
        self.windows = WindowStore(maxlen=self.ctx.window_size)
        if detectors is not None:
            self.detectors = dict(detectors)
        else:
            discover()
            self.detectors = get_detectors()
        self.impact_fn: ImpactFn = impact_fn if impact_fn is not None else identity_impact
        self._comms: dict[int, str] = {}
        self._last_emitted: dict[tuple[str, int], tuple[float, int, frozenset]] = {}
        self._verifier = verifier
        self._on_verified = on_verified
        self._audience = audience
        self._narrate_fn = narrate_fn
        self._verified: list[tuple[Any, dict[str, Any]]] = []

    def _remember_comm(self, item: Sample | Event) -> None:
        if isinstance(item, Event) and item.pid is not None:
            comm = item.raw.get("comm")
            if isinstance(comm, str) and comm:
                self._comms[item.pid] = comm

    def _enrich(self, finding: Finding, sample: Sample, window: PidWindow) -> Finding:
        pid = finding.pid or sample.pid
        ts_ms = finding.ts_ms or sample.ts_ms
        comm = finding.comm or self._comms.get(pid, "")
        fid = finding.id or f"{finding.kind}:{pid}:{ts_ms}"
        out = replace(finding, pid=pid, ts_ms=ts_ms, comm=comm, id=fid)
        return self.impact_fn(out, window, self.baseline)

    def _allow_emit(self, finding: Finding) -> bool:
        now = self.ctx.now()
        key = (finding.kind, finding.pid)
        rank = SEVERITY_RANK.get(finding.severity, 0)
        culprit = finding.culprit.pid if finding.culprit is not None else None
        prev = self._last_emitted.get(key)
        named: frozenset = frozenset()
        if prev is not None:
            prev_t, prev_rank, named = prev
            in_cooldown = (now - prev_t) < self.ctx.cooldown_s
            # A culprit we haven't named yet is news, not a repeat: e.g. a vague
            # "another job" finding must not hide "backup-job holds your CPU".
            new_culprit = culprit is not None and culprit not in named
            if in_cooldown and rank <= prev_rank and not new_culprit:
                return False
            if not in_cooldown:
                named = frozenset()
        if culprit is not None:
            named = named | {culprit}
        self._last_emitted[key] = (now, rank, named)
        return True

    def process(self, item: Sample | Event) -> list[Finding]:
        """Process one Sample or Event and return any newly emitted Findings."""
        self._remember_comm(item)
        if not isinstance(item, Sample):
            return []

        window = self.windows.push(item)
        self.baseline.update(item)

        emitted: list[Finding] = []
        for fn in self.detectors.values():
            findings = fn(window, self.baseline, self.ctx)
            for f in findings:
                enriched = self._enrich(f, item, window)
                if self._allow_emit(enriched):
                    emitted.append(enriched)
        if self._verifier is not None and self._verifier.pending_count > 0:
            done = self._verifier.on_sample(item, now=self.ctx.now())
            if done:
                self._record_verifications(done)
        return emitted

    def _record_verifications(self, results: list[Any]) -> list[tuple[Any, dict[str, Any]]]:
        narrate_fn = self._narrate_fn
        if narrate_fn is None:
            from pitwall.narrator import narrate_action

            narrate_fn = narrate_action
        out: list[tuple[Any, dict[str, Any]]] = []
        for res in results:
            msg = narrate_fn(res.to_dict(), audience=self._audience)
            pair = (res, msg)
            self._verified.append(pair)
            out.append(pair)
            if self._on_verified is not None:
                self._on_verified(res, msg)
        return out

    def apply_fix(
        self,
        finding: Finding,
        *,
        dry_run: bool = False,
        apply_fn: Callable[..., Any] | None = None,
        undo_fn: Callable[..., Any] | None = None,
        narrate_fn: Callable[..., dict[str, Any]] | None = None,
    ) -> Any:
        """Plan, apply, and schedule post-fix verification for a Finding."""
        from pitwall.fixer import apply as default_apply, plan, undo as default_undo
        from pitwall.verify import Verifier

        if narrate_fn is not None:
            self._narrate_fn = narrate_fn
        action = plan(finding)
        applier = apply_fn if apply_fn is not None else default_apply
        res = applier(action, dry_run=dry_run)
        if res.status == "applied" and not dry_run:
            if self._verifier is None:
                self._verifier = Verifier(
                    undo_fn=undo_fn if undo_fn is not None else default_undo,
                    now=self.ctx.now,
                )
            elif undo_fn is not None and self._verifier.undo_fn is None:
                self._verifier.undo_fn = undo_fn
            self._verifier.start(
                finding,
                res,
                self.windows.get(finding.pid),
                now=self.ctx.now(),
            )
        return res

    def tick_verifications(self) -> list[tuple[Any, dict[str, Any]]]:
        """Check for timed-out pending verifications."""
        if self._verifier is None or self._verifier.pending_count == 0:
            return []
        done = self._verifier.tick(now=self.ctx.now())
        return self._record_verifications(done) if done else []

    def pop_verified(self) -> list[tuple[Any, dict[str, Any]]]:
        """Return and clear all completed (ActionResult, C3 message) verifications."""
        out = list(self._verified)
        self._verified.clear()
        return out

    def run(self, records: Iterable[Sample | Event]) -> list[Finding]:
        """Run all records through the engine and return every emitted Finding."""
        out: list[Finding] = []
        for rec in records:
            out.extend(self.process(rec))
        return out


def diagnose_file(
    path: str | Path,
    *,
    engine: Engine | None = None,
    stats: ReaderStats | None = None,
) -> list[Finding]:
    """Diagnose an offline C1 JSONL recording and return emitted Findings."""
    if engine is not None:
        return engine.run(read_file(path, stats=stats))

    sim_t = 0.0

    def _clock() -> float:
        return sim_t

    eng = Engine(ctx=EngineContext(now=_clock))
    out: list[Finding] = []
    for rec in read_file(path, stats=stats):
        if rec.ts_ms > 0:
            sim_t = max(sim_t, rec.ts_ms / 1000.0)
        out.extend(eng.process(rec))
    return out


def findings_to_dicts(findings: Iterable[Finding]) -> list[dict[str, Any]]:
    """Convert Findings to contract C2 dicts."""
    return [f.to_dict() for f in findings]
