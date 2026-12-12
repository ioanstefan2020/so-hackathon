# Components: what exists, how to use it

**Read this instead of the code.** Each section is owned by the task that builds the component. Update your section before `finish`.

For every component:
- **What:** one or two sentences
- **Run:** an exact command
- **Input:** what it reads (contract ref)
- **Output:** what it writes, with a real example
- **Limits:** what it doesn't do yet
- **Tests:** the command

Status legend: ✅ done · 🚧 in progress · ⬜ not started

---

## observer (D1.1, D1.2, D2.x): 🚧 (D1.1 core done; CLI/multi-PID in D1.2)
- **What:** eBPF tool that attaches to one process (all its threads) and prints one JSON line per second: how many syscalls it made, how many failed, and how long they took (5-bucket histogram).
- **Run:** `bazel build //observer && sudo bazel-bin/observer/observer <PID>`, then Ctrl-C (SIGINT/SIGTERM) to stop, exit code 0. Diagnostics go to stderr, JSON lines to stdout. (Full CLI in docs/CONTRACTS.md C5 once D1.2 lands.)
- **Input:** a target pid (tgid). Threads are included; child processes are not.
- **Output:** contract C1, `event:"sample"` with the required fields only, for now:
  ```json
  {"v":1,"timestamp":1765300001,"ts_ms":1765300001234,"event":"sample","pid":4242,"interval_ms":1000,"syscall_count":5021,"syscall_errors":3,"unmatched_exits":1,"start_failures":2,"syscall_duration_histogram":[4980,35,6,0,0]}
  ```
  - `syscall_count` is always the sum of the histogram. `syscall_errors` counts only completed syscalls that returned < 0.
  - `interval_ms` is the measured length of the interval (monotonic clock), not the nominal 1000.
  - Histogram buckets: <10 µs, <100 µs, <1 ms, <10 ms, ≥10 ms.
- **How it counts:** `raw_syscalls/sys_enter` stores the entry time per thread in a hash map. `sys_exit` looks it up, buckets the duration and deletes the entry. `sched_process_exit` deletes the entry of a thread that dies inside a syscall (exit() never returns). Counters live in a per-CPU array that user space sums each second and diffs against the previous total (a field that goes backwards clamps to 0).
- **Pure logic (reusable, no libbpf):** `//observer:stats`. `observer/buckets.h` holds `duration_bucket(ns)`, shared with the BPF code. `observer/stats.h` holds `stats_add`, `stats_sub`, `stats_sum_percpu`, `stats_syscall_count`, and `format_sample(buf, len, meta, stats)`, which returns the length or `-ENOSPC` and never cuts a line silently.
- **Limits:** one pid; no `observer_start` / `target_exit` lines yet (D1.2). It does not notice when the target exits (D1.2). The first sample can show `unmatched_exits: 1`: a syscall that was already running when we attached (for example a sleep) exits without a recorded entry. That's expected. The entry map holds 16384 threads; past that, `start_failures` counts what was lost.
- **Tests:** `tools/test.sh tests/c/test_stats.c` (no root); `sudo tools/test.sh --integration tests/integration/test_syscall_counts.py` (needs syscall-gen from I1.1).

## observer CLI parser (I1.2): ✅
- **What:** Pure C command-line argument parser (`//observer:cli`, `observer/cli.h`, `observer/cli.c`) implementing contract C5 with no libbpf dependency or global state.
- **API:** `int observer_parse_args(int argc, char **argv, struct observer_opts *o, char *err, size_t errlen);` — returns `0` on success, `-1` on error with a NUL-terminated diagnostic in `err`.
- **Input:** `argc`/`argv` supporting `-i MS` (10..60000, default 1000), `-d SEC` (default 0), `-o FILE` (default NULL/stdout), `-v` / `-q` (mutually exclusive), `--slow-wait-us N` (default 1000), `--msg-layout net|unix`, and either `1..16` positive PIDs or `-- CMD [ARGS...]`.
- **Output:** Populates `struct observer_opts` (`cmd_argv` points directly into `argv` after `--`, leaving target flags untouched).
- **Limits:** Maximum 16 PIDs; PIDs and `-- CMD` cannot be combined; not yet wired into `observer/main.c` (D1.2).
- **Tests:** `tools/test.sh tests/c/test_cli.c` (no root).

## syscall-gen (I1.1): ✅
- **What:** C workload generator (`tests/fixtures/gen/syscall-gen.c`, Bazel `//tests/fixtures/gen:syscall-gen`) producing an exact, paced amount of one kind of kernel activity (`getpid`, `fail`, `sleep`, `spin`, `hop`, `touch`, `write-small`, `fsync`).
- **Run:** `bazel build //tests/fixtures/gen:syscall-gen && bazel-bin/tests/fixtures/gen/syscall-gen --kind K [--rate N] [--duration SEC] [--pin CPU] [--comm NAME] [--sleep-us N] [--cpus A,B] [--threads N]`
- **Input:** CLI flags (`--kind` required; `--rate` default 1000; `--duration` default 5, 0 = until signal; `--pin` CPU; `--comm` process/thread name; `--sleep-us` default 1000; `--cpus A,B` default `0,1`; `--threads` 1..64).
- **Output:** One JSON line to stdout on exit (including on SIGINT/SIGTERM, exit code 0):
  ```json
  {"kind":"getpid","ops":2000,"seconds":2.000,"pid":12345}
  ```
- **Limits:** Every non-spin kind uses the identical loop: one op followed by absolute-deadline `clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME)`; `touch` uses `MADV_NOHUGEPAGE` on 1 MiB anonymous mappings so each page touch triggers a 4 KiB minor fault; `fsync` writes 64 bytes + `fsync` to an unlinked temp file.
- **Tests:** `tools/test.sh tests/py/test_syscall_gen.py` (no root; uses `strace` if available).

## feed producers (I1.3): ⬜

## contracts & fixtures (I1.4): ✅
- **What:** Stdlib-only validators for contracts C1–C4 (`pitwall/contracts.py`) and a deterministic generator (`tests/fixtures/make_samples.py`) producing realistic C1 observer JSONL streams in `tests/fixtures/samples/`.
- **Run:**
  - `python3 tests/fixtures/make_samples.py [--out DIR]` (regenerates all 7 `.jsonl` fixture streams deterministically)
  - In Python: `from pitwall.contracts import validate_observer_line, validate_finding, validate_message, validate_action`
- **Input:** Parsed JSON dict for C1–C4; each validator returns `list[str]` (empty list = valid). Unknown extra fields are accepted; `None` / absent optional fields are allowed.
- **Output:** `tests/fixtures/samples/{calm,noisy-neighbor,syscall-storm,fsync-storm,page-fault-storm,migration-jitter,startup-faults}.jsonl` (`pid: 4242`, culprit `pid: 4411, comm: "backup-job"`, `interval_ms: 1000`).
- **Limits:** `validate_observer_line` validates structure and types per C1 without checking temporal ordering across lines.
- **Tests:** `tools/test.sh tests/py/test_contracts.py tests/py/test_fixture_files.py` (no root).

## scenarios (I2.1): ⬜

## results & report tables (I2.2): ⬜

## pitwall engine (I3.1): ⬜

## baseline (D3.1): ⬜

## detectors (D3.2, I3.2): ⬜

| kind | fires when | fix | owner |
|---|---|---|---|

## impact (D3.3): ⬜

## fixer (D4.1): ⬜

## verify (D4.2): ⬜

## narrator (I4.1): ⬜

## channels: terminal + push (I4.2): ⬜

## status page (I4.3): ⬜

## plots (I5.1): ⬜

## pitwall agent skill (I5.2): ⬜

## demo (I5.3): ⬜

---

## Tooling (already done) ✅

| tool | what | run |
|---|---|---|
| `tools/setup.sh` | installs/checks everything for one machine; asks your name once | `tools/setup.sh` |
| `tools/agent-sync.sh` | git sync + task life cycle (pull, save, start, lock-tests, finish, note) | `tools/agent-sync.sh` (no args shows help) |
| `tools/tasks.py` | reads/updates task cards; `validate` checks the whole plan | `tools/tasks.py list` |
| `tools/test.sh` | runs C (Bazel) + Python unit tests; `--integration` for root tests | `tools/test.sh [files]` |
| `tools/lint.sh` | clang-format (kernel style) + checkpatch | `tools/lint.sh [--fix] [paths]` |
| `tools/run-all.sh` | every given workload × IPC through `run.sh` → `results/` | `tools/run-all.sh` (sudo) |
| `tests/c/check.h` | tiny C test harness: `CHECK`, `CHECK_EQ`, `CHECK_STR_EQ`, `RUN` | see test-first skill |
| `tests/helpers.py` | `ROOT`, `bazel_bin(target)`, `run(cmd)`, `read_jsonl`, `@needs_root` | `from tests.helpers import …` |
