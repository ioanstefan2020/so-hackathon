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

## observer (D1.1, D1.2, D2.x): ⬜
- **What:** eBPF tool that attaches to processes and prints one JSON line per interval about what they cost the kernel.
- **Run:** `sudo bazel-bin/observer/observer <PID>` (full CLI in docs/CONTRACTS.md C5 once D1.2 lands)
- **Input:** target pid(s) or a command
- **Output:** contract C1
- **Limits:** —
- **Tests:** `tools/test.sh tests/c/test_stats.c`, `sudo tools/test.sh --integration`

## observer CLI parser (I1.2): ⬜

## syscall-gen (I1.1): ⬜

## feed producers (I1.3): ⬜

## contracts & fixtures (I1.4): ⬜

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
