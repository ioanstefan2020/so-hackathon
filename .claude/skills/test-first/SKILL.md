---
name: test-first
description: How to write the tests for a task in this repo BEFORE implementing it - C unit tests (tests/c, Bazel, check.h), Python unit tests (tests/py, unittest), root-only integration tests (tests/integration), fixtures, and an edge-case checklist. Use when writing or fixing tests, or when a locked test seems wrong.
---

# Test first

A test written after the code tends to test what the code *does*. A test written before it tests what the code *must do*. Every task card lists the tests; your job is to make them precise, cover the edges, and see them fail before any implementation exists.

## Where tests go and how they run

| kind | location | framework | run | root? |
|---|---|---|---|---|
| C unit | `tests/c/test_<name>.c` + a `cc_test` in `tests/c/BUILD.bazel` (target name = file name) | `tests/c/check.h` (`CHECK`, `CHECK_EQ`, `CHECK_STR_EQ`, `RUN`) | `tools/test.sh tests/c/test_<name>.c` | no |
| Python unit | `tests/py/test_<name>.py` | `unittest` (stdlib), helpers in `tests/helpers.py` | `tools/test.sh tests/py/test_<name>.py` | no |
| Integration | `tests/integration/test_<name>.py` | `unittest` + `@needs_root` | `sudo tools/test.sh --integration tests/integration/test_<name>.py` | **yes** |
| Fixtures | `tests/fixtures/samples/*.jsonl` (observer streams), `tests/fixtures/gen/` (syscall-gen) | | | |

- All unit tests: `tools/test.sh`.
- Agents can't sudo. For root-only tests, ask the human: `! sudo tools/test.sh --integration …`.

Example cc_test entry (C code under test lives in a `cc_library` in its own package):

```python
cc_test(
    name = "test_stats",
    srcs = ["test_stats.c"],
    deps = [":check", "//observer:stats"],
)
```

## Design pure logic so it's testable

- Kernel and libbpf code is hard to unit-test, so keep it thin. Move the math (buckets, deltas, percentiles, JSON formatting, state machines) into plain C files (`observer/*.c` without libbpf) or plain Python functions, and test those.
- Inject time and I/O: a `now` parameter or `ctx.now`, a fake clock, a fake HTTP server. Tests never sleep for long; prefer fixed timestamps.
- Integration tests prove the wiring end to end, against `syscall-gen` (known activity) and `tools/scenario.sh`.

## Edge-case checklist (go through it for every function)

- **Boundaries:** exactly at a threshold, one below, one above. 0, 1, max (`UINT64_MAX`, 16 vs 17 items).
- **Empty:** empty file, no samples, empty list, missing optional field (absent ≠ 0).
- **Bad input:** garbage line, wrong type, negative number, unknown enum, too-long string, non-terminated C string.
- **Time:** interval of 0 (division!), clock going backwards, first sample (no previous), the last partial interval.
- **Concurrency/processes:** target exits mid-run, two targets, child processes, signals (SIGINT/SIGTERM → clean exit, no orphans).
- **Resources:** buffer too small (error, not silent truncation), map full, permission denied (non-root path gives a clear message).
- **Numbers:** tolerances for anything measured from the kernel (±5–10%), never exact equality on timing.
- **No false alarms:** for every detector, the calm input must produce *nothing*.

## Good tests

- One behaviour per test method, named after it: `test_cooldown_suppresses_repeat_within_60s`.
- Assert the *contract* (docs/CONTRACTS.md), not internal details.
- Failure messages say what was expected: `self.assertLess(p99, 1000, f"p99={p99}us in calm scenario")`.
- Deterministic: a fixed seed, fixed fixtures, no network (fake servers on localhost).
- Fast: each unit test under 1 s, and the whole unit suite under about 1 minute.

## Locking

- `tools/agent-sync.sh lock-tests <ID>` commits the tests and records the sha.
- From then on: if a test is *wrong* (it asserts something the contract doesn't promise, or has a bug), fix it and explain under `## Test changes` in the card. If the test is right and the code fails it, fix the code.
- Never loosen a tolerance just to get green without writing down why.
