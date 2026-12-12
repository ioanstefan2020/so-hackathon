"""Baseline interface and NullBaseline stub (real learner lives in D3.1)."""

from __future__ import annotations

from typing import Protocol

from pitwall.model import Sample


class Baseline(Protocol):
    """Interface between the engine/detectors and the baseline learner (D3.1)."""

    def update(self, sample: Sample) -> None:
        """Incorporate a new interval sample into the baseline."""

    def ready(self, pid: int) -> bool:
        """Return True once enough calm samples exist to trust detections."""

    def get(self, pid: int, metric: str) -> float | None:
        """Return the learned baseline center for (pid, metric), or None."""

    def score(self, pid: int, metric: str, value: float | None) -> float | None:
        """Return robust z-score of value vs baseline, or None if unavailable."""


class NullBaseline:
    """Stub baseline: always ready, holds no historical statistics."""

    def update(self, sample: Sample) -> None:
        return None

    def ready(self, pid: int) -> bool:
        return True

    def get(self, pid: int, metric: str) -> float | None:
        return None

    def score(self, pid: int, metric: str, value: float | None) -> float | None:
        return None


class RobustBaseline:
    """D3.1 stub: implemented after the tests are locked."""

    def __init__(self, warmup_n: int = 30) -> None:
        raise NotImplementedError
