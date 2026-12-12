"""Impact model (D3.3): what a finding cost, in time and money.

finding + the pid's recent samples (+ config, + baseline) -> the same finding
with `impact` filled (contract C2). Pure: no clock, no I/O, except
load_config() which reads pitwall.toml.

Formulas, over the last RECENT_N samples (seconds = sum of interval_ms / 1000):
- stale_ratio = message-weighted mean of msg.stale_ratio
- stale_ms_per_s = stale_ratio * 1000: the share of each second the trader
  looked at a stale price, assuming messages are evenly spread
- est_cost_per_hour = stale_ms_per_s * 3600 * usd_per_stale_ms * symbols
- delay_ms_per_s: with msg and a baseline that knows the normal msg.p50_us,
  messages per second * max(0, p50_us - normal p50_us) / 1000 (extra latency
  summed over the messages of one second); otherwise the runnable delay
  (time ready to run but waiting for a CPU) per second
Without msg, stale_ratio and est_cost_per_hour stay None (not measured).
"""
from __future__ import annotations

import logging
import math
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

from pitwall.model import Finding, Impact
from pitwall.window import PidWindow

log = logging.getLogger("pitwall.impact")

# The samples a detector judges on ("sustained, not a blip").
RECENT_N = 3
REPO_ROOT = Path(__file__).resolve().parent.parent
CURRENCY_SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£"}


@dataclass(frozen=True)
class ImpactConfig:
    """[impact] in pitwall.toml."""

    usd_per_stale_ms: float = 0.10  # what one stale millisecond of one symbol costs
    symbols: int = 1  # symbols affected by the slowdown
    currency: str = "USD"


# ---- the model ----


def _per_msg(samples: list) -> tuple[int, float, float] | None:
    """(messages, weighted stale_ratio, weighted p50_us), or None without msg."""
    msgs = [s.msg for s in samples if isinstance(s.msg, dict)]
    if not msgs:
        return None
    count = sum(max(0, int(m.get("count") or 0)) for m in msgs)
    if count == 0:
        return 0, 0.0, 0.0
    stale = sum(max(0, int(m.get("count") or 0)) * float(m.get("stale_ratio") or 0.0)
                for m in msgs) / count
    p50 = sum(max(0, int(m.get("count") or 0)) * float(m.get("p50_us") or 0.0)
              for m in msgs) / count
    return count, min(max(stale, 0.0), 1.0), p50


def _normal_p50_us(baseline: Any, pid: int) -> float | None:
    if baseline is None or not baseline.ready(pid):
        return None
    return baseline.get(pid, "msg.p50_us")


def apply(finding: Finding, window: PidWindow, config: ImpactConfig = ImpactConfig(),
          baseline: Any = None) -> Finding:
    """Return finding with impact filled from the window's last RECENT_N samples.

    An empty window leaves the finding unchanged (impact stays None).
    """
    recent = window.last(RECENT_N)
    seconds = sum(max(0, s.interval_ms) for s in recent) / 1000.0
    if not recent or seconds <= 0:
        return finding

    per_msg = _per_msg(recent)
    normal = _normal_p50_us(baseline, finding.pid) if per_msg else None
    if per_msg and normal is not None:
        count, _, p50 = per_msg
        delay = count / seconds * max(0.0, p50 - normal) / 1000.0
        delay_text = (f"delay = {count / seconds:.0f} messages/s × "
                      f"{max(0.0, p50 - normal):.0f} µs above the normal median latency")
    else:
        delay = sum(s.runnable_delay_ms or 0.0 for s in recent) / seconds
        delay_text = "delay = time ready to run but waiting for a CPU, per second"

    sym = "symbol" if config.symbols == 1 else "symbols"
    if per_msg is None:
        return replace(finding, impact=Impact(
            delay_ms_per_s=max(0.0, delay), currency=config.currency,
            assumption=f"No per-message data, so no cost estimate; {delay_text}."))

    stale_ratio = per_msg[1]
    stale_ms_per_s = stale_ratio * 1000.0
    cost = stale_ms_per_s * 3600 * config.usd_per_stale_ms * config.symbols
    price = fmt_money(config.usd_per_stale_ms, config.currency)
    assumption = (f"{stale_ms_per_s:.1f} stale ms per second "
                  f"({stale_ratio:.1%} of messages late) × 3600 s × "
                  f"{price} per stale ms × {config.symbols} {sym}; {delay_text}.")
    return replace(finding, impact=Impact(
        delay_ms_per_s=max(0.0, delay), stale_ratio=stale_ratio,
        est_cost_per_hour=max(0.0, cost), currency=config.currency,
        assumption=assumption))


def make_impact_fn(config: ImpactConfig) -> Callable[[Finding, PidWindow, Any], Finding]:
    """The Engine's impact_fn hook: Engine(impact_fn=make_impact_fn(load_config()))."""
    def hook(finding: Finding, window: PidWindow, baseline: Any) -> Finding:
        return apply(finding, window, config, baseline=baseline)
    return hook


# ---- config ----


def default_search() -> list[Path]:
    """Where pitwall.toml is looked for: the repo root, then ~/.config/pitwall/."""
    return [REPO_ROOT / "pitwall.toml", Path.home() / ".config" / "pitwall" / "pitwall.toml"]


def _from_table(table: dict[str, Any], where: Path) -> ImpactConfig:
    d = ImpactConfig()
    usd, symbols, currency = d.usd_per_stale_ms, d.symbols, d.currency
    v = table.get("usd_per_stale_ms", usd)
    if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0:
        usd = float(v)
    else:
        log.warning("%s: impact.usd_per_stale_ms must be a number >= 0; using %s", where, usd)
    v = table.get("symbols", symbols)
    if isinstance(v, int) and not isinstance(v, bool) and v >= 1:
        symbols = v
    else:
        log.warning("%s: impact.symbols must be a whole number >= 1; using %s", where, symbols)
    v = table.get("currency", currency)
    if isinstance(v, str) and v.strip():
        currency = v.strip()
    else:
        log.warning("%s: impact.currency must be text like \"USD\"; using %s", where, currency)
    return ImpactConfig(usd_per_stale_ms=usd, symbols=symbols, currency=currency)


def load_config(path: Path | None = None, search: list[Path] | None = None) -> ImpactConfig:
    """Read [impact] from path, or from the first file of search that exists.

    No file found while searching: defaults, quietly. An explicit path that is
    missing, a broken file, or a bad value: a warning, and defaults for what's
    wrong. Unknown keys and sections are ignored.
    """
    if path is None:
        found = [p for p in (search if search is not None else default_search()) if p.is_file()]
        if not found:
            log.debug("no pitwall.toml found; impact uses defaults")
            return ImpactConfig()
        path = found[0]
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        log.warning("%s not found; impact uses defaults", path)
        return ImpactConfig()
    except (OSError, tomllib.TOMLDecodeError) as e:
        log.warning("cannot read %s (%s); impact uses defaults", path, e)
        return ImpactConfig()
    table = data.get("impact", {})
    if not isinstance(table, dict):
        log.warning("%s: [impact] must be a table; impact uses defaults", path)
        return ImpactConfig()
    return _from_table(table, path)


# ---- human rounding, shared with the narrator ----


def _clean(v: float) -> float:
    return v if isinstance(v, (int, float)) and math.isfinite(v) and v > 0 else 0.0


def fmt_ms(ms: float) -> str:
    """0.0412 -> "0.04 ms", 0.004 -> "4 µs", 310.4 -> "310 ms", 1234 -> "1.2 s".

    The unit is picked after rounding, so 999.6 ms is "1.0 s", not "1000 ms".
    Negative or NaN -> "0 ms".
    """
    ms = _clean(ms)
    if ms == 0:
        return "0 ms"
    if ms < 0.01 and round(ms * 1000) < 10:
        return f"{round(ms * 1000):.0f} µs"
    if ms < 1 and round(ms, 2) < 1:
        return f"{max(round(ms, 2), 0.01):.2f} ms"
    if ms < 10 and round(ms, 1) < 10:
        return f"{round(ms, 1):.1f} ms"
    if round(ms) < 1000:
        return f"{round(ms):.0f} ms"
    s = ms / 1000
    if round(s, 1) < 10:
        return f"{round(s, 1):.1f} s"
    return f"{round(s):.0f} s"


def fmt_money(v: float, currency: str = "USD") -> str:
    """1263.4 -> "$1,263" (half up), 4.2 -> "$4.20"; negative or NaN -> "$0".

    Other currencies: "€1,263", "£1,263", or "1,263 CHF" for codes without a
    symbol.
    """
    v = _clean(v)
    cents = int(v * 100 + 0.5)
    if v == 0:
        text = "0"
    elif cents < 1000:
        text = f"{cents // 100}.{cents % 100:02d}"
    else:
        text = f"{int(v + 0.5):,}"
    sym = CURRENCY_SYMBOLS.get(currency)
    return f"{sym}{text}" if sym else f"{text} {currency}"
