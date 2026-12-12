---
name: pitwall
description: Diagnose Linux process slowdowns, latency spikes, and noisy neighbors in one call using Pitwall's eBPF observer and statistical detectors, then propose safe reversible fixes. Use when investigating slow trading/feed handlers, unexpected latency regressions, CPU contention, syscall storms, or recorded C1 observer JSONL files.
---

# Pitwall: kernel slowdown diagnosis & safe remediation

Use Pitwall when a latency-sensitive service (such as a market-data feed handler) slows down, drops behind, or needs a health check, or when inspecting a recorded C1 observer JSONL stream (`results/*.json`, `tests/fixtures/samples/*.jsonl`). Pitwall turns raw kernel metrics into structured findings (Contract C2) and plain-language explanations (Contract C3).

## Safety rule (always follow)

**Always dry-run fixes first and ask the human before applying.**

1. Run `python3 -m pitwall fix apply FINDING.json --dry-run` first to verify guardrails and inspect the planned action.
2. Show the planned action and its `finding` evidence/impact to the human and wait for explicit approval before running `pitwall fix apply` without `--dry-run`.
3. Never apply `advice_only` findings automatically (`fixer` refuses them), and never bypass guardrails (PID 1, kernel threads, `observer`, or Pitwall itself).
4. Record the returned `undo_token` so any applied fix can be rolled back immediately with `pitwall fix undo <TOKEN>` (or `pitwall fix undo --all`).

## Exact commands

### 1. Diagnose a recorded JSONL trace (offline, no root)

```bash
python3 -m pitwall diagnose tests/fixtures/samples/calm.jsonl --json
```

```bash
python3 -m pitwall diagnose tests/fixtures/samples/noisy-neighbor.jsonl --json --audience dev
```

Options:
- `--json`: prints a single stable JSON document `{"status": "ok"|"degraded", "findings": [...], "messages": [...]}`.
- `--audience trader|ops|dev`: selects message wording (default `ops`; use `dev` for metrics and culprit PIDs).

### 2. Watch a stream or live process with a bounded duration

Stream C1 JSONL on stdin (no root required):

```bash
python3 -m pitwall watch --stdin --json --duration 5 < tests/fixtures/samples/syscall-storm.jsonl
```

Attach to a live process or launch a command (requires `sudo` for eBPF):

```bash
sudo python3 -m pitwall watch --pid <PID> --json --duration 30 --audience ops
sudo python3 -m pitwall watch --json --duration 30 --audience dev -- <CMD...>
```

Notes:
- `--duration SEC` stops watching after `SEC` seconds (and passes `-d SEC` to `observer`).
- `--json` suppresses terminal cards on stdout so stdout stays valid JSON.

### 3. Dry-run, apply, and undo a fix (Contract C4)

Save a single C2 finding object from `findings[i]` into `finding.json`, then dry-run first:

```bash
python3 -m pitwall fix apply finding.json --dry-run
```

Only after the human approves the dry-run output:

```bash
sudo python3 -m pitwall fix apply finding.json
```

Rollback if needed (`--all` reverts every active fix in reverse order):

```bash
sudo python3 -m pitwall fix undo <UNDO_TOKEN>
sudo python3 -m pitwall fix undo --all
```

## How to read the JSON output

Both `pitwall diagnose ... --json` and `pitwall watch ... --json --duration N` emit:

```json
{
  "status": "ok | degraded",
  "findings": [ "... Contract C2 Finding objects ..." ],
  "messages": [ "... Contract C3 Message objects ..." ]
}
```

- **`status`**: `"ok"` when `findings` is empty; `"degraded"` when at least one finding exists.
- **`findings[i]` (Contract C2)**:
  - `kind`: `cpu_contention`, `syscall_storm`, `fsync_per_message`, `page_fault_storm`, `migration_jitter`, `lock_contention`, `blocked_io`, or `latency_regression`.
  - `severity`: `info`, `warn`, or `critical`.
  - `culprit`: optional `{"pid": int, "comm": str}` naming who caused the delay (e.g., `backup-job`).
  - `evidence`: list of `{"metric": str, "value": number, "baseline": number, "unit": str}` comparing the current 3-sample window against the learned `RobustBaseline`.
  - `impact`: `{"delay_ms_per_s": number, "currency": str, "assumption": str}` plus `stale_ratio` and `est_cost_per_hour` when per-message latency (`msg`) was measured.
  - `fix`: `{"action": "pin_cpu|renice|cap_cpu|advice_only", "target_pid": int, "params": {...}, "reversible": bool, "description": str}`.
  - `confidence`: `0.0` to `1.0`.
- **`messages[i]` (Contract C3)**:
  - `title` (<= 60 chars) and `body` (<= 240 chars) in plain language for the requested `--audience`, plus suggested `actions`.

## Example outputs

Healthy trace (`calm.jsonl`):

```json
{
  "status": "ok",
  "findings": [],
  "messages": []
}
```

Contended trace (`noisy-neighbor.jsonl`, abbreviated):

```json
{
  "status": "degraded",
  "findings": [
    {
      "v": 1,
      "id": "cpu_contention:4242:1765300042000",
      "kind": "cpu_contention",
      "severity": "warn",
      "pid": 4242,
      "culprit": {"pid": 4411, "comm": "backup-job"},
      "fix": {"action": "pin_cpu", "target_pid": 4242, "params": {"cpu": 23}, "reversible": true}
    }
  ],
  "messages": [
    {
      "v": 1,
      "finding_id": "cpu_contention:4242:1765300042000",
      "audience": "dev",
      "title": "cpu_contention on pid-4242 (pid 4242)",
      "severity": "warn"
    }
  ]
}
```
