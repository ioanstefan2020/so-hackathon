# eBPF Market Data Observer & Pitwall Analysis

## Overview

This report summarizes the kernel-level behaviour of the three benchmark workloads (`market-data`, `cpu-intensive`, `io-intensive`) across all three IPC mechanisms (`shm`, `unix`, `net`), plus our paced `feed/` workload and bonus Pitwall capabilities.

---

## 1. Which IPC mechanism makes the most system calls? Why?

### Data

Generated via `python3 tools/summarize_results.py results/*.json`:

### IPC comparison by workload (syscalls/s)

| workload | role | shm | unix | net |
| --- | --- | --- | --- | --- |
| cpu-intensive | consumer | 0.0 | 1.7 | 1918.6 |
| cpu-intensive | producer | 0.0 | 0.0 | 2346.8 |
| feed | consumer | 2024.4 | 1033.5 | 1033.7 |
| feed | producer | 2027.3 | 2019.3 | 2019.0 |
| io-intensive | consumer | 420.0 | 435.1 | 454.8 |
| io-intensive | producer | 275.4 | 144.5 | 0.0 |
| market-data | consumer | – | – | – |
| market-data | producer | – | – | – |

![Syscalls/s Over Time by IPC](docs/img/syscalls-over-time.svg)

### Explanation

_TODO (D5.1)._

---

## 2. Why does the `shm` variant behave differently from the socket ones?

### Data

From the paced `feed` and `cpu-intensive` runs (`python3 tools/summarize_results.py results/*.json`):

| file | samples | syscalls/s | errors/s | <10µs % | <100µs % | <1ms % | <10ms % | ≥10ms % | cpu % | runnable ms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| cpu-intensive-net-consumer.json | 5 | 1918.6 | 0.0 | 99.9 | 0.1 | 0.0 | 0.0 | 0.0 | 98.3 | 0.07 |
| cpu-intensive-shm-consumer.json | 43 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 99.7 | 1.66 |
| cpu-intensive-unix-consumer.json | 9 | 1.7 | 0.1 | 40.0 | 60.0 | 0.0 | 0.0 | 0.0 | 53.8 | 0.04 |
| feed-net-consumer.json | 6 | 1033.7 | 1.2 | 3.1 | 0.2 | 69.7 | 27.0 | 0.0 | 2.1 | 3.72 |
| feed-shm-consumer.json | 6 | 2024.4 | 1.2 | 50.7 | 0.1 | 44.8 | 4.3 | 0.0 | 0.9 | 2.70 |
| feed-unix-consumer.json | 6 | 1033.5 | 1.2 | 3.3 | 0.2 | 77.6 | 18.9 | 0.0 | 1.2 | 4.85 |

### Explanation

_TODO (D5.1)._

---

## 3. How does the histogram change between `cpu-intensive` and `io-intensive`?

### Data

![Syscall Duration Distribution by IPC and Workload](docs/img/syscall-histogram.svg)

Full per-file summary (`python3 tools/summarize_results.py results/*.json`):

| file | samples | syscalls/s | errors/s | <10µs % | <100µs % | <1ms % | <10ms % | ≥10ms % | cpu % | runnable ms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| cpu-intensive-net-consumer.json | 5 | 1918.6 | 0.0 | 99.9 | 0.1 | 0.0 | 0.0 | 0.0 | 98.3 | 0.07 |
| cpu-intensive-net-producer.json | 4 | 2346.8 | 0.0 | 99.9 | 0.1 | 0.0 | 0.0 | 0.0 | 98.2 | 0.26 |
| cpu-intensive-shm-consumer.json | 43 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 99.7 | 1.66 |
| cpu-intensive-shm-producer.json | 38 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 100.0 | 0.13 |
| cpu-intensive-unix-consumer.json | 9 | 1.7 | 0.1 | 40.0 | 60.0 | 0.0 | 0.0 | 0.0 | 53.8 | 0.04 |
| cpu-intensive-unix-producer.json | 4 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 99.3 | 0.28 |
| feed-net-consumer.json | 6 | 1033.7 | 1.2 | 3.1 | 0.2 | 69.7 | 27.0 | 0.0 | 2.1 | 3.72 |
| feed-net-producer.json | 6 | 2019.0 | 1.0 | 42.5 | 8.2 | 48.7 | 0.5 | 0.0 | 1.8 | 2.42 |
| feed-shm-consumer.json | 6 | 2024.4 | 1.2 | 50.7 | 0.1 | 44.8 | 4.3 | 0.0 | 0.9 | 2.70 |
| feed-shm-producer.json | 6 | 2027.3 | 1.3 | 50.6 | 0.1 | 47.7 | 1.6 | 0.0 | 0.9 | 2.32 |
| feed-unix-consumer.json | 6 | 1033.5 | 1.2 | 3.3 | 0.2 | 77.6 | 18.9 | 0.0 | 1.2 | 4.85 |
| feed-unix-producer.json | 6 | 2019.3 | 1.2 | 49.5 | 1.3 | 47.9 | 1.3 | 0.0 | 1.0 | 2.41 |
| io-intensive-net-consumer.json | 66 | 454.8 | 0.0 | 35.1 | 31.4 | 0.2 | 32.9 | 0.4 | 1.3 | 2.15 |
| io-intensive-net-producer.json | 1 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.00 |
| io-intensive-shm-consumer.json | 71 | 420.0 | 0.0 | 33.9 | 32.6 | 0.2 | 32.1 | 1.1 | 1.3 | 2.02 |
| io-intensive-shm-producer.json | 72 | 275.4 | 0.0 | 49.6 | 0.6 | 0.0 | 47.8 | 2.0 | 0.3 | 0.85 |
| io-intensive-unix-consumer.json | 69 | 435.1 | 0.0 | 32.8 | 33.8 | 0.1 | 32.6 | 0.6 | 1.2 | 1.76 |
| io-intensive-unix-producer.json | 68 | 144.5 | 0.0 | 99.1 | 0.4 | 0.0 | 0.0 | 0.5 | 0.1 | 0.01 |
| market-data-net-consumer.json | 0 (no samples) | – | – | – | – | – | – | – | – | – |
| market-data-net-producer.json | 0 (no samples) | – | – | – | – | – | – | – | – | – |
| market-data-shm-consumer.json | 0 (no samples) | – | – | – | – | – | – | – | – | – |
| market-data-shm-producer.json | 0 (no samples) | – | – | – | – | – | – | – | – | – |
| market-data-unix-consumer.json | 0 (no samples) | – | – | – | – | – | – | – | – | – |
| market-data-unix-producer.json | 0 (no samples) | – | – | – | – | – | – | – | – | – |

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

![Feed Scenario: msg p99 and Runnable Delay Over Time](docs/img/feed-scenario-latency.svg)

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
