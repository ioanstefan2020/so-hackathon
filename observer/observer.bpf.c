// SPDX-License-Identifier: GPL-2.0 OR BSD-3-Clause
#include "vmlinux.h"
#include <bpf/bpf_helpers.h>
#include "observer.h"
#include "buckets.h"

char LICENSE[] SEC("license") = "Dual BSD/GPL";

const volatile __u32 target_tgid;

/* Syscall entry time per thread */
struct {
	__uint(type, BPF_MAP_TYPE_HASH);
	__uint(max_entries, 16384);
	__type(key, __u64);   /* pid_tgid */
	__type(value, __u64); /* entry time, ns */
} syscall_start SEC(".maps");

struct {
	__uint(type, BPF_MAP_TYPE_PERCPU_ARRAY);
	__uint(max_entries, 1);
	__type(key, __u32);
	__type(value, struct syscall_stats);
} stats SEC(".maps");

static __always_inline bool is_target(__u64 pid_tgid)
{
	return (pid_tgid >> 32) == target_tgid;
}

static __always_inline struct syscall_stats *this_cpu_stats(void)
{
	__u32 zero = 0;

	return bpf_map_lookup_elem(&stats, &zero);
}

SEC("tracepoint/raw_syscalls/sys_enter")
int on_sys_enter(void *ctx)
{
	__u64 id = bpf_get_current_pid_tgid();
	struct syscall_stats *s;
	__u64 ts;

	if (!is_target(id))
		return 0;

	ts = bpf_ktime_get_ns();
	if (bpf_map_update_elem(&syscall_start, &id, &ts, BPF_ANY)) {
		s = this_cpu_stats();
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

	if (!is_target(id))
		return 0;

	now = bpf_ktime_get_ns();
	s = this_cpu_stats();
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
	return 0;
}

SEC("tracepoint/sched/sched_process_exit")
int on_thread_exit(void *ctx)
{
	__u64 id = bpf_get_current_pid_tgid();

	/* Runs in the exiting thread; drop its pending entry (exit() never
	 * returns, so its sys_exit never fires).
	 */
	if (is_target(id))
		bpf_map_delete_elem(&syscall_start, &id);
	return 0;
}
