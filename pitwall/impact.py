"""Impact model (D3.3): what a finding cost, in time and money. TODO(D3.3)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ImpactConfig:
    usd_per_stale_ms: float = 0.10
    symbols: int = 1
    currency: str = "USD"


def apply(finding, window, config=ImpactConfig(), baseline=None):
    return finding


def make_impact_fn(config):
    return lambda finding, window, baseline: finding


def default_search() -> list[Path]:
    return []


def load_config(path=None, search=None) -> ImpactConfig:
    return ImpactConfig()


def fmt_ms(ms: float) -> str:
    return ""


def fmt_money(v: float, currency: str = "USD") -> str:
    return ""
