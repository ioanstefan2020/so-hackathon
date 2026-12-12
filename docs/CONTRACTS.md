# Contracts between components

These are the formats each part of the system reads and writes. Code on both sides is written against this file, not against each other's code.

**Changing a contract:**
1. Add fields freely; consumers must ignore fields they don't know.
2. Never rename or remove a field, and never change its meaning or unit without updating this file *and* telling the other person in `docs/NOTES.md`.
3. Bump `"v"` when a change breaks readers.

---

## C1. Observer output: JSON Lines

One JSON object per line, written to stdout or to `-o FILE`. Every line has these keys:

| key | type | meaning |
|---|---|---|
| `v` | int | contract version, currently `1` |
| `timestamp` | int | Unix time, seconds (the assignment's required field) |
| `ts_ms` | int | Unix time, milliseconds |
| `event` | string | `sample`, `thread_start`, `thread_exit`, `slow_wait`, `target_exit`, `observer_start` |
| `pid` | int | target process id (tgid) |

### `event: "sample"`, once per interval per target

Required (stage 1, assignment):

| key | type | meaning |
|---|---|---|
| `interval_ms` | int | real length of this interval |
| `syscall_count` | int | completed syscalls in the interval |
| `syscall_errors` | int | of those, how many returned < 0 |
| `unmatched_exits` | int | exits with no recorded entry |
| `start_failures` | int | entry timestamps that could not be stored |
| `syscall_duration_histogram` | int[5] | buckets <10µs, <100µs, <1ms, <10ms, ≥10ms |

Optional (stage 2+). Absent means "not measured", never 0:

| key | type | meaning |
|---|---|---|
| `syscalls_top` | array of `{name, nr, count, errors, total_us, max_us}` | top 8 syscalls by total time, this interval |
| `cpu_time_ms` | int | cumulative on-CPU time since attach |
| `cpu_percent` | number | on-CPU time / interval wall time × 100 (can exceed 100 with threads) |
| `context_switches` | int | voluntary + involuntary, this interval |
| `voluntary_switches` / `involuntary_switches` | int | blocked vs. preempted while runnable |
| `runnable_delay_ms` | number | total time ready to run but waiting for a CPU |
| `runnable_delay_histogram_us` | int[5] | same 5 buckets as syscalls |
| `off_cpu_blocked_ms` / `off_cpu_runnable_ms` | number | off-CPU time split by why |
| `cpu_migrations` | int | moves between CPUs |
| `page_faults` / `minor_page_faults` / `major_page_faults` | int | this interval |
| `rss_bytes` | int | snapshot |
| `wait_culprits` | array of `{pid, comm, cpu, wait_ms}` | who held the CPU while our threads waited, top 5 by `wait_ms` |
| `msg` | object `{count, p50_us, p99_us, max_us, stale_ratio}` | per-message latency, producer timestamp → consumer receive (socket variants only). `stale_ratio` is the fraction of this interval's messages that arrived later than the stale threshold (`--stale-us`, default 1000 µs) |
| `threads` | int | live threads of the target |

### Other events

| event | extra keys |
|---|---|
| `observer_start` | `targets: [pid…]`, `interval_ms`, `kernel: "7.0.0-…"` |
| `thread_start` / `thread_exit` | `tid`, `comm` |
| `slow_wait` | `tid`, `cpu`, `wait_us`, `culprit: {pid, comm}`: one thread waited for a CPU longer than the threshold (ring buffer) |
| `target_exit` | `exit_code` (if known) |

Example lines (more in `tests/fixtures/samples/`):

```json
{"v":1,"timestamp":1765300001,"ts_ms":1765300001000,"event":"sample","pid":4242,"interval_ms":1000,"syscall_count":5021,"syscall_errors":0,"unmatched_exits":0,"start_failures":0,"syscall_duration_histogram":[4980,35,6,0,0],"runnable_delay_ms":0.4,"wait_culprits":[]}
{"v":1,"timestamp":1765300021,"ts_ms":1765300021000,"event":"slow_wait","pid":4242,"tid":4242,"cpu":3,"wait_us":2900,"culprit":{"pid":4411,"comm":"backup-job"}}
```

---

## C2. Finding: pitwall detectors → everything after

```json
{
  "v": 1,
  "id": "cpu_contention:4242:1765300021000",
  "kind": "cpu_contention",
  "severity": "warn",
  "ts_ms": 1765300021000,
  "pid": 4242,
  "comm": "md-net-consumer",
  "summary": "runnable 31% of the time; CPU 3 held by backup-job",
  "culprit": {"pid": 4411, "comm": "backup-job"},
  "evidence": [
    {"metric": "runnable_delay_ms", "value": 310.0, "baseline": 0.5, "unit": "ms/s"},
    {"metric": "msg.p99_us", "value": 3100, "baseline": 40, "unit": "us"}
  ],
  "impact": {"delay_ms_per_s": 310.0, "stale_ratio": 0.042, "est_cost_per_hour": 1260.0,
             "currency": "USD", "assumption": "$0.10 per stale-ms per symbol (configurable)"},
  "fix": {"action": "pin_cpu", "target_pid": 4242, "params": {"cpu": 7},
          "reversible": true, "description": "move the feed handler to idle CPU 7"},
  "confidence": 0.9
}
```

- `kind` is one of: `cpu_contention`, `syscall_storm`, `fsync_per_message`, `page_fault_storm`, `migration_jitter`, `lock_contention`, `blocked_io`, `latency_regression`.
- `severity` is `info`, `warn` or `critical`.
- `fix.action` is one of: `pin_cpu`, `renice`, `cap_cpu`, `advice_only`.
- `summary` is for developers. Human wording comes from the narrator (C3).
- A detector never sets `impact`; the impact model does.
- `impact.stale_ratio` and `impact.est_cost_per_hour` are absent when the target has no per-message data (`msg`): the cost is not measured then, never 0. `delay_ms_per_s`, `currency` and `assumption` are always there. Formulas: COMPONENTS.md "impact (D3.3)".

## C3. Message: narrator → channels

```json
{"v": 1, "finding_id": "cpu_contention:4242:1765300021000", "audience": "trader",
 "title": "Your price feed is 3 ms behind",
 "body": "backup-job is sharing its CPU. Traders saw stale prices 4% of the time (≈ $1,260/hour).",
 "actions": [{"label": "Fix it", "action": "apply"}, {"label": "Why?", "action": "why"},
             {"label": "Snooze 1h", "action": "snooze"}],
 "severity": "warn"}
```

- `audience` is `trader`, `ops` or `dev`.
- `title` is at most 60 characters and `body` at most 240. Voice rules are in the `pitwall-voice` skill.

## C4. Action result: fixer → verifier and channels

```json
{"v": 1, "finding_id": "…", "action": "pin_cpu", "status": "applied",
 "undo_token": "pin_cpu:4242:0-23", "dry_run": false, "detail": "pid 4242 → CPU 7",
 "before": {"msg.p99_us": 3100}, "after": {"msg.p99_us": 40}, "verdict": "improved"}
```

- `status` is `planned` (dry-run), `applied`, `failed`, `undone` or `refused` (guardrail).
- `verdict` is `improved`, `no_change` or `worse` (worse triggers auto-undo); it's empty until verified.

---

## C5. Command lines

```
observer [-i MS] [-d SEC] [-o FILE] [-v|-q] [--slow-wait-us N]
         [--msg-layout net|unix] [--stale-us N] (PID [PID...] | -- CMD [ARGS...])
    -i interval in ms (default 1000)    -d stop after SEC seconds (default: until targets exit)
    -o write JSON lines to FILE          -v / -q  more / less diagnostics on stderr
    -- CMD: start CMD paused, attach, then let it run (nothing is missed)
    exit codes: 0 ok, 1 usage error, 2 BPF load/attach failure, 3 target not found

feed-{net,unix,shm}-producer [--rate N/s] [--duration SEC] [--file PATH] [--loop]
    speaks exactly the wire format of the matching market-data consumer

tools/scenario.sh <calm|noisy-neighbor|io-storm|mem-pressure> [--duration SEC] [--cpu N] [--ipc net|unix|shm]
    prints the PIDs it started as JSON: {"consumer":…, "producer":…, "noise":…, "cpu":…}

pitwall watch [--audience trader|ops|dev] [--push TOPIC] [--web PORT] [--auto-fix] (--pid PID | -- CMD...)
pitwall diagnose FILE.jsonl [--json] [--audience …]   # offline: findings for a recorded run
pitwall fix (apply FINDING.json | undo TOKEN) [--dry-run]
pitwall demo                                          # the scripted on-stage demo
```
