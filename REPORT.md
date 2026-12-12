# eBPF Market Data Observer & Pitwall Analysis

## Overview

**Team 25:** Apalaghiei Ioan & Stan David Gabriel

This report summarizes the kernel-level behaviour of the three benchmark workloads (`market-data`, `cpu-intensive`, `io-intensive`) across all three IPC mechanisms (`shm`, `unix`, `net`), plus our paced `feed/` workload, bonus kernel metrics, and our end-to-end remediation product **Pitwall**.

> **Submission artefacts & non-overwriting runner:** All captured observer artefacts live in `results/` and are preserved untouched in `submitted-results/` so running `./run.sh` never overwrites our submitted traces. To compile everything, run all unit tests, and execute a live observer trace into `run-output/` without modifying `results/` or `submitted-results/`, run `./compile-and-run.sh` (with `sudo` for live eBPF attachment, or `sudo ./compile-and-run.sh --demo` for the full noisy-neighbor + auto-fix demo).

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

The answer depends on whether the workload sends **one syscall per message** or **batches**, and on **who wakes whom** in shared memory:

1. **In the unpaced `cpu-intensive` workload, `net` makes the most system calls by far** (`1,918.6 syscalls/s` consumer, `2,346.8 syscalls/s` producer in [results/cpu-intensive-net-consumer.json](results/cpu-intensive-net-consumer.json) and [results/cpu-intensive-net-producer.json](results/cpu-intensive-net-producer.json)), while `unix` makes almost none (`1.7/s` consumer, `0.0/s` producer) and `shm` makes `0.0/s`.
   - **`net-sock`** sends and receives each 4-byte Collatz value one at a time via `send_all` (`sendto`) and `recv_all` (`recvfrom`) inside the 10,000-item loop (`MAX_VALUES_PRODUCED = 10000`), so `syscalls_top` is >99% `sendto`/`recvfrom`.
   - **`unix-sock`** computes all 10,000 values into an `iovec[10000]` array first, then transfers them in chunks of up to `IOV_BATCH_LIMIT = 1024` iovecs per `writev` / `readv` (~10 syscalls total; `readv: 9` across the 9 full samples in [results/cpu-intensive-unix-consumer.json](results/cpu-intensive-unix-consumer.json)).
   - **`shm`** uses `MAX_VALUES_PRODUCED = 50000` (with `COLLATZ_BATCH = 5000` vs. `3000` on sockets), maps shared memory once, and spins in user space (`0.0 syscalls/s`).

2. **In the paced `feed` workload (1,000 messages/s, packed 27-byte (`net`) / 32-byte (`unix`, `shm`) `PacketData` messages, no batching), `shm` actually makes *more* syscalls than either socket variant**: `2,024.4 syscalls/s` for the consumer ([results/feed-shm-consumer.json](results/feed-shm-consumer.json)) vs. `1,033.7/s` for `net` ([results/feed-net-consumer.json](results/feed-net-consumer.json)) and `1,033.5/s` for `unix` ([results/feed-unix-consumer.json](results/feed-unix-consumer.json)).
   - Socket consumers only execute ~1 `recvfrom` per incoming message (`6,005` calls over 6 s), whereas the `shm` consumer uses a process-shared mutex + condition variable (`pthread_cond_wait` + `pthread_cond_signal`), issuing ~2 `futex` syscalls per message (`11,812` `futex` calls over 6 s: one `FUTEX_WAIT` to sleep until the buffer is non-empty, plus one `FUTEX_WAKE` to notify the producer).
   - Producers show ~2,020 syscalls/s in all three `feed` variants because each paced iteration does one `clock_nanosleep` plus one `sendto` (sockets) or `futex` (`shm`).

3. **In `io-intensive`, all three consumers sit near ~420–455 syscalls/s** ([results/io-intensive-net-consumer.json](results/io-intensive-net-consumer.json), [results/io-intensive-shm-consumer.json](results/io-intensive-shm-consumer.json), [results/io-intensive-unix-consumer.json](results/io-intensive-unix-consumer.json)) because throughput is throttled to ~150 msg/s by per-message `fsync(out_fd)` (`3` syscalls per message on sockets: `recvfrom` + `write` + `fsync`, and `futex` + `write` + `fsync` on `shm`).

*(Note: unpaced `market-data` finishes its 10,000 updates in tens of milliseconds before the 1 s sampling interval completes, which is why [results/market-data-net-consumer.json](results/market-data-net-consumer.json) and its siblings have 0 full samples—motivating our `-- CMD` launch mode in `D1.2` and paced `feed/` producers in `I1.3`.)*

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

`shm` differs from `net` and `unix` sockets in two fundamental ways—one architectural, and one specific to a subtle bug in `cpu-intensive/shm`:

1. **Data moves in user-space memory; only synchronization (if any) enters the kernel.**
   - On `net` (`AF_INET`) and `unix` (`AF_UNIX`), every message crosses the user/kernel boundary via `sendto`/`recvfrom` (or `writev`/`readv`) so the kernel can copy bytes between socket buffers and wake blocked readers.
   - On `shm` (`shm_open` + `mmap(MAP_SHARED)`), the payload stays in shared pages (`0` copy syscalls). If the workload uses a condition variable (`market-data/shm` and `io-intensive/shm`), the kernel only sees `futex` syscalls (`2,000/s` in [results/feed-shm-consumer.json](results/feed-shm-consumer.json), `9,916` `futex` calls in [results/io-intensive-shm-consumer.json](results/io-intensive-shm-consumer.json)).
   - Consequently, `observer`'s socket message-latency tracking (`D2.5`) cannot infer `shm` per-message latency from syscalls without intrusive user-space probes, because `shm` payload reads/writes are plain memory loads/stores.

2. **Why `cpu-intensive/shm` pins two cores at ~100% CPU with `0.0 syscalls/s` (missing `PTHREAD_PROCESS_SHARED` + busy polling):**
   - `cpu-intensive/shm/producer.c` initializes the shared mutex with `pthread_mutex_init(&cb->mutex, NULL)`—omitting `pthread_mutexattr_setpshared(&attr, PTHREAD_PROCESS_SHARED)`—and has **no condition variable**.
   - `cpu-intensive/shm/consumer.c` runs an unbounded `while (1)` loop that locks `&cb->mutex`, checks `produced_count > consumed_count`, and unlocks immediately if nothing is ready.
   - When the mutex is uncontended (or initialized without `PTHREAD_PROCESS_SHARED` so each process treats it as `FUTEX_PRIVATE`), `pthread_mutex_lock`/`unlock` stays completely in user space via atomic CAS instructions. Both `producer` (`100.0%` CPU in [results/cpu-intensive-shm-producer.json](results/cpu-intensive-shm-producer.json)) and `consumer` (`99.7%` CPU, `83.5` involuntary switches/s, `0.0` voluntary switches/s in [results/cpu-intensive-shm-consumer.json](results/cpu-intensive-shm-consumer.json)) burn full cores busy-polling instead of sleeping in the kernel.
   - By contrast, `feed-shm-consumer` (which properly uses `PTHREAD_PROCESS_SHARED` mutex + condvar) sleeps in `futex`, using only `0.9%` CPU (`1,000` voluntary switches/s) vs. `2.1%` CPU on `feed-net-consumer` (which traverses the TCP loopback stack).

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

The syscall duration histogram shifts dramatically from **left-skewed (`<10 µs`)** in `cpu-intensive` to **strongly bimodal (`<100 µs` vs. `1–10 ms` / `≥10 ms`)** in `io-intensive`:

1. **`cpu-intensive` (compute-bound, non-blocking I/O):**
   - In [results/cpu-intensive-net-consumer.json](results/cpu-intensive-net-consumer.json), **99.9%** of all `recvfrom` calls complete in **`<10 µs`** (and `0.1%` in `<100 µs`), because the producer and consumer saturate the CPU (`98.3%`–`100.0%` CPU, `0.0` voluntary context switches) computing `collatz_cpu_work()` in user space. Data is already sitting in the socket buffer or quickly read in non-blocking/hot-cache memory copies, so syscalls never stall on disk.
   - In `cpu-intensive-shm` and `cpu-intensive-unix-producer`, syscalls drop to `0.0/s` during the Collatz loops (`100%` user-space compute).

2. **`io-intensive` (disk-flush bound, `SYNC_INTERVAL = 1`):**
   - All three `io-intensive/*/consumer.c` files call `write()` followed immediately by `fsync(out_fd)` on **every single message**.
   - In [results/io-intensive-net-consumer.json](results/io-intensive-net-consumer.json), [results/io-intensive-shm-consumer.json](results/io-intensive-shm-consumer.json), and [results/io-intensive-unix-consumer.json](results/io-intensive-unix-consumer.json), syscalls split into three almost equal thirds (~150/s each):
     - **Fast calls (`33%–35%` in `<10 µs`, `31%–34%` in `<100 µs`):** `recvfrom`/`futex` (~5 µs) and buffered page-cache `write()` (~25 µs).
     - **Slow disk flushes (`32.1%–32.9%` in `1–10 ms`, `0.4%–1.1%` in `≥10 ms`):** `fsync()` forces dirty page-cache blocks and journal metadata out to persistent storage, blocking the thread (`981 ms/s` `off_cpu_blocked_ms`, `~282–304` voluntary switches/s, `1.2%–1.3%` CPU). Over ~66–71 s, `fsync` accounts for **65.5–70.5 s** of total syscall duration while `write` takes only ~0.25 s.
   - **Producer backpressure contrast:** in [results/io-intensive-net-producer.json](results/io-intensive-net-producer.json), the TCP send buffer absorbs all 10,000 27-byte updates (~270 KB) immediately so the producer exits inside 1 s, whereas in [results/io-intensive-unix-producer.json](results/io-intensive-unix-producer.json) the smaller `AF_UNIX` stream buffer fills and blocks `sendto` on the consumer's `fsync` pace (`66.5 s` in `sendto`, `0.5%` in `≥10 ms`, `99.1%` fast `<10 µs` sends before buffer fill).

---

## Bonus features

Each bonus feature implemented beyond the 6 core TODOs is documented below (what it does, how it was measured, real example output, and what it shows):

### Observer runtime & CLI (`D1.2`, `I1.2`)
- **What:** Launch mode (`-- CMD`), multi-PID monitoring (up to 16 PIDs), process-tree fork tracking (`sched_process_fork`), drift-free absolute `clock_nanosleep` intervals (`-i 10..60000`), `-d SEC`, `-o FILE`, `-v`/`-q`, and `target_exit` events with signal decoding.
- **How measured:** Unit tests on `observer/cli.c` (`tests/c/test_cli.c`) and root integration tests (`tests/integration/test_observer_runtime.py`) launching multi-process and signalled workloads.
- **Example output:**
  ```json
  {"v":1,"timestamp":1797070160,"ts_ms":1797070160938,"event":"observer_start","pid":94227,"targets":[94227],"interval_ms":300,"kernel":"7.0.0-48-generic"}
  {"v":1,"timestamp":1797070161,"ts_ms":1797070161074,"event":"target_exit","pid":94227,"exit_code":4}
  ```
- **What it shows:** Launch mode attaches before `exec`, capturing short-lived workloads like `market-data` from their very first syscall without missing startup activity.

### Per-syscall breakdown (`D2.1`)
- **What:** `syscalls_top` reports the top 8 syscalls per target per interval sorted by `total_us` (`{name, nr, count, errors, total_us, max_us}`) using a per-CPU `(tgid, nr)` hash map and an interval epoch counter for accurate per-interval `max_us`.
- **How measured:** Unit tests (`tests/c/test_syscall_top.c`), integration tests against `syscall-gen` (`tests/integration/test_syscall_top.py`), and all `results/*.json` runs.
- **Example output** (from [results/io-intensive-net-consumer.json](results/io-intensive-net-consumer.json)):
  ```json
  "syscalls_top":[{"name":"fsync","nr":74,"count":153,"errors":0,"total_us":989665,"max_us":15467},{"name":"write","nr":1,"count":154,"errors":0,"total_us":3584,"max_us":93},{"name":"recvfrom","nr":45,"count":153,"errors":0,"total_us":787,"max_us":17}]
  ```
- **What it shows:** Immediately isolates *which* syscall dominates time (`fsync`: 989.7 ms/s out of 1,000 ms vs. `write`: 3.6 ms/s), proving why `io-intensive` stalls even when CPU usage is 1.3%.

### Scheduler metrics (`D2.2`)
- **What:** Tracks `cpu_time_ms`, `cpu_percent`, `context_switches` (`voluntary_switches` + `involuntary_switches`), `runnable_delay_ms` + 5-bucket `runnable_delay_histogram_us`, `off_cpu_blocked_ms` / `off_cpu_runnable_ms`, `cpu_migrations`, and live `threads` via `tp_btf/sched_switch`, `sched_wakeup`, `sched_wakeup_new`, and `sched_migrate_task`.
- **How measured:** Pure state-machine unit tests (`tests/c/test_sched_math.c`), integration tests (`tests/integration/test_sched_metrics.py`), and `results/*.json`.
- **Example output** (from [results/feed-shm-consumer.json](results/feed-shm-consumer.json)):
  ```json
  "cpu_time_ms":30,"cpu_percent":0.9,"context_switches":1000,"voluntary_switches":1000,"involuntary_switches":0,"runnable_delay_ms":2.785,"off_cpu_blocked_ms":988.186,"off_cpu_runnable_ms":2.785,"cpu_migrations":6,"threads":1
  ```
- **What it shows:** Cleanly separates **blocking** (`voluntary_switches=1000`, `off_cpu_blocked_ms=988 ms` in `feed-shm`) from **CPU starvation** (`involuntary_switches`, high `runnable_delay_ms` when a noisy neighbor steals the core).

### Culprit attribution & ring-buffer `slow_wait` alerts (`D2.3`)
- **What:** Records the last 16 scheduled slices per CPU (`cpu_slices`) and overlaps each target runnable wait `[ws, now]` across those slices to attribute exact `wait_ms` to each interfering `{pid, comm, cpu}` in `wait_culprits`, plus emits real-time ring-buffer `slow_wait` events when a wait exceeds `--slow-wait-us`.
- **How measured:** Slice-overlap math unit tests (`tests/c/test_culprits.c`), root scenario integration tests (`tests/integration/test_culprits.py` via `tools/scenario.sh noisy-neighbor`), and kernel 7.0 EEVDF priority experiments (`nice 0` → 0.7 ms/s vs. `nice -20` → 206 ms/s).
- **Example output** (`tools/scenario.sh noisy-neighbor`, `md-net-consumer` on CPU 23):
  ```json
  {"v":1,"timestamp":1797073607,"ts_ms":1797073607375,"event":"slow_wait","pid":175317,"tid":175317,"cpu":23,"wait_us":3356,"culprit":{"pid":175324,"comm":"backup-job"}}
  ```
- **What it shows:** Proves not only *that* a trading consumer waited for the CPU, but *which specific process* (`backup-job`, pid 175324) held CPU 23 during the stall—even when a short wakeup from `feed-net-producer` happened last.

### Per-message latency & stale ratio (`D2.5`)
- **What:** Measures producer-to-consumer message latency (`msg: {count, p50_us, p99_us, max_us, stale_ratio}`) with zero application changes when `--msg-layout net|unix` is selected. On `sys_enter_recvfrom`/`sys_enter_read` the kernel stores `{buf, len}` per tid, and on `sys_exit` uses a bounded `bpf_loop()` (up to 8 complete packets per read) + `bpf_probe_read_user()` to read the producer's `CLOCK_MONOTONIC` `struct timespec` (at byte offset 11 of 27-byte `net` packets or offset 0 of 32-byte `unix` packets) and subtract it from `bpf_ktime_get_ns()`. Latencies are recorded in a 32-bucket log2 µs histogram per CPU alongside epoch-tracked `max_ns` and messages exceeding `--stale-us` (default `1000` µs).
- **How measured:** Pure unit tests (`tests/c/test_latency_math.c`) covering ns→µs rounding, log2 percentile interpolation, stale ratio math, and packet-offset loop bounds, plus root integration tests (`tests/integration/test_msg_latency.py`) attaching the observer to unmodified `md-net-consumer` and `md-unix-consumer` fed at `1000` msg/s by `feed-net-producer` and `feed-unix-producer`.
- **Why `shm` omits `msg`:** `market-data/shm` reads payloads directly from `mmap(MAP_SHARED)` pages without a per-message `recvfrom`/`read` syscall (only `futex` wait/wake), so `msg` is omitted rather than fabricated as `0`.
- **What it shows:** Directly correlates kernel CPU contention with application-level price staleness: in calm `net` and `unix` runs at `1000` msg/s, `p99_us < 1000` and `stale_ratio < 0.01`, whereas under CPU starvation (uncontended producer + 3 `nice -20` spinner threads on the consumer's core under kernel 7.0 EEVDF) `p99_us > 1000` and `stale_ratio > 0.1`, driving Pitwall's hourly cost estimate (`D3.3`).

### Page faults & RSS (`D2.4`)
- **What:** Reports `page_faults`, `minor_page_faults`, `major_page_faults`, and `rss_bytes` on every sample using `fexit/handle_mm_fault` (classifying `ret & VM_FAULT_MAJOR`, while filtering `VM_FAULT_*` error codes and non-major/post-retry `VM_FAULT_RETRY` / `FAULT_FLAG_TRIED` invocations to avoid double-counting major faults) and `tracepoint/kmem/rss_stat` (`curr == 1`, summing `MM_FILEPAGES + MM_ANONPAGES + MM_SHMEMPAGES` and excluding `MM_SWAPENTS`).
- **Why initial RSS is seeded via `iter/task` instead of `/proc`:** `kmem/rss_stat` only fires when a process's RSS changes, so attaching to an already-running idle process would never trigger an event. To avoid reading `/proc` for metrics eBPF can collect, `observer` invokes a `SEC("iter/task")` BPF iterator via `bpf_iter_create()` once after attach/release (and when `EV_TARGET_NEW` follows a forked child) to read `task->mm->rss_stat[...].count * page_size` directly in kernel space.
- **How measured:** Root integration tests (`tests/integration/test_memory_metrics.py`) running `syscall-gen --kind touch --rate 5000` (minor faults ≈ `5000/s ±10%`, major ≈ `0`), steady `mmap` touching with `MADV_NOHUGEPAGE` (RSS growth ≈ `5000 × 4096 B/s ±15%`), uncached disk-backed `mmap` on `/var/tmp` (`ext4`) after `echo 1 > /proc/sys/vm/drop_caches` (`major_page_faults > 0`), and an idle `sleep` process (`0` faults, `rss_bytes > 0` seeded and stable within `±1%`).
- **Example output** (from [results/cpu-intensive-net-consumer.json](results/cpu-intensive-net-consumer.json)):
  ```json
  "page_faults":0,"minor_page_faults":0,"major_page_faults":0,"rss_bytes":1617920
  ```
- **What it shows:** Separates normal startup demand paging from sustained allocation churn and disk-backed major-fault stalls for Pitwall's `page_fault_storm` detector (`D3.2`), while proving steady-state RSS (~1.62 MiB for `cpuint-net-consumer`) without touching `/proc`.

### Paced feed producers, scenario kit & plots (`I1.3`, `I2.1`, `I5.1`)
- **What:** Paced `feed/` producers (`net`, `unix`, `shm`) speaking the unmodified `market-data` wire formats; `tools/scenario.sh` (`calm`, `noisy-neighbor`, `io-storm`, `mem-pressure`) pinning consumer and noise to one core for deterministic reproduction; and `tools/plot_results.py` generating Okabe-Ito colorblind-safe SVGs in `docs/img/`.
- **How measured:** Automated unit tests (`test_feed.py`, `test_scenario.py`, `test_plots.py`) and the 24 JSONL runs in `results/`.
- **What it shows:** Makes microsecond-level feed stalls reproducible on multi-core hosts and visualizes them directly in `REPORT.md`.

![Feed Scenario: msg p99 and Runnable Delay Over Time](docs/img/feed-scenario-latency.svg)

### Pitwall product, agent skill & one-command live demo (`I3.1`–`I5.3`, `D3.1`–`D4.2`)
- **What:** End-to-end closed loop on top of the C1 observer stream: robust median/MAD baseline learner (`D3.1`), 8 kernel pattern detectors (`I3.2` + `D3.2`), business cost & delay impact model (`D3.3`), safe reversible remediation (`D4.1`: `pin_cpu`, `renice`, `cap_cpu`), before/after verification loop with auto-undo (`D4.2`), calm audience-tailored narrator (`I4.1`), terminal cards + `ntfy` watch/phone push with Fix buttons (`I4.2`), projector status page (`I4.3`, [docs/img/status-page.png](docs/img/status-page.png)), agent skill (`I5.2`, `pitwall diagnose --json`), and one-command stage demo (`I5.3`, `tools/demo.sh`).
- **How measured:** Over 200 Python unit tests across deterministic fixture streams (`tests/fixtures/samples/`), plus two full live rehearsals of `sudo tools/demo.sh --auto` on this host:
  - Rehearsal #1: `backup-job` (`nice -20`) started at 20 s → detected `Your price feed is 266 ms behind` (`22%` stale) → auto-applied `pin_cpu` (CPU 15 → CPU 14) → verified `Fixed. Latency is back to normal` (`CPU wait 231 ms -> 0.79 ms`, **294× faster**, verdict `improved`).
  - Rehearsal #2: `Your price feed is 248 ms behind` (`21%` stale) → `pin_cpu` (CPU 15 → CPU 14) → `CPU wait 217 ms -> 0.81 ms` (**268× faster**, verdict `improved`).
- **What it shows:** Converts raw kernel counters into plain-language verdicts with culprit attribution, reversible one-tap remediation, and kernel-measured before/after proof.

---

## Design & Thought Process

When approaching the assignment, we noticed two practical gaps in raw syscall-counter tooling and designed the system around solving both cleanly:

1. **Separating pure logic from kernel plumbing for testability.** Kernel BPF programs and `libbpf` attach paths require root and depend on host load, which makes debugging math bugs slow. We therefore kept `observer.bpf.c` and `main.c` thin and extracted all bucketing, interval deltas, per-CPU summation, syscall ranking, scheduler state-machine transitions, slice-overlap culprit attribution, log2 latency percentiles, and JSON formatting into pure C headers/sources (`//observer:stats`, `//observer:cli`) tested without root via Bazel `cc_test` targets, backed by root integration tests driven by a deterministic synthetic workload generator (`tests/fixtures/gen/syscall-gen.c`).
2. **Choosing the right BPF map and hook for every metric.**
   - **Per-CPU hash maps (`BPF_MAP_TYPE_PERCPU_HASH`)** for additive counters (`stats`, `syscall_nrs`, `sched`, `culprits`, `msg_stats_map`, `mem_faults`) eliminate cross-core lock contention and cache-line bouncing; user space sums across `libbpf_num_possible_cpus()` once per interval.
   - **Global hash (`syscall_start`) keyed by `pid_tgid`** rather than per-CPU, because a thread can enter a blocking syscall (`recvfrom`, `fsync`, `futex`) on CPU A and wake up on CPU B.
   - **LRU hash (`sched_threads`, `msg_reads`)** prevents unbounded memory growth if a thread exits abnormally.
   - **Per-CPU array (`cpu_slices`, 16-slot ring)** avoids hash overhead on the system-wide `tp_btf/sched_switch` hot path. Overlapping a target's runnable wait `[ws, now]` across the last 16 slices via `bpf_loop()` attributes exact wait milliseconds to each interfering process instead of naively blaming whichever task ran last.
   - **Epoch-tracked `max_ns`** solves resetting non-additive maximums per interval without racing on clearing the map from user space.
   - **`SEC("iter/task")` instead of `/proc`** respects the strict "no `/proc` for metrics eBPF can collect" rule even when attaching to an idle process whose RSS never changes.
   - **`fexit/handle_mm_fault` retry filtering** prevents major faults (which return `VM_FAULT_MAJOR | VM_FAULT_RETRY` and then re-enter with `FAULT_FLAG_TRIED`) from double-counting a phantom minor fault.
   - **Reading `culprits` before `sched` in `main.c`** prevents interval skew where a long wait finishes between map reads and makes `sum(wait_culprits)` briefly exceed `runnable_delay_ms`.
3. **Making short-lived and multi-core problems observable without modifying the given workloads.**
   - Unpaced `market-data` finishes 10,000 updates in tens of milliseconds, producing zero 1-second samples under `run.sh`. We added launch mode (`-- CMD`, sync-piped before `exec`) to catch processes from their very first syscall, plus paced `feed/` producers speaking the exact wire formats of the unmodified `market-data` consumers.
   - On Linux 7.0's **EEVDF** scheduler, a sleeping feed consumer wins the CPU back on wakeup from a `nice 0` spinner (`0.7 ms/s` wait). Measuring `nice 0` → `nice -10` → `SCHED_RR` → `nice -20` (`206–231 ms/s`) showed us both how EEVDF prioritizes latency-sensitive sleepers and why a misconfigured high-priority background job (`nice -20`) causes realistic multi-ms price staleness.
4. **Closing the loop with Pitwall instead of stopping at a dashboard.** Rather than outputting raw JSON or building another chart dashboard, we built a contract-driven Python (stdlib-only) pipeline (`C1 → C2 → C3 → C4`) using robust statistics (median + MAD + outlier-gated EWMA) + explicit OS-knowledge detectors + reversible guardrailed fixes + 10 s before/after auto-undo verification.

---

## How We Used LLMs & Our Train of Thought

We used coding LLMs (**Claude Code** and **Gemini / Antigravity**) throughout the hackathon as **disciplined pair-programmers inside a strict, human-verified engineering workflow**, not as autonomous black boxes:

1. **Architecture and contracts first (human-led, LLM-assisted).** Before generating any code, we wrote a shared plan (`docs/PLAN.md`), strict JSON contracts between components (`docs/CONTRACTS.md`, C1–C4), file ownership boundaries between the two teammates (David on kernel/observer + core brain/fixer, Ioan on tooling/scenarios + narrator/channels/web/demo), and a task board (`tasks/*.md`) synchronized over git via `tools/agent-sync.sh`. This prevented the two agents from stepping on each other or drifting on field names and units.
2. **Test-first locking to prevent hallucinated passes.** Every task followed a mandatory `test-first` loop: write unit/integration tests from the spec first, verify they fail (red), commit and lock the test SHA (`tools/agent-sync.sh lock-tests`), and only then implement until tests pass. `tools/agent-sync.sh finish` refuses to mark a task done if locked tests were weakened without an explicit written reason.
3. **Never trusting LLM assumptions about kernel internals — verify on the real kernel.** Several times during development, LLM-generated assumptions were disproved by our own root integration tests and live kernel runs, and we fixed the design from measurements:
   - *EEVDF scheduling on Linux 7.0:* we initially assumed a normal-priority (`nice 0`) CPU spinner pinned to the consumer's core would starve `md-net-consumer`; live measurement showed only `0.7 ms/s` wait under EEVDF, which led us to measure `nice -20` (`206 ms/s`) and isolate producer affinity.
   - *16-slice culprit history truncation:* our first live rehearsal of `sudo tools/demo.sh --auto` with 3 `nice -20` spinner threads starved the consumer for ~200 ms per wait, overflowing the 16-slice BPF ring so `wait_culprits` captured <50% of `runnable_delay_ms` and dropped to `advice_only` (no Fix button). That live observation directly prompted our `cpu_contention.py` truncation fallback and 1-thread `nice -20` demo default, which immediately yielded clean `294×` and `268×` verified fixes.
   - *Major-fault retry double counting & RSS seeding:* root integration tests against `drop_caches` and idle `sleep` processes caught retry double-counting in `handle_mm_fault` and motivated the `SEC("iter/task")` RSS seeder instead of falling back to `/proc`.
   - *Map read ordering (`culprits` before `sched`):* live interval checks revealed skew when reading `sched` before deleting `culprits`, fixed in `observer/main.c`.
4. **Strict separation of LLM from Pitwall's runtime brain.** Inside Pitwall itself, we deliberately kept **no LLM on the detection or decision path** — detection is 100% deterministic robust statistics + kernel rules, and the optional Claude narrator (`pitwall/narrator/claude.py`) only rephrases already-computed findings behind a safety validator that rejects invented numbers, unknown process names, or kernel jargon, falling back seamlessly to offline templates.

---

## Observer overhead (`D5.1`)

Measured on this host by running `bazel-bin/feed/feed-net-producer --rate 20000 --duration 3 --file market-data/updates__10k.txt --loop` against unmodified `bazel-bin/market-data/md-net-consumer` via `sudo python3 tools/measure_overhead.py --rate 20000 --duration 3` (60,000 messages over 3 s):

| tracer | wall (s) | consumer + tracer CPU (ms) | CPU % | throughput | measured `recvfrom` time |
| --- | --- | --- | --- | --- | --- |
| none (baseline) | 3.002 | 255.9 | 8.52% | 59999 msgs (20000/s) | not traced |
| `observer` (eBPF, `-i 1000`) | 3.165 | 343.7 | 10.86% | 60000 msgs (20000/s) | 48.8 µs/call (60005 calls) |
| `bpftrace` (eBPF, `-c`) | 3.694 | 529.2 | 14.33% | 59999 msgs (20000/s) | – |
| `strace -c` (ptrace) | 3.005 | 1342.1 | 44.66% | 59999 msgs (20000/s) | 6 µs/call (60000 calls) |

**What the overhead measurement shows:**
- **CPU cost:** `observer` adds only **+87.8 ms** total CPU (`8.52%` → `10.86%`, **1.34×** baseline) across 60,000 syscalls, vs. `bpftrace` at `529.2 ms` (`14.33%`, including LLVM/BTF startup compilation of ~0.69 s wall time) and `strace -c` at **1,342.1 ms (`44.66%`, 5.24× baseline)**.
- **Why `observer` beats `strace`:** `strace` uses `ptrace(PTRACE_SYSCALL)`, forcing two user/kernel/tracer context switches on every syscall (`60,000` `recvfrom` calls = `120,000` ptrace stops). `observer` and `bpftrace` stay in kernel eBPF per-CPU maps and only cross to user space once per 1,000 ms interval (`observer` pre-compiled with CO-RE/libbpf so startup takes ~0.16 s vs. `bpftrace`'s ~0.69 s).
- **Throughput:** At 20,000 msg/s all four modes kept pace with the producer (`~20,000/s`), though `strace` already consumed nearly half of a CPU core (`44.66%`). Note that `strace -c` reports `6 µs/call` for in-kernel `recvfrom` excluding its own ptrace stop overhead, whereas `observer` measures full `sys_enter`→`sys_exit` duration (`48.8 µs/call`, which includes waiting up to one 50 µs pacing period when `recvfrom` arrives ahead of the producer). Because unmodified `md-net-consumer` does not log per-message latency (and overhead was measured without `--msg-layout`), the table reports `recvfrom` syscall time alongside consumer+tracer CPU and throughput (`bpftrace` did not emit a parseable `recvfrom` average under `-q -o`).

---

## How to reproduce

Preserved submission artefacts live in `submitted-results/` (never modified by `./run.sh` or `./compile-and-run.sh`).

```bash
# Quick one-command compile, test, and run into run-output/ (preserves results/ & submitted-results/)
sudo ./compile-and-run.sh
# Or full live Pitwall noisy-neighbor + auto-fix demo:
sudo ./compile-and-run.sh --demo

# Manual step-by-step reproduction:
# 1. Build everything (observer, workloads, feed producers, syscall-gen)
bazel build //...

# 2. Collect results for all 9 given workload x IPC combinations (needs root)
sudo tools/run-all.sh both

# 3. Collect paced feed results across all 3 IPCs (with --msg-layout on net/unix, needs root)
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
