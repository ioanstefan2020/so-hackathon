# eBPF Market Data Observer & Pitwall Analysis

## Overview

This report summarizes the kernel-level behaviour of the three benchmark workloads (`market-data`, `cpu-intensive`, `io-intensive`) across all three IPC mechanisms (`shm`, `unix`, `net`), plus our paced `feed/` workload and bonus Pitwall capabilities.

> **Status:** Skeleton created in I2.2. Run `sudo tools/run-all.sh` and `sudo tools/run-feed.sh <ipc>` to collect `results/*.json`, then populate the tables below with `python3 tools/summarize_results.py results/*.json` and complete explanations in D5.1.

---

## 1. Which IPC mechanism makes the most system calls? Why?

### Data

<!-- Generated via: python3 tools/summarize_results.py results/*.json -->
_Pending `results/*.json` collection._

### Explanation

_TODO (D5.1)._

---

## 2. Why does the `shm` variant behave differently from the socket ones?

### Data

_Pending `results/*.json` collection._

### Explanation

_TODO (D5.1)._

---

## 3. How does the histogram change between `cpu-intensive` and `io-intensive`?

### Data

_Pending `results/*.json` collection._

### Explanation

_TODO (D5.1)._

---

## Bonus features

Each bonus feature implemented beyond the 6 core TODOs is indexed here (what it does, how it was measured, example output, and what it shows):

1. **Observer runtime & CLI (`D1.2`, `I1.2`):** launch mode (`-- CMD`), multi-PID monitoring, process-tree fork tracking, precise `clock_nanosleep` intervals, exit detection, `-i`/`-d`/`-o`/`-v`/`-q` flags.
2. **Per-syscall breakdown (`D2.1`):** `syscalls_top` top-8 syscalls per interval.
3. **Scheduler metrics & culprit attribution (`D2.2`, `D2.3`):** CPU utilization, context switches, runnable delay, migrations, and `wait_culprits` / `slow_wait` ring buffer events.
4. **Memory & message latency (`D2.4`, `D2.5`):** minor/major page faults, RSS, and socket `msg` p50/p99/stale ratio.
5. **Paced feed producers & scenario kit (`I1.3`, `I2.1`):** sustained workloads (`feed/`) and deterministic contention scenarios (`tools/scenario.sh`).
6. **Plots & tool comparison (`I5.1`, `D5.1`):** `tools/plot_results.py` SVGs in `docs/img/`, observer overhead benchmark, and `strace`/`perf`/`bpftrace` comparison.
7. **Pitwall product (`I3.x`, `D3.x`, `I4.x`, `I5.2`, `I5.3`):** automated baseline learning, root-cause detectors, business impact estimation, safe reversible fixes with auto-undo, plain-language narrator, ntfy push + projector status page, and AI agent skill.

---

## How to reproduce

```bash
# 1. Build everything (observer, workloads, feed producers, syscall-gen)
bazel build //...

# 2. Collect results for all 9 given workload x IPC combinations (needs root)
sudo tools/run-all.sh both

# 3. Collect paced feed results across all 3 IPCs (needs root)
for ipc in shm unix net; do
    sudo tools/run-feed.sh "$ipc" consumer 6 1000
    sudo tools/run-feed.sh "$ipc" producer 6 1000
done

# 4. Generate summary tables and SVG plots
python3 tools/summarize_results.py results/*.json
python3 tools/plot_results.py results/*.json -o docs/img/

# 5. Run unit and root integration tests
tools/test.sh
sudo tools/test.sh --integration
```
