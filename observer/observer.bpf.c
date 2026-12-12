// SPDX-License-Identifier: (GPL-2.0 OR BSD-3-Clause)
#include "vmlinux.h"
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>
#include <bpf/bpf_core_read.h>
#include "observer.h"
#include "buckets.h"

char LICENSE[] SEC("license") = "Dual BSD/GPL";

/* Processes we watch: tgid -> 1. Filled by user space and by fork. */
struct {
	__uint(type, BPF_MAP_TYPE_HASH);
	__uint(max_entries, OBSERVER_MAX_TARGETS);
	__type(key, __u32);
	__type(value, __u8);
} targets SEC(".maps");

/* Syscall entry time per thread */
struct {
	__uint(type, BPF_MAP_TYPE_HASH);
	__uint(max_entries, 16384);
	__type(key, __u64);   /* pid_tgid */
	__type(value, __u64); /* entry time, ns */
} syscall_start SEC(".maps");

/* Counters per target, per CPU; user space sums the CPUs. */
struct {
	__uint(type, BPF_MAP_TYPE_PERCPU_HASH);
	__uint(max_entries, OBSERVER_MAX_TARGETS);
	__type(key, __u32); /* tgid */
	__type(value, struct syscall_stats);
} stats SEC(".maps");

/* Per (tgid, syscall nr): count, errors, time. For syscalls_top. */
struct {
	__uint(type, BPF_MAP_TYPE_PERCPU_HASH);
	__uint(max_entries, 16384);
	__type(key, struct syscall_nr_key);
	__type(value, struct syscall_nr_stats);
} syscall_nrs SEC(".maps");

/* Target new / target exit events. */
struct {
	__uint(type, BPF_MAP_TYPE_RINGBUF);
	__uint(max_entries, 256 * 1024);
} events SEC(".maps");

/* Events lost because the ring buffer was full. */
__u64 events_dropped;
/* syscall_nrs updates lost because the map was full. */
__u64 syscall_nrs_dropped;
/* Interval number; user space bumps it before each read (for max_ns). */
__u64 epoch;

static __always_inline bool is_target(__u32 tgid)
{
	return bpf_map_lookup_elem(&targets, &tgid) != NULL;
}

static __always_inline struct syscall_stats *tgid_stats(__u32 tgid)
{
	struct syscall_stats zero = {};
	struct syscall_stats *s;

	s = bpf_map_lookup_elem(&stats, &tgid);
	if (s)
		return s;
	bpf_map_update_elem(&stats, &tgid, &zero, BPF_NOEXIST);
	return bpf_map_lookup_elem(&stats, &tgid);
}

static __always_inline void count_nr(__u64 id, long nr, long ret, __u64 dur)
{
	struct syscall_nr_key key = {.tgid = id >> 32, .nr = (__u32)nr};
	struct syscall_nr_stats zero = {};
	struct syscall_nr_stats *v;
	__u64 cur_epoch = epoch;

	if (nr < 0)
		return;
	v = bpf_map_lookup_elem(&syscall_nrs, &key);
	if (!v) {
		bpf_map_update_elem(&syscall_nrs, &key, &zero, BPF_NOEXIST);
		v = bpf_map_lookup_elem(&syscall_nrs, &key);
		if (!v) {
			__sync_fetch_and_add(&syscall_nrs_dropped, 1);
			return;
		}
	}
	v->count++;
	if (ret < 0)
		v->errors++;
	v->total_ns += dur;
	if (v->max_epoch != cur_epoch) {
		v->max_epoch = cur_epoch;
		v->max_ns = dur;
	} else if (dur > v->max_ns) {
		v->max_ns = dur;
	}
}

static __always_inline void emit(__u32 type, __u32 pid, __u32 ppid,
				 __s32 exit_status, const char *comm)
{
	struct observer_event *e;

	e = bpf_ringbuf_reserve(&events, sizeof(*e), 0);
	if (!e) {
		__sync_fetch_and_add(&events_dropped, 1);
		return;
	}
	e->type = type;
	e->pid = pid;
	e->ppid = ppid;
	e->exit_status = exit_status;
	bpf_probe_read_kernel_str(e->comm, sizeof(e->comm), comm);
	bpf_ringbuf_submit(e, 0);
}

SEC("tracepoint/raw_syscalls/sys_enter")
int on_sys_enter(void *ctx)
{
	__u64 id = bpf_get_current_pid_tgid();
	struct syscall_stats *s;
	__u64 ts;

	if (!is_target(id >> 32))
		return 0;

	ts = bpf_ktime_get_ns();
	if (bpf_map_update_elem(&syscall_start, &id, &ts, BPF_ANY)) {
		s = tgid_stats(id >> 32);
		if (s)
			s->start_failures++;
	}
	return 0;
}

SEC("tracepoint/raw_syscalls/sys_exit")
int on_sys_exit(struct trace_event_raw_sys_exit *ctx)
{
	__u64 id = bpf_get_current_pid_tgid();
	struct syscall_stats *s;
	__u64 *start;
	__u64 now, dur;
	__u32 b;

	if (!is_target(id >> 32))
		return 0;

	now = bpf_ktime_get_ns();
	s = tgid_stats(id >> 32);
	if (!s)
		return 0;

	start = bpf_map_lookup_elem(&syscall_start, &id);
	if (!start) {
		/* e.g. a syscall entered before we attached */
		s->unmatched_exits++;
		return 0;
	}
	dur = now > *start ? now - *start : 0;
	bpf_map_delete_elem(&syscall_start, &id);

	b = duration_bucket(dur);
	if (b < SYSCALL_HIST_BUCKETS)
		s->duration_hist[b]++;
	if (ctx->ret < 0)
		s->errors++;
	count_nr(id, ctx->id, ctx->ret, dur);
	return 0;
}

/* Follow the process tree: a new process forked by a target is a target. */
SEC("tp_btf/sched_process_fork")
int BPF_PROG(on_fork, struct task_struct *parent, struct task_struct *child)
{
	__u32 ptgid = parent->tgid;
	__u32 ctgid = child->tgid;
	__u8 one = 1;

	if (child->pid != ctgid) /* a new thread, not a new process */
		return 0;
	if (!is_target(ptgid))
		return 0;
	if (bpf_map_update_elem(&targets, &ctgid, &one, BPF_NOEXIST))
		return 0; /* full, or already known */
	emit(EV_TARGET_NEW, ctgid, ptgid, 0, child->comm);
	return 0;
}

SEC("tp_btf/sched_process_exit")
int BPF_PROG(on_exit, struct task_struct *p)
{
	__u32 tgid = p->tgid;
	__u64 id = ((__u64)tgid << 32) | (__u32)p->pid;

	if (!is_target(tgid))
		return 0;

	/* exit() never returns, so its sys_exit never fires. */
	bpf_map_delete_elem(&syscall_start, &id);

	/* signal->live counts live threads; 0 means the process is gone. */
	if (BPF_CORE_READ(p, signal, live.counter) != 0)
		return 0;
	bpf_map_delete_elem(&targets, &tgid);
	emit(EV_TARGET_EXIT, tgid, 0, p->exit_code, p->comm);
	return 0;
}
