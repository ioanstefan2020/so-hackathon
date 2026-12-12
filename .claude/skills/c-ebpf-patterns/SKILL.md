---
name: c-ebpf-patterns
description: Reusable patterns and a mistakes checklist for writing C in this repo - eBPF kernel programs (maps, filters, ring buffer, verifier-safe code) and user-space C (libbpf, error handling, JSON output, signals, timing). Use before writing or reviewing any .c/.h file here (observer, feed, syscall-gen, tests).
---

# C and eBPF patterns

## Kernel side (`*.bpf.c`)

**Filter first, then work.** Every tracepoint fires for every task on the machine.
```c
__u64 id = bpf_get_current_pid_tgid();
if (!is_target(id >> 32))
	return 0;
```

**Look up, then NULL-check, always.** The verifier rejects any dereference of a lookup result without the check.
```c
struct stats *s = bpf_map_lookup_elem(&stats, &key);
if (!s)
	return 0;
```

**Counters:** a `PERCPU_ARRAY`/`PERCPU_HASH` plus plain `+=` (no atomics needed); sum the CPUs in user space. Use a shared `HASH` only with `__sync_fetch_and_add`.

**Per-thread state** (entry timestamps, scheduler state): a `HASH` keyed by `pid_tgid`/tid. **Delete on exit** (`sched_process_exit`), or the map fills up. Count failed inserts (`start_failures`) instead of ignoring them.

**Config from user space:** `const volatile` globals (`skel->rodata->x = …` before load). Runtime-changing sets, like the target list, go in a map.

**Events to user space:** a ring buffer.
```c
struct event *e = bpf_ringbuf_reserve(&events, sizeof(*e), 0);
if (!e)
	return 0;          /* full: count drops, don't block */
/* fill e */
bpf_ringbuf_submit(e, 0);
```

**Reading memory:**
- kernel structs via `tp_btf` arguments (typed, direct) or `BPF_CORE_READ`
- user buffers only with `bpf_probe_read_user`
- strings with `bpf_probe_read_kernel_str`

**Verifier-friendly code:**
- loops have a constant bound (`for (int i = 0; i < 8; i++)`) or use `bpf_loop`
- array index checked `< SIZE` right before use
- stack ≤ 512 bytes (put big structs in a per-CPU array scratch map)
- helpers are `static __always_inline`
- shared structs/constants live in one header included by both sides (`observer.h`, `buckets.h`); use fixed-width types (`__u64`)

**Time:** `bpf_ktime_get_ns()` = CLOCK_MONOTONIC (same as `clock_gettime(CLOCK_MONOTONIC)` in user space).

## User side (libbpf, tools, workloads)

**Error handling: one exit path.**
```c
int err = 0;
skel = observer_bpf__open();
if (!skel) { err = -errno; goto out; }
err = observer_bpf__load(skel);
if (err) { fprintf(stderr, "load: %s\n", strerror(-err)); goto out; }
...
out:
	observer_bpf__destroy(skel);   /* safe on NULL */
	return err ? 1 : 0;
```
libbpf returns `-errno`. Print `strerror(-err)`. Check *every* return value (`write`, `clock_gettime`, `fopen`, `malloc`).

**Parsing numbers:** `strtol`/`strtoul` + `errno` + end pointer + range check. Never `atoi`.

**Signals:** `volatile sig_atomic_t stop;` set in the handler; the main loop checks it. Use `sigaction` (not `signal`) and no `SA_RESTART` if a blocking call must wake up.

**Timing loops:** absolute deadlines, no drift.
```c
clock_gettime(CLOCK_MONOTONIC, &next);
for (;;) {
	timespec_add_ns(&next, interval_ns);
	clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, NULL);
	...
}
```

**JSON output:**
- build into a buffer with `snprintf` and check for truncation (`n >= size` → error)
- **escape strings**: process names (`comm`) can contain `"` or `\`
- `printf("%llu", (unsigned long long)x)` for `__u64`
- one line per object, then `fflush`

**Keep logic pure and testable:** anything with math or formatting goes in a `.c` file with no libbpf include, a `cc_library`, and a `cc_test`.

## Mistakes checklist (review before committing)

- [ ] every map lookup NULL-checked; every per-thread entry deleted on exit
- [ ] filter by tgid, not tid, where "process" is meant (`pid_tgid >> 32`)
- [ ] classic `sched_*` tracepoints give **thread** ids → use `tp_btf` + `task->tgid`
- [ ] no division by a value that can be 0 (interval, count)
- [ ] counter deltas can't underflow (clamp if the map was reset)
- [ ] `max` values are combined with max, not summed, across CPUs
- [ ] strings from the kernel are NUL-terminated before printing; JSON-escaped
- [ ] no `/proc` reads for metrics in the observer
- [ ] `tools/lint.sh <files>` clean; builds with `-Wall -Wextra`, no warnings
- [ ] new file starts with an SPDX line (see observer-dev)
