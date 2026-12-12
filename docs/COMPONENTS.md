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

## observer (D1.1, D1.2, D2.x): ✅ (stage 1 done: core + runtime; stage 2 done: `syscalls_top` (D2.1), scheduler metrics (D2.2), wait culprits + `slow_wait` (D2.3), page faults + RSS (D2.4), per-message latency + stale ratio (D2.5))
- **What:** eBPF tool that watches one or more processes (all their threads, and any processes they fork) and prints one JSON line per target per interval: how many syscalls each made, how many failed, and how long they took (5-bucket histogram).
- **Run:**
  ```
  bazel build //observer
  sudo bazel-bin/observer/observer [-i MS] [-d SEC] [-o FILE] [-v|-q] [--slow-wait-us N] [--msg-layout net|unix] [--stale-us N] PID [PID...]
  sudo bazel-bin/observer/observer [-i MS] [-d SEC] [-o FILE] [-v|-q] [--slow-wait-us N] [--msg-layout net|unix] [--stale-us N] -- CMD [ARGS...]
  ```
  | option | meaning |
  |---|---|
  | `-i MS` | interval, 10..60000 ms, default 1000. Absolute deadlines, so there's no drift; real lengths are in `interval_ms` |
  | `-d SEC` | stop after SEC seconds' worth of intervals (default: until every target exits) |
  | `-o FILE` | write JSON lines to FILE (owned by the sudo user), and nothing to stdout |
  | `-v` / `-q` | more (libbpf debug, followed children) / no diagnostics on stderr |
  | `PID...` | up to 16 running processes; one that doesn't exist → exit 3 before loading anything |
  | `-- CMD` | start CMD paused, attach, then let it exec, so even its first syscall is counted. Under sudo, CMD runs as the calling user (`SUDO_UID`/`SUDO_GID`), not as root. Without `-o`, CMD's stdout goes to stderr so stdout stays pure JSON. If CMD can't be executed → exit 3 |
  | `--slow-wait-us N` | a `slow_wait` line for each single wait for a CPU longer than N µs (default 1000; 0: never) |
  | `--msg-layout` | `net` (27-byte packet, `timespec` at offset 11) or `unix` (32-byte packet, `timespec` at offset 0); enables per-message latency (`msg`) on `recvfrom`/`read` (default: off) |
  | `--stale-us N` | latency threshold in µs above which a message counts toward `msg.stale_ratio` (default 1000) |

  Exit codes: 0 ok (targets exited, `-d` reached, or Ctrl-C/SIGTERM), 1 usage or output error, 2 BPF load/attach failure, 3 target not found.
- **Input:** pids (tgids), or a command.
- **Output:** contract C1. The first line is `observer_start`. After that, each interval gives one `sample` per live target, in target order, all with the same `ts_ms`. When a target ends, its last (possibly short) interval is still reported, then a `target_exit` line, and it never appears again. When the last target ends, the observer ends that interval early, prints the final lines and exits 0. Real output (`-i 300 -- sh -c 'dd … count=300000; exit 4'`):
  ```json
  {"v":1,"timestamp":1797070160,"ts_ms":1797070160938,"event":"observer_start","pid":94227,"targets":[94227],"interval_ms":300,"kernel":"7.0.0-48-generic"}
  {"v":1,"timestamp":1797070161,"ts_ms":1797070161074,"event":"sample","pid":94227,"interval_ms":136,"syscall_count":307,"syscall_errors":21,"unmatched_exits":1,"start_failures":0,"syscall_duration_histogram":[297,7,2,0,1]}
  {"v":1,"timestamp":1797070161,"ts_ms":1797070161074,"event":"sample","pid":94228,"interval_ms":136,"syscall_count":600207,"syscall_errors":10,"unmatched_exits":3,"start_failures":0,"syscall_duration_histogram":[600188,13,4,0,2]}
  {"v":1,"timestamp":1797070161,"ts_ms":1797070161074,"event":"target_exit","pid":94227,"exit_code":4}
  {"v":1,"timestamp":1797070161,"ts_ms":1797070161074,"event":"target_exit","pid":94228,"exit_code":0}
  ```
  - `syscall_count` is always the sum of the histogram. `syscall_errors` counts only completed syscalls that returned < 0.
  - Histogram buckets: <10 µs, <100 µs, <1 ms, <10 ms, ≥10 ms.
  - `syscalls_top` (D2.1), always present on samples: up to 8 syscalls of this interval, sorted by `total_us` (ties: higher count, then lower nr), each `{name, nr, count, errors, total_us, max_us}`. An interval with no syscalls gives `[]`. `max_us` is the single longest call this interval, and is never more than `total_us`. Names come from the x86_64 table (`sys_<nr>` if unknown). Real line (`syscall-gen --kind fsync --rate 50`, /tmp on tmpfs, so fsync is cheap):
    ```json
    {"v":1,"timestamp":1797070972,"ts_ms":1797070972095,"event":"sample","pid":113376,"interval_ms":1001,"syscall_count":150,"syscall_errors":0,"unmatched_exits":0,"start_failures":0,"syscall_duration_histogram":[50,50,0,0,50],"syscalls_top":[{"name":"clock_nanosleep","nr":230,"count":50,"errors":0,"total_us":997858,"max_us":20870},{"name":"write","nr":1,"count":50,"errors":0,"total_us":1328,"max_us":80},{"name":"fsync","nr":74,"count":50,"errors":0,"total_us":75,"max_us":2}]}
    ```
  - Scheduler fields (D2.2), always present on samples: `cpu_time_ms` (cumulative since attach), `cpu_percent` (this interval; > 100 with several busy threads), `context_switches` = `voluntary_switches` (the thread blocked: sleep, I/O, lock) + `involuntary_switches` (taken off the CPU while it still wanted to run), `runnable_delay_ms` (time ready to run but waiting for a CPU) with `runnable_delay_histogram_us` (one count per wait, same 5 buckets as syscalls), `off_cpu_blocked_ms` / `off_cpu_runnable_ms` (off-CPU time split by why; `off_cpu_runnable_ms` equals `runnable_delay_ms`), `cpu_migrations` (moves to another CPU, including at wakeup) and `threads` (live threads; absent until a thread of the target has been scheduled once since attach). ms values have µs precision. Real line (`syscall-gen --kind sleep --rate 100`, which blocks twice per op):
    ```json
    {"v":1,"timestamp":1797072176,"ts_ms":1797072176076,"event":"sample","pid":141319,"interval_ms":999,"syscall_count":200,"syscall_errors":0,"unmatched_exits":0,"start_failures":0,"syscall_duration_histogram":[0,0,0,200,0],"syscalls_top":[{"name":"clock_nanosleep","nr":230,"count":200,"errors":0,"total_us":998864,"max_us":9531}],"cpu_time_ms":10,"cpu_percent":0.3,"context_switches":202,"voluntary_switches":200,"involuntary_switches":2,"runnable_delay_ms":1.53,"runnable_delay_histogram_us":[139,63,0,0,0],"off_cpu_blocked_ms":995.531,"off_cpu_runnable_ms":1.53,"cpu_migrations":4,"threads":1}
    ```
    Two CPU-bound programs pinned to one CPU show `cpu_percent` ≈ 50 and `runnable_delay_ms` ≈ 500 per second each: the noisy-neighbour signature.
  - `wait_culprits` (D2.3), always present on samples: who held the CPU while the target's threads were waiting for it, this interval. Up to 5 processes, sorted by `wait_ms` (ties: lower pid), each `{pid, comm, cpu, wait_ms}`: `pid` is the culprit's process (tgid), `comm` the name of its thread that ran, `cpu` the CPU where it took the most of our wait. `pid` equal to the target's own pid means its own threads (self-contention: more busy threads than CPUs). `[]` when nobody stood in the way. The sum is at most `runnable_delay_ms`: waits on an idle CPU (wakeup latency) and parts older than the history (below) are not charged. Real line (`tools/scenario.sh noisy-neighbor`, `md-net-consumer` watched, the second the CPU hog `backup-job` started on its CPU; `...` = fields cut here):
    ```json
    {"v":1,"timestamp":1797073607,"ts_ms":1797073607481,"event":"sample","pid":175317,"interval_ms":999,...,"runnable_delay_ms":4.477,"runnable_delay_histogram_us":[998,0,0,1,0],...,"wait_culprits":[{"pid":175324,"comm":"backup-job","cpu":23,"wait_ms":3.355},{"pid":175313,"comm":"feed-net-produc","cpu":23,"wait_ms":1.119},{"pid":149571,"comm":"Bun Pool 8","cpu":23,"wait_ms":0.003}]}
    ```
  - `slow_wait` (D2.3), a separate line as it happens (ring buffer): one thread of a target waited for a CPU longer than `--slow-wait-us`. `culprit` is the process that held the CPU longest during that wait. Waits with no culprit (idle CPU only) give no line.
    ```json
    {"v":1,"timestamp":1797073607,"ts_ms":1797073607375,"event":"slow_wait","pid":175317,"tid":175317,"cpu":23,"wait_us":3356,"culprit":{"pid":175324,"comm":"backup-job"}}
    ```
  - `msg` (D2.5), present on samples only when `--msg-layout net|unix` is given (absent otherwise, including `shm`): `{count, p50_us, p99_us, max_us, stale_ratio}`, measuring `CLOCK_MONOTONIC` producer timestamp → consumer `recvfrom`/`read` completion latency. `p50_us` and `p99_us` come from a 32-bucket log2 µs histogram; `stale_ratio` is the fraction of messages with latency `> --stale-us` (0.0 when `count == 0`).
  - Memory fields (D2.4), on samples: `page_faults` (`= minor_page_faults + major_page_faults`), `minor_page_faults`, `major_page_faults` (this interval), and `rss_bytes` (sum of `MM_FILEPAGES + MM_ANONPAGES + MM_SHMEMPAGES` in bytes, excluding `MM_SWAPENTS`; absent until seeded or updated).
  - `target_exit`: `exit_code` is the exit status. If the target was killed by a signal, `exit_code` is 128 + signal and an extra `signal` key is added. The key is absent when the code is unknown (a pid that vanished without an exit event).
  - Followed children (forked by a target) get their own `sample` and `target_exit` lines under their own pid. They aren't listed in `observer_start.targets`.
- **How it counts:** BPF maps: `targets` (tgid → 1, filled by user space and by `sched_process_fork`), `syscall_start` (per-thread entry time), `stats` (per-CPU hash keyed by tgid) and a ring buffer `events` (target new / target exit). `raw_syscalls/sys_enter` stores the entry time. `sys_exit` buckets the duration and deletes the entry. `tp_btf/sched_process_exit` deletes a thread's pending entry; when the process's last thread exits (`signal->live == 0`), it sends a target-exit event. `sys_exit` also updates `syscall_nrs` (per-CPU hash, key `{tgid, nr}`, value count/errors/total_ns/max_ns, 16384 entries). The longest call is tagged with an interval number (`epoch`, a global that user space bumps each round), so each interval reports its own longest call. Scheduler (D2.2): `tp_btf/sched_switch`, `sched_wakeup`, `sched_wakeup_new` and `sched_migrate_task` (filtered by `task->tgid`) drive a per-thread state machine (`sched_threads`, LRU hash tid → state, 16384 entries; `sched_account()` in `sched_account.h`, shared with the unit tests) whose results are added to `sched` (per-CPU hash keyed by tgid, `struct sched_stats`). Switched out while still runnable = involuntary, otherwise voluntary; a wait ends at switch-in. Each round, user space also walks `sched_threads` and adds the slice each thread is running right now, so a thread that never leaves its CPU still shows its CPU time. `threads` is `task->signal->nr_threads`, snapshotted at each switch. Wait culprits (D2.3): on every `sched_switch` (any process, not just targets) the CPU's slice history `cpu_slices` (per-CPU array, last 16 slices: process, comm, start, end) gets the outgoing task's slice. When a target thread gets the CPU after a runnable wait `[ws, now]`, the wait is split over the slices it overlaps and each slice's process is charged its overlap in `culprits` (per-CPU hash, key `{target tgid, culprit tgid}`, value wait_ns/waits/comm, 4096 entries; `culprit_split()` in `culprit_account.h`, shared with the unit tests). So the task that ran *last* isn't blamed for the whole wait: if backup-job ran 3 ms and the feed producer 10 µs just before our thread got the CPU, backup-job gets 3 ms and the producer 10 µs. User space reads and deletes every `culprits` key each round (`bpf_map__lookup_and_delete_elem`), so the map only holds the current interval. A wait over the threshold also sends a `slow_wait` event (global `slow_wait_ns`, set after load). Per-message latency (D2.5): when `--msg-layout` is set (`net` or `unix`; disabled via `bpf_program__set_autoload(..., false)` otherwise), `tracepoint/syscalls/sys_enter_recvfrom` and `sys_enter_read` record `{buf, len}` per tid in `msg_reads` (LRU hash, 16384 entries). On `sys_exit_recvfrom`/`sys_exit_read`, if `ret` covers at least one complete packet, `bpf_loop()` reads up to 8 complete packets per read via `bpf_probe_read_user()`, validates the `CLOCK_MONOTONIC` `struct timespec` with `msg_timespec_latency()`, counts messages/stale messages and updates a 32-bucket log2 µs histogram + epoch-tracked `max_ns` in `msg_stats_map` (per-CPU hash keyed by tgid). Memory & page faults (D2.4): `fexit/handle_mm_fault` skips fault errors and non-major/post-retry calls (`VM_FAULT_RETRY` / `FAULT_FLAG_TRIED` without `VM_FAULT_MAJOR`) and increments `minor_faults` or `major_faults` (`ret & VM_FAULT_MAJOR`) in `mem_faults` (per-CPU hash keyed by tgid). `tracepoint/kmem/rss_stat` (`curr == 1`) updates `rss_map` (tgid → `struct rss_stats`) for `MM_FILEPAGES`, `MM_ANONPAGES`, `MM_SHMEMPAGES`. Because `rss_stat` only fires on change, `SEC("iter/task")` (`seed_rss`, triggered via `bpf_iter_create` after attach/release and on `EV_TARGET_NEW`) seeds initial `mm->rss_stat[...].count * obs_page_size` purely inside eBPF without reading `/proc`. User space polls the ring buffer until each deadline (`ring_buffer__poll`). As a fallback for pids that vanish without an event, it checks `kill(pid, 0)`, or `waitpid` for the launched child. No `/proc`.
- **Pure logic (reusable, no libbpf):** `//observer:stats`. `buckets.h` has `duration_bucket(ns)`, shared with BPF. `stats.h` has `stats_add/sub/sum_percpu`, `stats_syscall_count`, `format_sample`, `format_observer_start`, `format_target_exit`, `format_sample_top`, `format_sample_full`, `format_sample_all`, `format_sample_msg` and `format_sample_mem`. `syscall_top.h` has `sc_sum_percpu`, `sc_interval` (delta), `sc_top` (sort + top N) and `syscall_name(nr)`. `sched_account.h` (BPF + user space) has `sched_account(state, event, now, delta)` and `sched_inflight_ns`; `sched.h` has `sched_sum_percpu`, `sched_interval`, `sched_cpu_percent` and `sched_append_json`; `stats.h` also exports `json_append_str`. `culprit_account.h` (BPF + user space) has `culprit_record` (add a slice), `culprit_split` (wait → charges), `culprit_biggest` and `culprit_copy_comm`; `culprits.h` has `culprit_add` / `culprit_add_percpu` (merge by pid across CPUs and reads), `culprit_top`, `culprit_append_json` and `format_slow_wait`. `msg_account.h` (BPF + user space) has `msg_ns_to_us`, `msg_log2_bucket`, `msg_packet_count`, `msg_packet_ts_offset` and `msg_timespec_latency`; `msg_latency.h` has `msg_sum_percpu`, `msg_hist_percentile`, `msg_stale_ratio`, `msg_interval` and `msg_append_json`. `mem.h` has `mem_sum_percpu`, `mem_rss_bytes`, `mem_interval` and `mem_append_json`. `syscall_names.h` is generated by `tools/gen_syscall_names.sh` from `asm/unistd_64.h` and committed. All of them return the length or `-ENOSPC` and never cut a line silently.
- **Limits:**
  - `unmatched_exits` is usually not 0 in a target's first sample. A syscall already running at attach ends without a recorded start. A new child's first exit is its return from `fork`, which the parent entered. Steady-state samples show 0.
  - At most 1024 watched processes at once, and 16384 threads in a syscall at once (beyond that, `start_failures` counts the losses).
  - With `-d`, a launched CMD keeps running after the observer exits.
  - No `thread_start`/`thread_exit` lines yet.
  - `syscalls_top`: x86_64 names only. Syscall numbers ≥ 512 are counted in `syscall_count` but not broken down. Losses when the 16384-entry map is full are counted in the BPF global `syscall_nrs_dropped`, not reported in JSON yet. A call ending at the very edge of an interval can have its max reported one interval late (that's why it's capped at `total_us`).
  - Scheduler: a wait or a sleep is counted when it ends (at switch-in), so a thread blocked for 10 s adds 10 s to `off_cpu_blocked_ms` in one interval. A thread already running at attach starts counting from its first switch. A slice that ends while user space is reading is counted one interval late. More than 16384 watched threads: the oldest states are dropped (LRU), and their next wait isn't counted.
  - Wait culprits: the history keeps 16 slices per CPU; the part of a wait older than that is not charged (with one CPU hog and a 1 kHz producer, 16 slices cover about 8 ms). A thread that migrated while waiting is charged with the history of the CPU it finally ran on. The idle task is never a culprit. A charge the kernel adds between user space's read and delete of a key is lost. Losses when the 4096-entry map is full go to the BPF global `culprits_dropped` (not in JSON). `slow_wait` lines aren't rate-limited: a badly starved target can send hundreds per second.
  - Per-message latency: `shm` has no per-message syscall, so `msg` is omitted for `shm` (use `--msg-layout` only on `net` or `unix`). Processes at most 8 complete packets per `recvfrom`/`read` call; rejects bogus timestamps (`{0,0}`, negative, `tv_nsec >= 1e9`, future, or `> 60 s` old) so unrelated `read()` calls (e.g. `ld.so`) do not pollute `msg`. `p50_us` and `p99_us` are interpolated from log2 buckets.
  - Memory & page faults: `mm->rss_stat` uses kernel `percpu_counter` batching, so `rss_bytes` can lag live allocations by up to one per-CPU batch (~32–64 pages); `MM_SWAPENTS` is excluded; `fexit/handle_mm_fault` skips `VM_FAULT_*` errors and retry-only completions so major faults are not double-counted.
  - Kernel 7.0 (EEVDF) note: a nice-0 CPU hog barely delays a program that mostly sleeps (it wins the CPU back at every wakeup), so `noisy-neighbor` as is shows ~0.8 ms/s of wait, charged to the feed producer. Measured consumer wait next to the hog: nice 0 → 0.7 ms/s, nice -10 → 0.8, SCHED_RR → 0.9 (the kernel's fair server reserves CPU for normal tasks), nice -20 → 206 ms/s. Even at `nice -20`, a single spinner becomes ineligible after one slice (~250–766 µs) so a sleeping consumer runs promptly; multi-threaded `nice -20` spinners (e.g. 3 threads) with an uncontended producer sustain multi-ms stalls (`p99_us > 1000`, `stale_ratio > 0.1`). `test_culprits.py` renices the hog to -20 and `test_msg_latency.py` uses 3 `nice -20` spinner threads with the producer on another core.
- **Tests:** `tools/test.sh tests/c/test_stats.c tests/c/test_events.c tests/c/test_syscall_top.c tests/c/test_sched_math.c tests/c/test_culprits.c tests/c/test_latency_math.c` (no root); `sudo tools/test.sh --integration tests/integration/test_syscall_counts.py tests/integration/test_observer_runtime.py tests/integration/test_syscall_top.py tests/integration/test_sched_metrics.py tests/integration/test_culprits.py tests/integration/test_msg_latency.py tests/integration/test_memory_metrics.py` (the syscall-gen parts skip if it isn't built; test_culprits and test_msg_latency use `tools/scenario.sh`).

## observer CLI parser (I1.2): ✅
- **What:** Pure C command-line argument parser (`//observer:cli`, `observer/cli.h`, `observer/cli.c`) implementing contract C5 with no libbpf dependency or global state.
- **API:** `int observer_parse_args(int argc, char **argv, struct observer_opts *o, char *err, size_t errlen);` — returns `0` on success, `-1` on error with a NUL-terminated diagnostic in `err`.
- **Input:** `argc`/`argv` supporting `-i MS` (10..60000, default 1000), `-d SEC` (default 0), `-o FILE` (default NULL/stdout), `-v` / `-q` (mutually exclusive), `--slow-wait-us N` (default 1000), `--msg-layout net|unix`, `--stale-us N` (default 1000), and either `1..16` positive PIDs or `-- CMD [ARGS...]`.
- **Output:** Populates `struct observer_opts` (`cmd_argv` points directly into `argv` after `--`, leaving target flags untouched).
- **Limits:** Maximum 16 PIDs; PIDs and `-- CMD` cannot be combined. Used by `observer/main.c` since D1.2.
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

## feed producers (I1.3): ✅
- **What:** Paced market-data producers (`//feed:feed-net-producer`, `//feed:feed-unix-producer`, `//feed:feed-shm-producer`) replaying `SYMBOL PRICE` update files at a steady rate using the exact wire formats of `market-data/{net-sock,unix-sock,shm}` (unmodified consumers work directly against them).
- **Run:** `bazel build //feed/... && bazel-bin/feed/feed-<ipc>-producer [--rate N] [--duration SEC] [--file PATH] [--loop]`
- **Input:** `--rate` (default 1000/s), `--duration` (default 30s), `--file` or `$FEED_DATA` (e.g. `market-data/updates__10k.txt`), `--loop` (wrap at EOF). Stamps `CLOCK_MONOTONIC` right before each send.
- **Output:** One JSON line on stdout at exit:
  ```json
  {"sent":4000,"seconds":2.000,"rate":2000.00}
  ```
- **Limits:** `net` binds `127.0.0.1:12026`, `unix` binds `/tmp/producer_consumer.sock`, `shm` uses `/shm-object-name` (`BUFFER_LIMIT=100`); one consumer connection per run; wire struct layouts are guarded by `_Static_assert` in `feed/wire.h` instead of including `market-data/` headers (since `market-data/BUILD.bazel` does not export headers).
- **Tests:** `tools/test.sh tests/py/test_feed.py` (no root).

## contracts & fixtures (I1.4): ✅
- **What:** Stdlib-only validators for contracts C1–C4 (`pitwall/contracts.py`) and a deterministic generator (`tests/fixtures/make_samples.py`) producing realistic C1 observer JSONL streams in `tests/fixtures/samples/`.
- **Run:**
  - `python3 tests/fixtures/make_samples.py [--out DIR]` (regenerates all 7 `.jsonl` fixture streams deterministically)
  - In Python: `from pitwall.contracts import validate_observer_line, validate_finding, validate_message, validate_action`
- **Input:** Parsed JSON dict for C1–C4; each validator returns `list[str]` (empty list = valid). Unknown extra fields are accepted; `None` / absent optional fields are allowed.
- **Output:** `tests/fixtures/samples/{calm,noisy-neighbor,syscall-storm,fsync-storm,page-fault-storm,migration-jitter,startup-faults}.jsonl` (`pid: 4242`, culprit `pid: 4411, comm: "backup-job"`, `interval_ms: 1000`).
- **Limits:** `validate_observer_line` validates structure and types per C1 without checking temporal ordering across lines.
- **Tests:** `tools/test.sh tests/py/test_contracts.py tests/py/test_fixture_files.py` (no root).

## scenarios (I2.1): ✅
- **What:** Scenario runner (`tools/scenario.sh`) starting a paced feed producer + unmodified `market-data` consumer pinned to the same CPU, plus an optional `syscall-gen` noise maker (`noisy-neighbor`, `io-storm`, `mem-pressure`) after `--noise-at` seconds, with full process cleanup on exit or SIGINT/SIGTERM.
- **Run:** `tools/scenario.sh <calm|noisy-neighbor|io-storm|mem-pressure> [--duration SEC] [--cpu N] [--ipc net|unix|shm] [--noise-at SEC] [--rate N] [--threads N]`
- **Input:** Defaults: `--duration 30`, `--cpu` = last online CPU, `--ipc net`, `--noise-at 15`, `--rate 1000`, `--threads 1` (`--threads` applies to `noisy-neighbor` `backup-job`).
- **Output:** Line-buffered JSON on stdout (first immediately, second when noise starts):
  ```json
  {"scenario":"noisy-neighbor","consumer":410296,"producer":410273,"noise":null,"cpu":15}
  {"event":"noise_started","noise":410356,"comm":"backup-job","cpu":15}
  ```
- **Limits:** Single active scenario per host for `net` (127.0.0.1:12026), `unix` (`/tmp/producer_consumer.sock`), or `shm` (`/shm-object-name`).
- **Tests:** `tools/test.sh tests/py/test_scenario.py` (no root).

## results & report tables (I2.2): ✅
- **What:** Summarizer (`tools/summarize_results.py`), feed observer runner (`tools/run-feed.sh`), collected `results/*.json` (all 18 given runs + 6 paced `feed` runs), and populated `REPORT.md` data tables ready for D5.1 explanations and I5.1 plots.
- **Run:**
  - `python3 tools/summarize_results.py results/*.json` (prints markdown per-file and per-workload IPC comparison tables; ignores partial samples `interval_ms < 900` and non-sample events; prints `"–"` for absent optional fields).
  - `sudo tools/run-feed.sh <shm|unix|net> [consumer|producer] [duration_s] [rate]` (runs both peers as `$SUDO_USER` and writes `results/feed-<ipc>-<role>.json`).
  - `sudo tools/collect-results.sh [--dry-run] [--only given|feed|scenario]` (david): recollects everything with the current observer in ~8 min: the 18 given runs via `run.sh`, the 6 feed runs (socket consumers now with `--msg-layout`, so `msg` is in the file), and one noisy-neighbor run (noise at 40 s, `backup-job` at nice −20, producer moved off the CPU, Pitwall `watch --stdin --auto-fix`) into `results/scenarios/noisy-neighbor-observer.json` + `noisy-neighbor-pitwall.txt` (Pitwall's cards). `--dry-run` prints the plan, no root.
  - `run.sh` now **launches** the observed program under the observer (`observer -o OUT -- CMD`) instead of attaching by PID after it started, so `market-data` (done in tens of ms) is captured from its first syscall; under sudo both peers run as the calling user. Extra observer options: `OBSERVER_ARGS="-i 100" ./run.sh …`.
  - Summarizer: a run with no full (≥ 900 ms) sample is summarized over its short samples instead of "no samples"; the samples cell reads e.g. `1 partial (43 ms)` and rates are over that time.
- **Tests:** `tools/test.sh tests/py/test_summarize_results.py tests/py/test_results_collection.py` (no root).

## pitwall engine (I3.1): ✅
- **What:** Stdlib-only Pitwall backbone (`pitwall/`): streaming C1 reader, typed data model, per-PID rolling window, detector plugin registry, cooldown/dedupe engine, terminal formatter, and CLI.
- **Module map:**
  - `pitwall/reader.py`: `iter_records(stream, stats=...)`, `read_file(path)`, `read_observer(cmd)` — tolerant JSONL reader (skips blank/invalid/truncated lines and increments `ReaderStats.skipped`).
  - `pitwall/model.py`: `Sample`, `Event`, `Evidence`, `Culprit`, `Fix`, `Impact`, `Finding` dataclasses + `get(obj, "msg.p99_us", default=None)` helper.
  - `pitwall/window.py`: `PidWindow(pid, maxlen=60)` (`.last(n)`) and `WindowStore`.
  - `pitwall/baseline.py`: `Baseline` protocol (`update`, `ready`, `get`, `score`) + `NullBaseline` stub (D3.1 implements the real learner).
  - `pitwall/detectors/__init__.py`: `@detector("kind")` decorator on `def detect(window, baseline, ctx) -> list[Finding]` + `discover()` auto-importer (rejects duplicate kinds).
  - `pitwall/engine.py`: `Engine` + `EngineContext(now=..., cooldown_s=60.0, threshold=3.0, window_size=60)` — updates window & baseline, runs detectors, applies `impact_fn`, enforces per-`(kind, pid)` cooldown (unless severity escalates).
  - `pitwall/output/terminal.py`: `format_finding(finding)` compact terminal card.
  - `pitwall/cli.py` + `pitwall/__main__.py`: `python3 -m pitwall diagnose FILE [--json] [--audience ...]`, `watch (--stdin | --pid PID | -- CMD...) [--json] [--duration N]`, plus `fix` and `demo` stub.
- **How to add a detector:** Create `pitwall/detectors/<name>.py` with `@detector("<kind>")` on `def detect(window, baseline, ctx) -> list[Finding]`. It is auto-discovered on `Engine()` startup.
- **Run:** `python3 -m pitwall diagnose tests/fixtures/samples/calm.jsonl --json`
- **Input / Output:** Reads C1 JSONL (`docs/CONTRACTS.md`); CLI wires `RobustBaseline` and `impact.make_impact_fn(impact.load_config())`, and outputs `{"status": "ok"|"degraded", "findings": [C2...], "messages": [C3...]}` (`--json`) or terminal cards. Exit code 2 on missing/unreadable file.
- **Limits:** `Engine()` defaults to `NullBaseline` and `identity_impact` when instantiated directly without arguments (CLI wires `RobustBaseline` + `impact_fn`); `watch` wires `LiveSession` (`--auto-fix`, `--web`, `--push` reply listener, `--interval-ms`, `--msg-layout`) and `demo` delegates to `pitwall/demo.py`.
- **Tests:** `tools/test.sh tests/py/test_engine_skeleton.py` (no root).

## baseline (D3.1): ✅
- **What:** `pitwall/baseline.py` `RobustBaseline` learns what "normal" looks like for each (pid, metric) and says how far a new value is from it. Implements the `Baseline` protocol (`update`, `ready`, `get`, `score`). Pure: no clock, no network; file I/O only in `save` / `from_file`.
- **Use:**
  ```python
  from pitwall.baseline import RobustBaseline
  b = RobustBaseline.from_file() or RobustBaseline()   # start warm if a saved baseline exists
  engine = Engine(baseline=b)                           # the engine calls b.update(sample) each sample
  b.ready(pid)                          # True after 30 samples of that pid (warmup_n)
  b.get(pid, "msg.p50_us")              # learned normal (the median), or None
  b.score(pid, "runnable_delay_ms", v)  # robust z-score, or None
  b.save()                              # ~/.cache/pitwall/baseline.json (or save(path))
  RobustBaseline.from_file(path, remap={old_pid: new_pid})  # a restarted target has a new pid
  ```
- **How to read a score:** score = (value − normal) / (1.4826 × MAD + floor). It's "how many normal wiggles away" the value is: about 1 = everyday noise, **3 = worth a look (the engine's `threshold`)**, 10+ = clearly broken. The sign says the direction (negative = lower than normal). `None` means not measured or not learned yet: never treat it as 0.
  Real example (noisy-neighbor fixture, during the problem): `runnable_delay_ms` 288 ms vs normal 0.45 → score 864; `msg.p99_us` 3106 vs 40 → 125; `cpu_percent` 12.0 vs 11.6 → 0.2 (CPU use didn't change: the process was waiting, not working).
- **How it learns:**
  - Warm-up: the first 30 values of a metric give the median and the MAD (median distance from the median). `ready(pid)` counts samples of the pid; a metric that shows up later (e.g. `msg`) has its own 30-value warm-up, and `get`/`score` stay `None` until then.
  - After warm-up the median follows slow drift: each value moves it 2% of the way (EWMA, α = 0.02), and the MAD follows the same way. A value with |score| ≥ 4 (`LEARN_MAX_Z`) is **not learned**, so a slowdown never becomes the new normal (tested: 60 s of a 20× spike moves the median < 5%; a +0.5%/sample drift over 500 samples still scores < 3).
  - Floor: the smallest change that matters, per metric. With a perfectly flat baseline (MAD 0), a change of one floor scores 1, three floors score 3.
- **Metrics** (`METRICS` table at the top of the file; `_per_s` = count per interval ÷ interval seconds):

  | metric | floor | | metric | floor |
  |---|---|---|---|---|
  | `runnable_delay_ms`, `off_cpu_runnable_ms` | 0.2 ms | | `context_switches_per_s`, `voluntary_switches_per_s` | 50/s |
  | `off_cpu_blocked_ms` | 5 ms | | `involuntary_switches_per_s` | 20/s |
  | `cpu_percent` | 2 % | | `cpu_migrations_per_s` | 5/s |
  | `syscall_count` (per interval), `syscalls_per_s` | 100 | | `page_faults_per_s`, `minor_page_faults_per_s` | 50/s |
  | `syscall_errors_per_s` | 5/s | | `major_page_faults_per_s` | 1/s |
  | `fsync_per_s` (fsync + fdatasync in `syscalls_top`) | 1/s | | `rss_bytes` | 1 MiB |
  | `futex_per_s` (in `syscalls_top`) | 50/s | | `msg_per_s` (from `msg.count`) | 50/s |
  | `msg.p50_us` | 5 µs | | `msg.p99_us` / `msg.max_us` | 20 / 50 µs |
  | `msg.stale_ratio` | 0.01 | | | |

  `fsync_per_s` / `futex_per_s` are 0 when `syscalls_top` exists but doesn't list them (they're not in the top), and `None` when there's no `syscalls_top`. Unknown metric names → `None`. To add one: a line in `METRICS`. `metric_value(sample, name)` reads any of them from a Sample.
- **Limits:** a real lasting change in normal (a bigger load that stays) keeps scoring high, because anomalous values aren't learned: restart with a fresh baseline (or delete the file). Not wired into `pitwall/cli.py` yet: the engine still defaults to `NullBaseline` (one line in the CLI owner's file, see NOTES.md).
- **Tests:** `tools/test.sh tests/py/test_baseline.py` (no root): the 8 card cases, derived rates, file save/load, and with the real engine: calm fixture → no findings; syscall-storm fixture → `syscall_storm` fires and the storm isn't learned.

## detectors (D3.2, I3.2): ✅
- **What:** Eight pure detector modules in `pitwall/detectors/` (`discover()` auto-registers all non-`_` files). Each checks `baseline.ready(pid)` and requires 3 consecutive samples (`window.last(3)`) scoring `>= ctx.threshold` (default `3.0`) before emitting a C2 `Finding` (`severity="warn"`) with measured `value` + `baseline` evidence.
- **Run / API:** Auto-discovered by `Engine()` (`pitwall.detectors.discover()`). To run standalone: `detect(window, baseline, ctx) -> list[Finding]`.
- **Input:** `PidWindow` (C1 `Sample`s), `Baseline` (`RobustBaseline`), `EngineContext` (`threshold`, optional `ncpus` override).

  | kind | fires when | fix | owner |
  |---|---|---|---|
  | `cpu_contention` | `runnable_delay_ms` high for 3 samples **and** `wait_culprits` non-empty; sums `wait_ms` over 3 samples: dominant external culprit (≥ 50%, confidence 0.9 if ≥ 80% else 0.8) → `pin_cpu` victim to highest CPU not in culprit's `avoid_cpus` (fallback `renice` +10 if all CPUs contended), with `renice`/`cap_cpu` alternatives; culprit `pid == target` → `advice_only` ("self-contention"); no dominant culprit → `advice_only` (confidence 0.6) | `pin_cpu` (or `renice` / `advice_only`) | david |
  | `page_fault_storm` | `minor_page_faults_per_s` or `major_page_faults_per_s` high **and** `msg.p99_us` high (or no `msg` at all → confidence 0.6); suppressed during the first 10 s of a non-full window (`ts_ms` span < 10,000 ms) so warm-up faults don't alert | `advice_only`: prefault / `mlockall` / reuse buffers | david |
  | `migration_jitter` | `cpu_migrations_per_s` high **and** (`msg.p99_us` or `runnable_delay_ms` high) | `pin_cpu` with `params={"cpu": "current"}` | david |
  | `lock_contention` | top syscall by `total_us` is `futex` for 3 samples **and** `voluntary_switches_per_s` high | `advice_only`: shrink critical sections / shard locks | david |
  | `blocked_io` | `off_cpu_blocked_ms` high **and** top syscall by `total_us` in `fsync`/`fdatasync`/`read`/`pread64`/`readv`/`preadv`; stays quiet when `fsync_per_message` fires | `advice_only`: async I/O / buffering / dedicated thread | david |
  | `latency_regression` | `msg.p99_us` high for 3 samples **and** none of the kernel cause metrics high; evidence = `msg.p99_us` + top 3 metrics by `|score|` (confidence 0.6) | `advice_only`: inspect app logic / network / upstream | david |
  | `syscall_storm` | 3 samples with `syscalls_per_s` > 5× baseline (`syscalls_per_s` or `syscall_count`) and > 20,000/s, >50% `<10µs`, top syscall in `write`/`read`/`sendto`/`recvfrom` | `advice_only`: batch small writes (`writev` / larger buffers) | ioan |
  | `fsync_per_message` | 3 samples with `fsync`/`fdatasync` in `syscalls_top` at count ≥ 0.5× `msg.count` (or ≥ 200/s) and total time > 30% of interval | `advice_only`: group commit (`fsync` every N messages or 5 ms) | ioan |

- **Output:** Real C2 finding from `noisy-neighbor.jsonl` (`Engine` with `RobustBaseline`):
  ```json
  {"v": 1, "id": "cpu_contention:4242:1765300042000", "kind": "cpu_contention", "severity": "warn", "ts_ms": 1765300042000, "pid": 4242, "comm": "pid-4242", "summary": "runnable 308.6 ms/s; CPU 3 held by backup-job", "evidence": [{"metric": "runnable_delay_ms", "value": 308.64, "baseline": 0.45, "unit": "ms"}, {"metric": "msg.p99_us", "value": 2964.0, "baseline": 40.5, "unit": "us"}], "fix": {"action": "pin_cpu", "target_pid": 4242, "params": {"cpu": 23, "avoid_cpus": [3], "alternatives": [{"action": "renice", "target_pid": 4411, "params": {"nice": 10}}, {"action": "cap_cpu", "target_pid": 4411, "params": {}}]}, "reversible": true, "description": "move pid 4242 to idle CPU 23"}, "confidence": 0.9, "culprit": {"pid": 4411, "comm": "backup-job"}}
  ```
- **Limits:** `cpu_contention` stays quiet when `wait_culprits` is empty (so scheduler-less/migration-only stalls don't misattribute). `page_fault_storm` and `latency_regression` emit at confidence 0.6 when `msg` is absent / no kernel bottleneck explains `msg.p99_us`.
- **Tests:** `tools/test.sh tests/py/test_detectors_core.py tests/py/test_detectors_simple.py` (no root).

## impact (D3.3): ✅
- **What:** `pitwall/impact.py` fills a finding's `impact` (contract C2): how much delay the slowdown adds, how often prices were stale, and what that costs per hour, with a sentence (`assumption`) that states the formula and the numbers used. Pure: no clock, no network.
- **Use:**
  ```python
  from pitwall import impact
  cfg = impact.load_config()                          # pitwall.toml, or defaults
  engine = Engine(impact_fn=impact.make_impact_fn(cfg))   # engine hook (finding, window, baseline)
  f = impact.apply(finding, window, cfg, baseline=b)  # or directly; baseline optional
  impact.fmt_ms(0.0412)    # "0.04 ms"   (µs below 0.01 ms, s from 1000 ms; unit picked after rounding)
  impact.fmt_money(1263.4) # "$1,263"    (half up; cents below $10; "€", "£", else "1,263 CHF"; negative/NaN -> "$0")
  ```
  Not wired into `pitwall/cli.py` yet: the engine still uses the identity hook until someone passes `make_impact_fn` (one line, in the CLI owner's file).
- **Formula** (over the pid's last 3 samples; seconds = sum of `interval_ms` / 1000):
  - `stale_ratio` = message-weighted mean of `msg.stale_ratio`
  - stale ms per second = `stale_ratio` × 1000 (the share of each second the trader saw a stale price, if messages are evenly spread)
  - `est_cost_per_hour` = stale ms per second × 3600 × `usd_per_stale_ms` × `symbols`
  - `delay_ms_per_s`: if there is `msg` and the baseline knows the normal `msg.p50_us`: messages per second × max(0, p50 − normal p50) / 1000 (extra latency summed over one second's messages). Otherwise the runnable delay per second (time ready to run but waiting for a CPU).
  - No `msg` in those samples: `stale_ratio` and `est_cost_per_hour` are absent (not measured, never 0). Empty window: `impact` stays unset.
- **Config:** `pitwall.toml`, first found of: repo root, `~/.config/pitwall/pitwall.toml` (or `load_config(path)`):
  ```toml
  [impact]
  usd_per_stale_ms = 0.10   # default; >= 0
  symbols = 1               # default; whole number >= 1
  currency = "USD"          # default
  ```
  No file found: defaults, quietly. A given path that's missing, broken TOML, or a bad value: a warning (logger `pitwall.impact`) and the default for what's wrong. Unknown keys are ignored.
- **Output** (real, from the test window: 3 s, 3000 messages, 2.5% stale, 300 ms/s runnable delay):
  ```json
  {"delay_ms_per_s": 300.0, "stale_ratio": 0.025, "est_cost_per_hour": 9000.0, "currency": "USD", "assumption": "25.0 stale ms per second (2.5% of messages late) × 3600 s × $0.10 per stale ms × 1 symbol; delay = time ready to run but waiting for a CPU, per second."}
  {"delay_ms_per_s": 200.0, "currency": "USD", "assumption": "No per-message data, so no cost estimate; delay = time ready to run but waiting for a CPU, per second."}
  ```
- **Limits:** `msg` comes from D2.5 (not built yet), so on real observer output today there's no cost, only delay. The stale-time formula assumes evenly spread messages. The "excess latency" uses the median (p50), so a slowdown that only hits the tail shows little extra delay (the cost, from `stale_ratio`, still sees it).
- **Tests:** `tools/test.sh tests/py/test_impact.py` (no root).

## fixer (D4.1): ✅
- **What:** Safe, reversible remediation engine (`pitwall/fixer.py`) implementing `plan(finding) -> Action`, `apply(action, dry_run=False) -> ActionResult` (contract C4), `undo(token)`, and `undo_all()` with an append-only undo journal (`~/.cache/pitwall/actions.jsonl`) and `pitwall fix` CLI commands.
- **Run / API:**
  ```bash
  python3 -m pitwall fix apply FINDING.json [--dry-run] [--journal PATH]
  python3 -m pitwall fix undo (TOKEN | --all) [--journal PATH]
  ```
  ```python
  from pitwall.fixer import plan, apply, undo, undo_all
  action = plan(finding)                          # accepts Finding or C2 dict
  res = apply(action, dry_run=False)              # pin_cpu (all threads), renice, or cap_cpu
  undone = undo(res.undo_token)                   # restores exact prior state
  results = undo_all()                            # reverses all active journal entries in LIFO order
  ```
- **Input:** Contract C2 `Finding` (or dict) for `plan`/`apply`, or an `undo_token` / `--all` for `undo`.
  - `pin_cpu`: applies `os.sched_setaffinity` across every thread in `/proc/<pid>/task` (`"current"` resolves the CPU from `/proc/<pid>/stat`); undo restores each thread's mask.
  - `renice`: applies `os.setpriority(PRIO_PROCESS, tid, nice)` (default `+10`); undo restores saved priorities.
  - `cap_cpu`: creates `/sys/fs/cgroup/pitwall-<pid>`, writes `cpu.max` (default `"20000 100000"`), moves the PID via `cgroup.procs`; undo moves back to the original cgroup (`0::` line in `/proc/<pid>/cgroup`) and removes the dir.
- **Guardrails** (refused with `status="refused"` and no journal write; checked on both live and dry-run):

  | guardrail | check |
  |---|---|
  | Allowlist / no-op | `action` must be in `{pin_cpu, renice, cap_cpu}`; `advice_only` is refused (`"nothing to apply"`) |
  | Init protection | `target_pid <= 0` or `target_pid == 1` refused |
  | Kernel threads | `pid == 2`, `ppid == 2`, or `PF_KTHREAD` (`0x00200000`) in `/proc/<pid>/stat` refused |
  | Self & observer | `os.getpid()`, `protected_pids`, or process named `observer` refused |
  | Scope check | `target_pid` must be the finding's `pid` or `culprit.pid` |
  | Duplicate guard | same `(action, target_pid)` already active in journal refused |

- **Output:** Real C4 JSON from `apply()` and `undo()`:
  ```json
  {"v": 1, "finding_id": "cpu_contention:276372:1765300042000", "action": "pin_cpu", "status": "applied", "undo_token": "pin_cpu:276372:0-23", "dry_run": false, "detail": "pid 276372 -> CPU 0 (1 threads)", "verdict": ""}
  {"v": 1, "finding_id": "cpu_contention:276372:1765300042000", "action": "pin_cpu", "status": "undone", "undo_token": "pin_cpu:276372:0-23", "dry_run": false, "detail": "restored CPU affinity for pid 276372", "verdict": ""}
  ```
- **Limits:** Raising priority on `renice` undo (e.g. `+5` → `0`) and writing `/sys/fs/cgroup` for `cap_cpu` require root; without root they return `status="failed"` with `"run pitwall with sudo for fixes"` (and failed undos stay active in the journal). CLI exit codes: 0 on `planned`/`applied`/`undone`, 2 on missing/invalid finding file, 3 on `failed`/`refused`.
- **Tests:** `tools/test.sh tests/py/test_fixer.py` (no root; spawns short-lived child sleepers; skips root-only checks if run as root).

## verify (D4.2): ✅
- **What:** Post-fix verification loop (`pitwall/verify.py` + `Engine.apply_fix` / `tick_verifications` / `pop_verified` in `pitwall/engine.py`) comparing the 10 s before vs. 10 s after an applied fix, scoring `improved` / `no_change` / `worse`, auto-undoing regressions, and emitting C4 + C3 follow-up messages.
- **Run / API:**
  ```python
  from pitwall.verify import Verifier, evaluate, format_ratio

  # Pure comparison of before/after sample lists (ignores NaN/Inf/None)
  res = evaluate(finding, action_result, before_samples, after_samples, undo_fn=undo)

  # Streaming via Engine (apply -> verify -> narrate_action)
  eng = Engine(baseline=RobustBaseline(), audience="ops", on_verified=handle_verified)
  res = eng.apply_fix(finding)          # schedules Verifier if status == "applied"
  eng.process(sample)                   # evaluates once 10 s + min 3 samples arrive
  eng.tick_verifications()              # resolves any 20 s timeouts even if stream stops
  pairs = eng.pop_verified()            # list[(ActionResult, C3 message dict)]
  ```
- **Input:** `Finding` (uses `finding.evidence` metric names), `ActionResult` (`status == "applied"`), before/after `Sample` windows (configurable `before_s=10.0`, `after_s=10.0`, `timeout_s=20.0`, `min_samples=3`).
- **Verdict rules:**
  - `improved`: main evidence metric median dropped by `>= 30%`.
  - `worse`: main evidence metric median rose by `>= 10%` → calls `undo_fn(undo_token)` once and sets `status="undone"` if rollback succeeded.
  - `no_change`: anything in between, or `"not enough data to verify"` if fewer than `min_samples` valid post-fix samples arrived before `timeout_s`.
- **Output:** Real C4 verification + narrated C3 follow-up from `noisy-neighbor.jsonl` (applied at sec 69, verified over secs 70..79):
  ```json
  {"v": 1, "finding_id": "cpu_contention:4242:1765300042000", "action": "pin_cpu", "status": "applied", "undo_token": "pin_cpu:4242:0-23", "dry_run": false, "detail": "runnable_delay_ms 306.14 -> 0.35 (875× faster)", "verdict": "improved", "before": {"runnable_delay_ms": 306.14, "msg.p99_us": 3096.0}, "after": {"runnable_delay_ms": 0.35, "msg.p99_us": 42.5}}
  {"v": 1, "finding_id": "cpu_contention:4242:1765300042000", "audience": "ops", "title": "Fixed. Latency is back to normal", "body": "Fixed. CPU wait 306 ms -> 0.35 ms (875x faster). Undo anytime.", "actions": [{"label": "Undo", "action": "undo"}], "severity": "info"}
  ```
- **Limits:** `cli.py` does not yet invoke `Engine.apply_fix` interactively (`I5.3` wires the demo/reply loop). Assumes lower values are better for every evidence metric.
- **Tests:** `tools/test.sh tests/py/test_verify.py` (no root).

## narrator (I4.1): ✅
- **What:** Plain-language C3 narrator (`pitwall/narrator/`) turning C2 findings and C4 fix/verify results into audience-tailored messages (`trader`, `ops`, `dev`) with optional Claude polish (`pitwall/narrator/claude.py`) guarded by a strict number/culprit/length safety net.
- **Run / API:**
  ```python
  from pitwall.narrator import narrate, narrate_finding, narrate_action, explain_why
  msg = narrate(finding, audience="trader", use_claude=True)  # falls back silently to templates
  c4_msg = narrate_action(action_dict, audience="ops")
  why_text = explain_why(finding)
  ```
- **Input:** Contract C2 `Finding` (with or without `impact` / `culprit`) or Contract C4 action dict; optional `ANTHROPIC_API_KEY` + `PITWALL_MODEL` (default `claude-opus-5-5`).
- **Output:** Contract C3 message (`title` ≤ 60 chars, `body` ≤ 240 chars, calm tone, no kernel jargon for `trader`/`ops`). Real examples (`cpu_contention`, `syscall_storm`, `fsync_per_message`):
  - **trader:**
    ```json
    {"v": 1, "finding_id": "cpu_contention:4242:1765300021000", "audience": "trader", "title": "Your price feed is 310 ms behind", "body": "`backup-job` is sharing its CPU. Traders saw stale prices 4% of the time (about $1,263/hour).", "actions": [{"label": "Fix it", "action": "apply"}, {"label": "Why?", "action": "why"}, {"label": "Snooze 1h", "action": "snooze"}], "severity": "warn"}
    {"v": 1, "finding_id": "syscall_storm:4242:1765300042000", "audience": "trader", "title": "Your price feed is slowed by tiny writes", "body": "`md-net-consumer` is sending many tiny updates instead of batching. Traders saw stale prices 1% of the time (about $360/hour).", "actions": [{"label": "Why?", "action": "why"}, {"label": "Snooze 1h", "action": "snooze"}], "severity": "warn"}
    {"v": 1, "finding_id": "fsync_per_message:4242:1765300042000", "audience": "trader", "title": "Your price feed is waiting on disk flushes", "body": "`md-net-consumer` is flushing to disk on nearly every update. Traders saw stale prices 6% of the time (about $2,160/hour).", "actions": [{"label": "Why?", "action": "why"}, {"label": "Snooze 1h", "action": "snooze"}], "severity": "warn"}
    ```
  - **ops:**
    ```json
    {"v": 1, "finding_id": "cpu_contention:4242:1765300021000", "audience": "ops", "title": "md-net-consumer waiting for CPU (310 ms)", "body": "`md-net-consumer` waits 310 ms/s because `backup-job` shares its CPU. Fix: move to idle CPU 7 (reversible).", "actions": [{"label": "Fix it", "action": "apply"}, {"label": "Why?", "action": "why"}, {"label": "Snooze 1h", "action": "snooze"}], "severity": "warn"}
    {"v": 1, "finding_id": "syscall_storm:4242:1765300042000", "audience": "ops", "title": "md-net-consumer flooding small I/O calls", "body": "`md-net-consumer` makes excessive small I/O calls instead of batching. Advice: batch small writes (writev / larger buffers).", "actions": [{"label": "Why?", "action": "why"}, {"label": "Snooze 1h", "action": "snooze"}], "severity": "warn"}
    {"v": 1, "finding_id": "fsync_per_message:4242:1765300042000", "audience": "ops", "title": "md-net-consumer flushing disk per message", "body": "`md-net-consumer` flushes to disk too often, adding 640 ms/s delay. Advice: group commit: fsync every N messages or every 5 ms.", "actions": [{"label": "Why?", "action": "why"}, {"label": "Snooze 1h", "action": "snooze"}], "severity": "warn"}
    ```
  - **dev:**
    ```json
    {"v": 1, "finding_id": "cpu_contention:4242:1765300021000", "audience": "dev", "title": "cpu_contention on md-net-consumer (pid 4242)", "body": "runnable_delay_ms 310 ms vs 0.50 ms; msg.p99_us 3.1 ms vs 0.04 ms culprit backup-job (pid 4411). Fix: pin_cpu -> CPU 7.", "actions": [{"label": "Fix it", "action": "apply"}, {"label": "Why?", "action": "why"}, {"label": "Snooze 1h", "action": "snooze"}], "severity": "warn"}
    {"v": 1, "finding_id": "syscall_storm:4242:1765300042000", "audience": "dev", "title": "syscall_storm on md-net-consumer (pid 4242)", "body": "syscalls_per_s 121,871 calls/s vs 5,000 calls/s; fast_syscall_share 99% vs 50%. Fix: advice_only (batch small writes (writev / larger buffers)).", "actions": [{"label": "Why?", "action": "why"}, {"label": "Snooze 1h", "action": "snooze"}], "severity": "warn"}
    {"v": 1, "finding_id": "fsync_per_message:4242:1765300042000", "audience": "dev", "title": "fsync_per_message on md-net-consumer (pid 4242)", "body": "fsync_per_s 950 calls/s vs 0 calls/s; fsync_time_share 64% vs 0%. Fix: advice_only (group commit: fsync every N messages or every 5 ms).", "actions": [{"label": "Why?", "action": "why"}, {"label": "Snooze 1h", "action": "snooze"}], "severity": "warn"}
    ```
- **Limits:** `claude.py` falls back to templates whenever `anthropic` is missing, `ANTHROPIC_API_KEY` is unset, timeout (5 s) / API error occurs, or any safety check (length, jargon, ungrounded numbers, new process identifiers) fails.
- **Tests:** `tools/test.sh tests/py/test_narrator.py` (no root).

## channels: terminal + push (I4.2): ✅
- **What:** Output channels for Contract C3 messages (`pitwall/channels/`): boxed, colour-by-severity terminal cards (`terminal.py`, auto-disabling ANSI on non-TTY or `NO_COLOR`) and ntfy phone/smartwatch push notifications with interactive `http` action buttons + reply stream (`ntfy.py`).
- **Run / API:**
  - CLI setup & watch:
    ```bash
    python3 -m pitwall setup-push                # generates/reuses random topic in ~/.config/pitwall/push.json
    python3 -m pitwall watch --push --stdin      # uses saved topic (or --push TOPIC, --ntfy-server URL)
    ```
  - Python API:
    ```python
    from pitwall.channels import render_card, write_card, NtfyChannel, generate_topic, load_or_create_topic
    print(render_card(c3_msg))                   # boxed card; plain text when not a TTY or NO_COLOR=1
    ch = NtfyChannel(topic, server="https://ntfy.sh", timeout=5.0)
    ok = ch.send(c3_msg)                         # False + warning log on failure; never raises
    for action, finding_id in ch.listen_replies():
        ...                                      # yields ("apply", "cpu_contention:4242:...")
    ```
- **Phone & smartwatch setup:**
  1. Run `python3 -m pitwall setup-push` (prints a QR-able URL `https://ntfy.sh/pitwall-...`, plus a terminal QR code if `qrencode` is installed).
  2. Install the **ntfy** app on iOS or Android and subscribe to the printed URL/topic.
  3. Enable notifications for the ntfy app in your smartwatch companion app (Apple Watch / Wear OS / Garmin) so alerts buzz your wrist with the **Fix it**, **Why?**, and **Snooze 1h** buttons.
- **Privacy & self-hosting for real firms:**
  - Only the C3 message text (`Title`, `body`, `Priority`, `Tags`, `Actions`) is sent — never hostnames, usernames, or file paths.
  - Real trading firms can self-host ntfy inside their own network (`docker run -p 8080:80 binwiederhier/ntfy serve`) and point Pitwall to it via `PITWALL_NTFY_SERVER=http://ntfy.internal:8080` or `--ntfy-server` / `--server`.
- **Input:** Contract C3 message dict (`v`, `finding_id`, `audience`, `title`, `body`, `actions`, `severity`).
- **Output:**
  - Terminal card (real output, `NO_COLOR`):
    ```text
    ┌─ WARN ───────────────────────────────────────────────────────────────┐
    │ Your price feed is 310 ms behind                                     │
    ├──────────────────────────────────────────────────────────────────────┤
    │ `backup-job` is sharing its CPU. Traders saw stale prices 4% of the  │
    │ time (about $1,260/hour).                                            │
    │                                                                      │
    │ Actions: [Fix it]  [Why?]  [Snooze 1h]                               │
    └──────────────────────────────────────────────────────────────────────┘
    ```
  - ntfy HTTP `POST <server>/<topic>`: plain UTF-8 body, headers `Title`, `Priority` (`info=3`, `warn=4`, `critical=5`), `Tags`, and `Actions` (`http, <label>, <server>/<topic>-reply, method=POST, body=<action>:<finding_id>` separated by `; `).
  - `listen_replies()` streams `GET <server>/<topic>-reply/json` (NDJSON), skips `open`/`keepalive`/malformed lines, and yields `(action, finding_id)` tuples.
- **Limits:** Network timeout is 5 s; `send()` returns `False` on failure so an offline venue or blocked Wi-Fi never interrupts terminal or web output. `watch --push` sends outbound alerts today; the live reply-to-fixer loop is wired in `I5.3` once `D4.1`/`D4.2` land.
- **Tests:** `tools/test.sh tests/py/test_channels.py` (no root; uses in-thread `http.server`).

## status page (I4.3): ✅
- **What:** Projector-readable single-page web status UI (`pitwall/web/`: `server.py` + self-contained `index.html`, stdlib `http.server` + Server-Sent Events, zero build step and zero CDN). Shows the headline status (**All clear** / **Slowing down** / **Fixing…** / **Fixed**) with matching background palette, the current C3 message, action buttons (`POST /action`), and a 2-minute inline SVG latency sparkline.
- **Run / API:**
  - CLI: `python3 -m pitwall watch --web 8080 --stdin` (or `--pid PID` / `-- CMD...`) → opens `http://127.0.0.1:8080/`
  - Python API:
    ```python
    from pitwall.web import StatusServer, StatusStore
    with StatusServer(port=8080, on_action=lambda act, fid: ...) as srv:
        srv.store.record_latency(ts_ms, value_ms, metric_label="msg p99")
        srv.store.set_message(c3_msg, why=why_text)
    ```
- **Input:** `StatusStore` updates (`record_latency` over the last 120 s, `set_message`, `set_fixing`, `set_why`, `clear`) and `POST /action` JSON `{"action": "apply"|"why"|"snooze"|"undo", "finding_id": "..."}`.
- **Output:**
  - `GET /`: self-contained HTML page (`#app`), screenshot at [docs/img/status-page.png](img/status-page.png).
  - `GET /events`: `text/event-stream` pushing JSON snapshots on every change:
    ```json
    {"status": "slowing_down", "status_label": "Slowing down", "message": {"v": 1, "finding_id": "cpu_contention:4242:1765300021000", "audience": "trader", "title": "Your price feed is 310 ms behind", "body": "...", "actions": [{"label": "Fix it", "action": "apply"}], "severity": "warn"}, "why": "...", "metric_label": "msg p99", "latency_ms": [{"ts_ms": 1765300000000, "value_ms": 0.04}]}
    ```
  - `POST /action`: `202` on accepted current finding, `400` on invalid JSON/unknown action, `409` on missing/stale `finding_id`; all unknown GET paths (including `/../../etc/passwd`) return `404`.
- **Limits:** Binds `127.0.0.1` by default (`StatusServer(host=...)` configurable); `watch --web` pushes live latency and findings today, while wiring `on_action` into the fixer/verifier loop completes in `I5.3` once `D4.1`/`D4.2` land.
- **Tests:** `tools/test.sh tests/py/test_web.py` (no root).

## plots (I5.1): ✅
- **What:** Deterministic stdlib SVG plotter (`tools/plot_results.py`, no matplotlib required) generating publication-ready, colorblind-safe (Okabe-Ito) charts from C1 observer JSONL streams.
- **Run:**
  - `python3 tools/plot_results.py results/*.json -o docs/img/`
  - Optional scenario annotation overrides: `--noise-at SEC --fix-at SEC` (otherwise auto-detected from `wait_culprits`, `slow_wait`, or `runnable_delay_ms`/`msg.p99_us` spikes).
- **Input:** One or more C1 JSONL files (ignores malformed lines and partial intervals `< 900 ms`; missing file → exit 2).
- **Output:** Three deterministic SVG files in `-o DIR`:
  - `syscall-histogram.svg`: 5-bucket syscall latency share (`<10µs`..`≥10ms`) per IPC, side by side per workload (`<rect class="bar" ...>` per bucket).
  - `syscalls-over-time.svg`: `syscalls/s` over elapsed time per IPC, faceted by workload.
  - `feed-scenario-latency.svg`: `msg p99 (µs)` and `runnable_delay_ms` over time with `noise start` and `fix` markers (renders `"no data"` cleanly when a metric or file has no samples).
- **Limits:** Structured `<workload>-<ipc>-<role>` files use the `consumer` role (falling back to `producer`) for per-IPC comparisons; unpopulated `msg` fields render `"no data"` in the `msg p99` panel until D2.5 results are collected.
- **Tests:** `tools/test.sh tests/py/test_plots.py` (no root).

## report checker & overhead benchmark (D5.1): ✅
- **What:** `tools/check_report.py` validates `REPORT.md` completeness (no `TODO`, every referenced `results/` and `docs/img/` file exists, every done bonus task has a matching heading); `tools/measure_overhead.py` benchmarks `md-net-consumer` at a paced rate across `none`, `strace -c`, `observer`, and `bpftrace`.
- **Run:**
  - `python3 tools/check_report.py [REPORT.md]`
  - `sudo python3 tools/measure_overhead.py [--rate 20000] [--duration 3]` (non-root runs `none` and `strace` only)
- **Input:** `REPORT.md` + `tasks/*.md` + `results/` + `docs/img/` for `check_report.py`; `bazel-bin/feed/feed-net-producer`, `bazel-bin/market-data/md-net-consumer`, and `bazel-bin/observer/observer` for `measure_overhead.py`.
- **Output:** Exit 0 (`OK: ...`) or exit 1 with error lines on stderr for `check_report.py`; a Markdown comparison table (`wall (s)`, `consumer+tracer CPU (ms)`, `CPU %`, `throughput`, `recvfrom / syscall latency`) for `measure_overhead.py`.
- **Limits:** `measure_overhead.py` requires root for `observer` and `bpftrace` modes and raises `RuntimeError` if a traced run exits non-zero; `none`/`strace`/`bpftrace` run `md-net-consumer` as the invoking user (root under `sudo`), while `feed-net-producer` and `observer --` drop to `$SUDO_USER`.
- **Tests:** `tools/test.sh tests/py/test_report.py` (no root).

## pitwall agent skill (I5.2): ✅
- **What:** Agent-consumable CLI JSON envelope (`pitwall/cli.py`) and skill instructions (`.claude/skills/pitwall/SKILL.md`, mirrored via `.agents/skills/pitwall`) so AI agents can check a system or trace in one call and safely propose dry-run fixes.
- **Run:**
  - `python3 -m pitwall diagnose tests/fixtures/samples/calm.jsonl --json`
  - `python3 -m pitwall diagnose tests/fixtures/samples/noisy-neighbor.jsonl --json --audience dev`
  - `python3 -m pitwall watch --stdin --json --duration 5 < tests/fixtures/samples/syscall-storm.jsonl`
  - `sudo python3 -m pitwall watch --pid <PID> --json --duration 30` (live target)
- **Input:** C1 observer JSONL file (`diagnose`), stdin (`watch --stdin`), or live observer (`watch --pid` / `-- CMD...`) with optional `--duration SEC` and `--audience trader|ops|dev`.
- **Output:** Stable JSON document `{"status": "ok"|"degraded", "findings": [C2...], "messages": [C3...]}` (`status` is `"degraded"` iff `findings` is non-empty). Real output (`diagnose tests/fixtures/samples/calm.jsonl --json`):
  ```json
  {
    "status": "ok",
    "findings": [],
    "messages": []
  }
  ```
- **Limits:** `watch --duration` on `--stdin` stops once a record arrives at or past the deadline (does not interrupt an idle blocked `stdin` read without input); live `--pid` / `-- CMD` passes `-d SEC` directly to `observer` and requires root. Skill safety rule: always run `pitwall fix apply ... --dry-run` and ask the human before applying.
- **Tests:** `tools/test.sh tests/py/test_agent_skill.py` (no root; executes every `tests/fixtures` bash block in `.claude/skills/pitwall/SKILL.md` and validates C2/C3 JSON).

## demo (I5.3): ✅
- **What:** One-command live and offline Pitwall demo (`tools/demo.sh`, `python3 -m pitwall demo`, `pitwall/demo.py`) plus shared interactive `LiveSession` (`watch --web`/`--push`/`--auto-fix`) and stage run-of-show (`docs/DEMO.md`).
- **Run:**
  - `tools/demo.sh --dry-run` (prints timeline, exits 0)
  - `tools/demo.sh --fixtures --auto` (replays `tests/fixtures/samples/noisy-neighbor.jsonl` through Engine, Narrator, StatusServer, and Verifier with dry-run fixer, no root)
  - `sudo tools/demo.sh [--auto] [--push [TOPIC]] [--no-push] [--web PORT] [--audience trader|ops|dev] [--noise-threads N]` (live stage demo: builds Bazel targets, runs `scenario.sh noisy-neighbor --noise-at 20 --threads 1` + `observer -i 500 --msg-layout net`, moves producer off the contended core, renices `backup-job` to `-20`, waits for Fix tap or `--auto` after 8 s, verifies before/after, and cleans up + undoes all fixes on Ctrl-C)
- **Input:** C1 observer stream (live `observer` or `--fixture PATH`), interactive actions from projector page (`POST /action`) or ntfy replies (`listen_replies()`), or `--auto` timer (`--auto-delay SEC`).
- **Output:** Real output (`tools/demo.sh --fixtures --auto --pace 0.01`):
  ```text
  Pitwall status page: http://127.0.0.1:37647/
  Replaying noisy-neighbor.jsonl (dry-run fixer)...
  ┌─ WARN ───────────────────────────────────────────────────────────────┐
  │ Your price feed is 125 ms behind                                     │
  ├──────────────────────────────────────────────────────────────────────┤
  │ `backup-job` is sharing its CPU. Traders saw stale prices 4% of the  │
  │ time (about $15,342/hour).                                           │
  │                                                                      │
  │ Actions: [Fix it]  [Why?]  [Snooze 1h]                               │
  └──────────────────────────────────────────────────────────────────────┘
  Detected cpu_contention; awaiting fix...
  Applying fix: dry-run: pid 4242 -> CPU 15
  ┌─ INFO ───────────────────────────────────────────────────────────────┐
  │ Fixed. Latency is back to normal                                     │
  ├──────────────────────────────────────────────────────────────────────┤
  │ Fixed. CPU wait 280 ms -> 0.57 ms (492x faster). Undo anytime.       │
  │                                                                      │
  │ Actions: [Undo]                                                      │
  └──────────────────────────────────────────────────────────────────────┘
  Demo complete (dry-run). Verdict: improved
  ```
- **Limits:** Live mode requires `sudo` for eBPF `observer` and `nice -20` / `sched_setaffinity`; `--fixtures` mode uses dry-run fixer (`dry_run: true` in C4 output) without modifying `/proc` or `~/.cache/pitwall/actions.jsonl`; `docs/DEMO.md` covers the 2-minute run-of-show, pre-stage checklist, and Wi-Fi fallback Plan B.
- **Tests:** `tools/test.sh tests/py/test_demo.py` (no root).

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
| `build_and_run.sh` | the submission's "compile and run" script: checks tools, `bazel build //...`, unit tests, then (sudo) `tools/collect-results.sh` → `results/` + `results/summary.md` + `results/img/`, then the offline Pitwall demo. Never writes `artifacts/` | `./build_and_run.sh [--no-root] [--integration]` |
| `tools/package.sh` | submission archive from HEAD via `git archive` (refuses uncommitted changes; needs `REPORT.md`, `build_and_run.sh`, `run.sh`, `artifacts/results` committed) | `tools/package.sh [dist/x.zip\|x.tar.gz]` |
| `artifacts/results/` | the results REPORT.md uses (submitted); `results/` is scratch output of `run.sh` and is not committed | – |
| `tests/c/check.h` | tiny C test harness: `CHECK`, `CHECK_EQ`, `CHECK_STR_EQ`, `RUN` | see test-first skill |
| `tests/helpers.py` | `ROOT`, `bazel_bin(target)`, `run(cmd)`, `read_jsonl`, `@needs_root` | `from tests.helpers import …` |
