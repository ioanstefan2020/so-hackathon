# Technical Defense & Oral Exam Cheat Sheet

Quick reference for defending `observer/`, `results/*.json`, `REPORT.md`, and `pitwall/` in front of the Operating Systems course instructors.

---

## 1. eBPF Observer Architecture (`observer/observer.bpf.c` + `observer/main.c`)

### Why these specific BPF map types?
| Map | Type | Key → Value | Why this type? |
|---|---|---|---|
| `targets` | `BPF_MAP_TYPE_HASH` (1024) | `tgid (u32) → u8` | Shared across CPUs; written by user space and `sched_process_fork`; read-only on hot path (`is_target`). |
| `syscall_start` | `BPF_MAP_TYPE_HASH` (16384) | `pid_tgid (u64) → entry_ns (u64)` | Keyed by `pid_tgid` because a thread can enter a syscall on CPU A, block, and return on CPU B (`PERCPU_HASH` would lose the start timestamp on migration!). |
| `stats`, `syscall_nrs`, `sched`, `culprits`, `msg_stats_map`, `mem_faults` | `BPF_MAP_TYPE_PERCPU_HASH` | `tgid` or `(tgid, nr/culprit) → struct` | Zero lock contention and zero cache-line bouncing on multi-core hosts: each CPU increments its own slot; user space sums across `libbpf_num_possible_cpus()` once per interval. |
| `sched_threads`, `msg_reads` | `BPF_MAP_TYPE_LRU_HASH` (16384) | `tid (u32) → state/args` | Bounded memory without ever failing updates if a cleanup hook is missed; LRU evicts oldest idle threads instead of leaking. |
| `cpu_slices` | `BPF_MAP_TYPE_PERCPU_ARRAY` (1) | `0 → struct cpu_slices` (16-slot ring) | Fixed O(1) per-CPU ring of the last 16 scheduled slices on that CPU; array avoids hash lookup overhead on every system-wide `sched_switch`. |
| `rss_map` | `BPF_MAP_TYPE_HASH` (1024) | `tgid → struct rss_stats` | RSS is a process-wide point-in-time snapshot (not an additive counter), so a single hash entry updated by `kmem/rss_stat` / `iter/task` is right. |
| `events` | `BPF_MAP_TYPE_RINGBUF` (256 KiB) | `struct observer_event` | Single lock-free kernel→user ring buffer for low-frequency async events (`EV_TARGET_NEW`, `EV_TARGET_EXIT`, `EV_SLOW_WAIT`) with ordering preserved across CPUs. |

### Why `pid_tgid >> 32` vs `(u32)pid_tgid`?
- In Linux kernel terminology, `task->tgid` is the **user-space PID** (process ID, shared by all threads of the process) and `task->pid` is the **kernel TID** (unique per thread).
- `bpf_get_current_pid_tgid()` packs `((u64)tgid << 32) | tid`.
- We filter processes by `tgid` (`id >> 32`) so all threads of a watched process are included automatically, while per-thread in-flight maps (`syscall_start`, `sched_threads`, `msg_reads`) are keyed by `tid` (or full `pid_tgid`) so concurrent threads of the same process never overwrite each other's timestamps.

### Why `tp_btf` instead of `tracepoint` or `kprobe`?
- `SEC("tp_btf/sched_switch")`, `sched_wakeup`, `sched_migrate_task`, `sched_process_fork`, `sched_process_exit` give typed `struct task_struct *` pointers directly via BTF (no string format parsing, faster than `kprobe`, CO-RE portable via `BPF_CORE_READ`).
- `raw_syscalls/sys_enter` and `sys_exit` are raw tracepoints covering *every* syscall number in two hooks instead of attaching 300+ per-syscall hooks.
- `fexit/handle_mm_fault` uses BPF trampoline (`fexit`) so we get both the function arguments (`flags`) AND the return value (`vm_fault_t ret`) at minimal overhead.

### How does the BPF verifier accept our loops and memory accesses?
- **Bounded loops (`bpf_loop`):** Both `charge_wait` (16 slots of `cpu_slices`) and `msg_exit` (up to `MSG_MAX_PKTS_PER_READ = 8` packets per `recvfrom`/`read`) use `bpf_loop()` (kernel ≥ 5.17). The verifier checks the callback body **once** regardless of iteration count, avoiding instruction-count explosion.
- **Masking indices:** Array indexing into `h->s[i & (CULPRIT_HIST - 1)]` proves bounds `[0, 15]` statically to the verifier.
- **User memory reads:** `bpf_probe_read_user()` safely reads the producer's `struct timespec` from the `recvfrom`/`read` buffer without risking kernel faults on unmapped/bad user pointers; `msg_timespec_latency()` rejects bogus timestamps (`{0,0}`, negative, `tv_nsec >= 1e9`, future, or `> 60s` old).
- **CO-RE (`vmlinux.h` + `BPF_CORE_READ`):** Struct field offsets (e.g. `p->signal->live.counter`, `mm->rss_stat[MM_FILEPAGES].count`) are relocated by `libbpf` against `/sys/kernel/btf/vmlinux` at load time, so one compiled binary runs across kernel versions.

---

## 2. Tricky Implementation Details (Expect Questions Here!)

1. **What are `unmatched_exits` and `start_failures`?**
   - `unmatched_exits`: `sys_exit` fired for a thread with no entry in `syscall_start`. Normally non-zero **only on the first sample** when attaching to a running process mid-syscall (or when a newly forked child returns from `fork()`/`clone()`, which the parent entered). Steady-state samples show `0`.
   - `start_failures`: `bpf_map_update_elem(&syscall_start, ...)` failed (e.g. map full at >16,384 concurrent threads in syscalls). Always `0` in our runs.
   - Why `on_exit` deletes `syscall_start`: `exit()` / `exit_group()` never return to user space, so `sys_exit` never fires; without deleting in `sched_process_exit`, dead thread keys would leak in `syscall_start`!

2. **How does per-interval `max_us` work without resetting the whole map?**
   - Counters (`count`, `errors`, `total_ns`) are monotonic cumulative counters, so user space computes `delta = cur - prev` safely without races.
   - `max_ns` is NOT additive/subtractable! So user space increments a BPF global `epoch` before each read; in kernel space, if `v->max_epoch != cur_epoch`, the BPF program resets `v->max_ns = dur` and updates `v->max_epoch = cur_epoch`. User space also caps `max_us <= total_us` to handle boundary races cleanly.

3. **How do we compute exact `cpu_percent` if a CPU-bound thread never leaves the CPU?**
   - `sched_switch` only updates `sched->cpu_ns` when a thread switches *out*. A 100% CPU-bound thread that runs uninterrupted for >1 s wouldn't show its current slice yet.
   - At each interval read, user space walks `sched_threads` and adds `sched_inflight_ns(thread, now)` for any thread currently in `SCHED_ST_RUNNING`. That's why `cpu-intensive-shm-producer` shows `100.0%` CPU even with minimal switches.

4. **Why did commit `c49fc7c` read `culprits` BEFORE `sched`?**
   - User space deletes each `culprits` key as it reads (`lookup_and_delete`), whereas `sched` is cumulative (`cur - prev`). If `sched` were read first and a long wait ended between the two reads, `culprits` could include a wait that `sched.runnable_delay_ms` hadn't counted yet — making `sum(wait_culprits) > runnable_delay_ms`. Reading `culprits` first guarantees `sum(wait_culprits) <= runnable_delay_ms`.

5. **How do we count minor vs. major page faults without double-counting?**
   - We hook `fexit/handle_mm_fault`.
   - Filter out error returns (`VM_FAULT_OOM`, `VM_FAULT_SIGBUS`, `VM_FAULT_SIGSEGV`, `VM_FAULT_HWPOISON*`).
   - On a **major fault** (disk I/O), the kernel typically drops `mmap_lock`, initiates disk read, returns `VM_FAULT_MAJOR | VM_FAULT_RETRY`, and then the arch fault handler retries `handle_mm_fault` with `FAULT_FLAG_TRIED` (which now hits the freshly populated page cache and returns without `VM_FAULT_MAJOR`).
   - So we ignore `(ret & VM_FAULT_RETRY) && !(ret & VM_FAULT_MAJOR)` and `(flags & FAULT_FLAG_TRIED) && !(ret & VM_FAULT_MAJOR)` — counting the major fault **once** and avoiding a phantom minor fault on retry!

6. **How do we get initial RSS without violating the "no `/proc`" rule?**
   - `tracepoint/kmem/rss_stat` only fires when RSS *changes*, so an idle process (like `sleep 10`) would never emit an RSS event.
   - Instead of reading `/proc/<pid>/statm`, we attach a `SEC("iter/task")` BPF iterator (`seed_rss`) and trigger it once via `bpf_iter_create()` + `read()` from user space right after attach (and on `EV_TARGET_NEW`). It iterates kernel `task_struct`s in kernel space and reads `mm->rss_stat[MM_FILEPAGES/MM_ANONPAGES/MM_SHMEMPAGES].count * page_size`, excluding `MM_SWAPENTS` (swap is not resident in RAM).

7. **How does culprit attribution (`wait_culprits`) work, and why not just blame `prev`?**
   - On *every* `sched_switch` (system-wide, not just targets), we push `prev`'s slice `[last_ts, now]` into that CPU's 16-slot `cpu_slices` ring (ignoring `tgid == 0`, the idle swapper).
   - When a watched target thread switches *in* after waiting `[ws, now]`, `charge_wait()` runs `bpf_loop(16, charge_slot)` and computes exact interval overlap `min(we, slice.end) - max(ws, slice.start)` for every slice in the ring.
   - Why overlap beats blaming `prev`: if `backup-job` hogged the CPU for 3 ms and `feed-net-producer` ran for 10 µs right before our consumer resumed, blaming `prev` would falsely blame the producer! Overlap gives `backup-job` 3.00 ms and the producer 0.01 ms.
   - Limit we know and handle: 16 slices cover ~8–16 ms; for >16-slice waits, `wait_culprits` captures the tail slices (and Pitwall's `cpu_contention` detector checks `>= 80%` share of captured wait when truncated).

8. **Why does `observer` launch mode (`-- CMD`) use a pause/sync pipe?**
   - If you run `CMD &` and then attach `observer $!`, short programs like `market-data` finish in tens of milliseconds before BPF loads and attaches (that's why `./run.sh market-data ...` captures 0 full samples!).
   - With `-- CMD`, `observer` forks a child that blocks reading a pipe, drops root back to `SUDO_UID`/`SUDO_GID`, waits while the parent inserts the child's PID into `targets` and loads/attaches all BPF programs, then closes the pipe to let the child `execvp()`. Result: even `execve()` itself is counted!

---

## 3. Course-Concept Questions About `results/*.json` and `REPORT.md`

1. **"Why does `shm` have MORE syscalls than `net` in `feed` (2,024/s vs 1,033/s) but ZERO syscalls in `cpu-intensive`?"**
   - **`feed/shm` (`market-data/shm`)** uses a `PTHREAD_PROCESS_SHARED` mutex + condition variable (`pthread_cond_wait` + `pthread_cond_signal`), issuing **2 `futex` syscalls per message** (`FUTEX_WAIT` to sleep when empty + `FUTEX_WAKE` to wake the producer), vs. 1 `recvfrom` per message on sockets. Yet `feed-shm-consumer` still uses **less CPU** (`0.9%` vs `2.1%` on TCP) because there is no socket buffer copy or TCP/IP loopback stack!
   - **`cpu-intensive/shm`** initializes its mutex with `pthread_mutex_init(&cb->mutex, NULL)` (missing `PTHREAD_PROCESS_SHARED`!) and has **no condvar** — the consumer spins in a `while(1)` user-space loop (`pthread_mutex_lock/unlock` stays in user space via atomic CAS when uncontended), pinning both cores at ~100% CPU with `0.0 syscalls/s` and `0` voluntary switches.

2. **"Why does `cpu-intensive/unix` have only ~1.7 syscalls/s while `cpu-intensive/net` has ~1,918/s?"**
   - `cpu-intensive/unix-sock` computes all 10,000 Collatz values first and sends them via **scatter-gather I/O** (`writev` / `readv`) in batches of `IOV_BATCH_LIMIT = 1024` iovecs (~10 syscalls total!).
   - `cpu-intensive/net-sock` calls `send_all` (`sendto`) / `recv_all` (`recvfrom`) one 4-byte integer at a time inside the loop.

3. **"Why is `io-intensive` bimodal (`<100 µs` and `1–10 ms`), and why does `io-intensive-net-producer` finish in <1 s while `io-intensive-unix-producer` takes ~68 s?"**
   - All three `io-intensive` consumers run `SYNC_INTERVAL = 1`: `recv`/`futex` (~5 µs) + buffered `write()` into page cache (~25 µs) + `fsync()` (~6.5 ms forcing dirty pages + ext4 journal commit to disk). That splits syscalls into 3 equal thirds: `~33% <10 µs`, `~33% <100 µs`, `~33% 1–10 ms`.
   - `io-intensive-net-producer` dumps all 10,000 × 27 B (~270 KB) into the kernel's TCP send/recv buffers (auto-tuned larger than 270 KB) and exits immediately. `io-intensive-unix-producer` fills the smaller `AF_UNIX` socket buffer (`SO_SNDBUF` / `rmem_default`), so `sendto` blocks at the consumer's `fsync` rate (~150 msg/s for ~68 s).

4. **"Why did `backup-job` need `nice -20` on Linux 7.0 (EEVDF)?"**
   - Linux 6.6+ replaced CFS with **EEVDF (Earliest Eligible Virtual Deadline First)**. A feed consumer that sleeps 99% of the time has near-zero `vruntime` lag and a short slice/virtual deadline, so on wakeup it preempts a `nice 0` CPU spinner almost immediately (we measured only `0.7 ms/s` wait at `nice 0` and `0.8 ms/s` at `nice -10`). At `nice -20`, the spinner's weight is ~88× higher than `nice 0` (`88761` vs `1024`), so its virtual time advances 88× slower and it starves the consumer (`~206–231 ms/s` wait).

5. **"Why does `observer` have 1.34× CPU overhead vs `strace`'s 5.24×?"**
   - `strace` uses `ptrace(PTRACE_SYSCALL)`: every syscall stops the tracee twice (entry + exit), waking the tracer process in user space — `60,000` syscalls = `120,000` extra context switches.
   - `observer` executes ~20–40 JIT-compiled BPF instructions inline inside the kernel on per-CPU maps and crosses kernel→user **once per second** (3 reads total over 3 s instead of 120,000).
   - `observer` also beats `bpftrace` (`1.34×` vs `2.07×`, `3.17 s` vs `3.69 s` wall) because `observer` is ahead-of-time compiled with Clang + CO-RE/libbpf while `bpftrace` parses and LLVM-JIT compiles its script on every startup (~0.69 s).
