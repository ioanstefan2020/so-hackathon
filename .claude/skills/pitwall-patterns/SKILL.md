---
name: pitwall-patterns
description: Code structure and conventions for the pitwall Python package and repo tools (stdlib-only modules, dataclasses, pure detector functions, injected clock, JSONL streaming, CLI, error handling, testing with fixtures). Use before writing or reviewing Python in pitwall/, tools/ or tests/py.
---

# Pitwall Python patterns

## Ground rules

- **Stdlib only** (Python ≥ 3.10). The one exception is `anthropic`, which is optional and imported lazily in `pitwall/narrator/claude.py`. Everything must work without it.
- Run as a module: `python3 -m pitwall …`. Tests: `tools/test.sh tests/py/test_x.py`.
- Contracts first: data crossing a module boundary has the shape in `docs/CONTRACTS.md` (C1–C4). Validate with `pitwall.contracts` in tests.

## Shape of a module

```python
"""One-line purpose. Inputs → outputs (contract Cx)."""
from __future__ import annotations
from dataclasses import dataclass, field

@dataclass(frozen=True)
class Thing:
    ...

def compute(inputs, *, now: float) -> Result:      # pure: same inputs → same output
    ...
```

- Pure functions for the logic (detectors, baseline math, impact, templates). I/O lives at the edges (reader, channels, fixer, cli).
- **Injected clock:** never call `time.time()` inside logic; take `now` or `ctx.now`. Tests pass fixed values.
- **Optional data:** an absent metric is `None`, never 0. Code says `if v is None: return []`.
- No global mutable state. Configuration is passed in, loaded once in `cli.py`.

## Detector pattern (copy this)

```python
from pitwall.detectors import detector
from pitwall.model import Finding, Evidence

@detector("cpu_contention")
def detect(window, baseline, ctx) -> list[Finding]:
    if not baseline.ready(window.pid):
        return []                                   # never guess before learning
    recent = window.last(3)                         # sustained, not a blip
    scores = [baseline.score(window.pid, "runnable_delay_ms", s.get("runnable_delay_ms")) for s in recent]
    if any(sc is None or sc < ctx.threshold for sc in scores):
        return []
    ...
    return [Finding(kind="cpu_contention", severity="warn", evidence=[...], fix=..., confidence=0.9)]
```

- One file per detector. Thresholds are named constants at the top of the file, with a comment saying why.
- Every finding carries evidence with `value` **and** `baseline`. No evidence means no finding.

## Streams and processes

- Read JSONL line by line (`for line in stream`), tolerate bad lines (count them, log once), ignore unknown fields.
- Subprocesses: `subprocess.Popen([...], stdout=PIPE, text=True)` with no `shell=True`; always clean up in `finally` (terminate → wait(timeout) → kill).
- Network (ntfy, Claude): timeouts on every call (≤ 5 s); failures return False / fall back, and never crash the engine.

## Errors and output

- Logging to stderr (`logging`, `-v` sets DEBUG). Stdout is for the product output (cards, `--json`).
- CLI exit codes: 0 ok, 1 usage, 2 input missing or unreadable, 3 runtime failure.
- User-facing text comes from the narrator only (see `pitwall-voice`); modules return data, not sentences.

## Testing patterns

- Fixtures in `tests/fixtures/samples/*.jsonl`. Build windows from them with a small helper rather than hand-making dicts in every test.
- Fake servers with `http.server` on port 0 in a thread; fake clients and clocks via small classes.
- Golden assertions on *contract fields* (kind, culprit, fix.action), not on whole strings.
- The calm fixture must produce no findings: add that assertion to every detector test file.

## Mistakes checklist

- [ ] no `time.time()`, `random` (unseeded) or network inside pure logic
- [ ] `None` handled for every optional metric
- [ ] no bare `except:`; catch specific errors at the edges
- [ ] files/sockets/processes closed (`with`, `finally`)
- [ ] no secrets in code or logs; API keys only from the environment
