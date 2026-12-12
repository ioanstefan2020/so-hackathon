"""Detector registry and auto-discovery for pitwall/detectors/."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Callable

from pitwall.baseline import Baseline
from pitwall.model import Finding
from pitwall.window import PidWindow

DetectorFn = Callable[[PidWindow, Baseline, object], list[Finding]]

_REGISTRY: dict[str, DetectorFn] = {}


def detector(kind: str) -> Callable[[DetectorFn], DetectorFn]:
    """Register a detector function under `kind` (rejects duplicates)."""

    def wrap(fn: DetectorFn) -> DetectorFn:
        if kind in _REGISTRY:
            raise ValueError(f"duplicate detector kind: {kind!r}")
        _REGISTRY[kind] = fn
        return fn

    return wrap


def unregister_detector(kind: str) -> None:
    """Remove a detector by kind (for test cleanup)."""
    _REGISTRY.pop(kind, None)


def get_detectors() -> dict[str, DetectorFn]:
    """Return a shallow copy of currently registered detectors."""
    return dict(_REGISTRY)


def discover(
    directory: Path | None = None,
    *,
    package: str = "pitwall.detectors",
) -> dict[str, DetectorFn]:
    """Import every non-private .py module in directory to trigger @detector."""
    base = directory if directory is not None else Path(__file__).resolve().parent
    if base.is_dir():
        for py_file in sorted(base.glob("*.py")):
            if py_file.name.startswith("_"):
                continue
            mod_name = f"{package}.{py_file.stem}"
            importlib.import_module(mod_name)
    return get_detectors()
