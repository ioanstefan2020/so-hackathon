// SPDX-License-Identifier: (GPL-2.0 OR BSD-3-Clause)
#include "vmlinux.h"
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>
#include <bpf/bpf_core_read.h>
#include "observer.h"
#include "buckets.h"
#include "msg_account.h"
#include "sched_account.h"
#include "culprit_account.h"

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
/* Scheduler state of each watched thread: tid -> state (D2.2). LRU, so a
 * missed cleanup can't fill it.
 */
struct {
	__uint(type, BPF_MAP_TYPE_LRU_HASH);
	__uint(max_entries, 16384);
	__type(key, __u32); /* tid */
	__type(value, struct sched_thread);
} sched_threads SEC(".maps");

/* Scheduler counters per process (D2.2). */
struct {
	__uint(type, BPF_MAP_TYPE_PERCPU_HASH);
	__uint(max_entries, OBSERVER_MAX_TARGETS);
	__type(key, __u32); /* tgid */
	__type(value, struct sched_stats);
} sched SEC(".maps");

/* Who held each CPU lately (D2.3): one slice history per CPU. */
struct {
	__uint(type, BPF_MAP_TYPE_PERCPU_ARRAY);
	__uint(max_entries, 1);
	__type(key, __u32);
	__type(value, struct cpu_slices);
} cpu_slices SEC(".maps");

/* Wait charged per (target, culprit process), per CPU (D2.3). User space
 * reads and deletes the keys every interval.
 */
struct {
	__uint(type, BPF_MAP_TYPE_PERCPU_HASH);
	__uint(max_entries, 4096);
	__type(key, struct culprit_key);
	__type(value, struct culprit_stats);
} culprits SEC(".maps");

struct {
	__uint(type, BPF_MAP_TYPE_RINGBUF);
	__uint(max_entries, 256 * 1024);
} events SEC(".maps");

/* Active recvfrom/read calls per thread (D2.5). */
struct {
	__uint(type, BPF_MAP_TYPE_LRU_HASH);
	__uint(max_entries, 16384);
	__type(key, __u32); /* tid */
	__type(value, struct msg_read_args);
} msg_reads SEC(".maps");

/* Per-message latency counters per process, per CPU (D2.5). */
struct {
	__uint(type, BPF_MAP_TYPE_PERCPU_HASH);
	__uint(max_entries, OBSERVER_MAX_TARGETS);
	__type(key, __u32); /* tgid */
	__type(value, struct msg_stats);
} msg_stats_map SEC(".maps");

/* Page-fault counters per process, per CPU (D2.4). */
struct {
	__uint(type, BPF_MAP_TYPE_PERCPU_HASH);
	__uint(max_entries, OBSERVER_MAX_TARGETS);
	__type(key, __u32); /* tgid */
	__type(value, struct mem_stats);
} mem_faults SEC(".maps");

/* Latest RSS members per process (D2.4). */
struct {
	__uint(type, BPF_MAP_TYPE_HASH);
	__uint(max_entries, OBSERVER_MAX_TARGETS);
	__type(key, __u32); /* tgid */
	__type(value, struct rss_stats);
} rss_map SEC(".maps");

/* Events lost because the ring buffer was full. */
__u64 events_dropped;
/* syscall_nrs updates lost because the map was full. */
__u64 syscall_nrs_dropped;
/* Interval number; user space bumps it before each read (for max_ns). */
__u64 epoch;
/* A wait longer than this gives a slow_wait event; 0: never. Set by user
 * space after load.
 */
__u64 slow_wait_ns;
/* culprits updates lost because the map was full. */
__u64 culprits_dropped;
/* Per-message latency config (D2.5): set by user space before load. */
const volatile __u32 msg_pkt_size;
const volatile __u32 msg_ts_offset;
const volatile __u64 msg_stale_ns = 1000000ULL;
/* Page size in bytes (D2.4): set by user space before load. */
const volatile __u64 obs_page_size = 4096ULL;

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
	__u32 tid = p->pid;
	__u64 id = ((__u64)tgid << 32) | tid;

	if (!is_target(tgid))
		return 0;

	/* exit() never returns, so its sys_exit never fires. */
	bpf_map_delete_elem(&syscall_start, &id);
	/* the thread's scheduler state (its last switch-out isn't recreated) */
	bpf_map_delete_elem(&sched_threads, &tid);
	bpf_map_delete_elem(&msg_reads, &tid);

	/* signal->live counts live threads; 0 means the process is gone. */
	if (BPF_CORE_READ(p, signal, live.counter) != 0)
		return 0;
	bpf_map_delete_elem(&targets, &tgid);
	emit(EV_TARGET_EXIT, tgid, 0, p->exit_code, p->comm);
	return 0;
}

/* ---- scheduler metrics (D2.2) ---- */

/* include/linux/sched.h; a #define, so not in BTF */
#define OBS_TASK_DEAD 0x80

static __always_inline struct sched_stats *tgid_sched(__u32 tgid)
{
	struct sched_stats zero = {};
	struct sched_stats *s;

	s = bpf_map_lookup_elem(&sched, &tgid);
	if (s)
		return s;
	bpf_map_update_elem(&sched, &tgid, &zero, BPF_NOEXIST);
	return bpf_map_lookup_elem(&sched, &tgid);
}

/* Feed one event of thread p to its state machine; add the result to its
 * process. A dead thread's last switch-out is counted, then forgotten.
 */
static __always_inline void sched_event(struct task_struct *p, __u32 ev,
					__u64 now, bool dead,
					struct sched_delta *out)
{
	__u32 tid = p->pid, tgid = p->tgid;
	struct sched_thread *t;
	struct sched_stats *s;
	struct sched_delta d;

	sched_zero_delta(out);

	t = bpf_map_lookup_elem(&sched_threads, &tid);
	if (!t) {
		struct sched_thread zero = {};

		if (dead)
			return;
		zero.tgid = tgid;
		bpf_map_update_elem(&sched_threads, &tid, &zero, BPF_NOEXIST);
		t = bpf_map_lookup_elem(&sched_threads, &tid);
		if (!t)
			return;
	}
	sched_account(t, ev, now, &d);

	s = tgid_sched(tgid);
	if (s) {
		s->cpu_ns += d.on_cpu_ns;
		s->voluntary += d.voluntary;
		s->involuntary += d.involuntary;
		s->off_blocked_ns += d.off_blocked_ns;
		s->off_runnable_ns += d.off_runnable_ns;
		if (d.has_delay) {
			__u32 b = duration_bucket(d.delay_ns);

			s->delay_ns += d.delay_ns;
			if (b < SYSCALL_HIST_BUCKETS)
				s->delay_hist[b]++;
		}
		s->threads = BPF_CORE_READ(p, signal, nr_threads);
		s->threads_ts = now;
	}
	if (dead)
		bpf_map_delete_elem(&sched_threads, &tid);
	*out = d;
}

/* ---- wait culprits (D2.3) ---- */

static __always_inline void emit_slow_wait(struct task_struct *p, __u64 wait,
					   __u32 culprit, const char *comm)
{
	struct observer_event *e;

	e = bpf_ringbuf_reserve(&events, sizeof(*e), 0);
	if (!e) {
		__sync_fetch_and_add(&events_dropped, 1);
		return;
	}
	e->type = EV_SLOW_WAIT;
	e->pid = p->tgid;
	e->ppid = 0;
	e->exit_status = 0;
	e->tid = p->pid;
	e->cpu = bpf_get_smp_processor_id();
	e->wait_ns = wait;
	e->culprit = culprit;
	e->pad = 0;
	culprit_copy_comm(e->comm, comm);
	bpf_ringbuf_submit(e, 0);
}

/* State of one charge_wait(), shared with its bpf_loop() callback. */
struct charge_ctx {
	__u64 ws, we;  /* the wait */
	__u64 best_ns; /* biggest single charge so far (0: none) */
	__u32 tgid;    /* the waiting target */
	__u32 best_tgid;
	__s32 best; /* its slot, -1: none */
	__u32 pad;
};

/* bpf_loop() body: charge history slot i of this CPU. Checked once by the
 * verifier, whatever the number of slots.
 */
static long charge_slot(__u64 i, void *data)
{
	struct charge_ctx *x = data;
	struct culprit_stats *v;
	struct cpu_slices *h;
	struct cpu_slice *s;
	struct culprit_key k;
	__u32 zero = 0;
	__u64 ns;

	h = bpf_map_lookup_elem(&cpu_slices, &zero);
	if (!h)
		return 1;
	s = &h->s[i & (CULPRIT_HIST - 1)];
	ns = culprit_slot_charge(s, x->ws, x->we);
	if (!ns)
		return 0;

	k.tgid = x->tgid;
	k.culprit = s->tgid;
	v = bpf_map_lookup_elem(&culprits, &k);
	if (!v) {
		struct culprit_stats fresh = {};

		bpf_map_update_elem(&culprits, &k, &fresh, BPF_NOEXIST);
		v = bpf_map_lookup_elem(&culprits, &k);
	}
	if (v) {
		v->wait_ns += ns;
		v->waits++;
		culprit_copy_comm(v->comm, s->comm);
	} else {
		__sync_fetch_and_add(&culprits_dropped, 1);
	}
	if (culprit_beats(ns, s->tgid, x->best_ns, x->best_tgid)) {
		x->best_ns = ns;
		x->best_tgid = s->tgid;
		x->best = i & (CULPRIT_HIST - 1);
	}
	return 0;
}

/* Target thread p waited on this CPU from ws to we: charge whoever held it. */
static __always_inline void charge_wait(struct task_struct *p,
					const struct cpu_slices *h, __u64 ws,
					__u64 we)
{
	struct charge_ctx x = {
		.ws = ws,
		.we = we,
		.tgid = p->tgid,
		.best = -1,
	};
	__u64 limit = slow_wait_ns;

	bpf_loop(CULPRIT_HIST, charge_slot, &x, 0);
	/* contract C1: a slow_wait names its culprit, so none without one */
	if (limit && we - ws > limit && x.best >= 0)
		emit_slow_wait(p, we - ws, x.best_tgid,
			       h->s[x.best & (CULPRIT_HIST - 1)].comm);
}

SEC("tp_btf/sched_switch")
int BPF_PROG(on_switch, bool preempt, struct task_struct *prev,
	     struct task_struct *next, unsigned int prev_state)
{
	__u64 now = bpf_ktime_get_ns();
	char comm[OBSERVER_COMM_LEN];
	struct sched_delta d;
	struct cpu_slices *h;
	__u32 zero = 0;

	/* TASK_RUNNING (0) when switched out: preempted, still runnable */
	if (is_target(prev->tgid))
		sched_event(prev,
			    prev_state == 0 ? SCHED_EV_PREEMPT : SCHED_EV_BLOCK,
			    now, prev_state & OBS_TASK_DEAD, &d);

	/* Every switch, any process: remember who held this CPU until now. */
	h = bpf_map_lookup_elem(&cpu_slices, &zero);
	if (h) {
		bpf_probe_read_kernel(comm, sizeof(comm), prev->comm);
		culprit_record(h, prev->tgid, comm, now);
	}

	if (is_target(next->tgid)) {
		sched_event(next, SCHED_EV_SWITCH_IN, now, false, &d);
		if (d.has_delay && h && d.delay_ns <= now)
			charge_wait(next, h, now - d.delay_ns, now);
	}
	return 0;
}

static __always_inline int on_wake(struct task_struct *p)
{
	struct sched_delta d;

	if (is_target(p->tgid))
		sched_event(p, SCHED_EV_WAKEUP, bpf_ktime_get_ns(), false, &d);
	return 0;
}

SEC("tp_btf/sched_wakeup")
int BPF_PROG(on_wakeup, struct task_struct *p)
{
	return on_wake(p);
}

SEC("tp_btf/sched_wakeup_new")
int BPF_PROG(on_wakeup_new, struct task_struct *p)
{
	return on_wake(p);
}

SEC("tp_btf/sched_migrate_task")
int BPF_PROG(on_migrate, struct task_struct *p, int dest_cpu)
{
	struct sched_stats *s;

	if (!is_target(p->tgid))
		return 0;
	s = tgid_sched(p->tgid);
	if (s)
		s->migrations++;
	return 0;
}

/* ---- per-message latency (D2.5) ---- */

static __always_inline struct msg_stats *tgid_msg_stats(__u32 tgid)
{
	struct msg_stats zero = {};
	struct msg_stats *s;

	s = bpf_map_lookup_elem(&msg_stats_map, &tgid);
	if (s)
		return s;
	bpf_map_update_elem(&msg_stats_map, &tgid, &zero, BPF_NOEXIST);
	return bpf_map_lookup_elem(&msg_stats_map, &tgid);
}

struct msg_loop_ctx {
	__u64 buf;
	__u64 now;
	__u64 cur_epoch;
	__u32 tgid;
	__u32 pkt_size;
	__u32 ts_offset;
	__u32 pad;
};

static long msg_parse_pkt(__u64 i, void *data)
{
	struct msg_loop_ctx *x = data;
	struct msg_timespec ts;
	struct msg_stats *s;
	__u64 off, lat_ns, us;
	__u32 b;

	off = msg_packet_ts_offset((__u32)i, x->pkt_size, x->ts_offset);
	if (bpf_probe_read_user(&ts, sizeof(ts), (const void *)(x->buf + off)))
		return 0;
	if (!msg_timespec_latency(x->now, ts.tv_sec, ts.tv_nsec, &lat_ns))
		return 0;

	s = tgid_msg_stats(x->tgid);
	if (!s)
		return 1;

	us = msg_ns_to_us(lat_ns);
	b = msg_log2_bucket(us);
	s->count++;
	if (lat_ns > msg_stale_ns)
		s->stale++;
	if (b < MSG_HIST_BUCKETS)
		s->hist[b]++;
	if (s->max_epoch != x->cur_epoch) {
		s->max_epoch = x->cur_epoch;
		s->max_ns = lat_ns;
	} else if (lat_ns > s->max_ns) {
		s->max_ns = lat_ns;
	}
	return 0;
}

static __always_inline void msg_enter(__u64 buf, __u64 len)
{
	__u64 id = bpf_get_current_pid_tgid();
	__u32 tgid = id >> 32;
	__u32 tid = (__u32)id;
	struct msg_read_args args = {
		.buf = buf,
		.len = len,
	};

	if (!is_target(tgid) || !buf)
		return;
	bpf_map_update_elem(&msg_reads, &tid, &args, BPF_ANY);
}

static __always_inline void msg_exit(long ret)
{
	__u64 id = bpf_get_current_pid_tgid();
	__u32 tgid = id >> 32;
	__u32 tid = (__u32)id;
	struct msg_read_args *args;
	struct msg_read_args copy;
	struct msg_loop_ctx lctx;
	__u32 npkts;

	if (!is_target(tgid))
		return;
	args = bpf_map_lookup_elem(&msg_reads, &tid);
	if (!args)
		return;
	copy = *args;
	bpf_map_delete_elem(&msg_reads, &tid);

	if (ret <= 0 || !copy.buf)
		return;
	npkts = msg_packet_count((__u64)ret, msg_pkt_size, msg_ts_offset);
	if (npkts == 0 || npkts > MSG_MAX_PKTS_PER_READ)
		return;

	lctx.buf = copy.buf;
	lctx.now = bpf_ktime_get_ns();
	lctx.cur_epoch = epoch;
	lctx.tgid = tgid;
	lctx.pkt_size = msg_pkt_size;
	lctx.ts_offset = msg_ts_offset;
	lctx.pad = 0;
	bpf_loop(npkts, msg_parse_pkt, &lctx, 0);
}

SEC("tracepoint/syscalls/sys_enter_recvfrom")
int on_enter_recvfrom(struct trace_event_raw_sys_enter *ctx)
{
	msg_enter(ctx->args[1], ctx->args[2]);
	return 0;
}

SEC("tracepoint/syscalls/sys_exit_recvfrom")
int on_exit_recvfrom(struct trace_event_raw_sys_exit *ctx)
{
	msg_exit(ctx->ret);
	return 0;
}

SEC("tracepoint/syscalls/sys_enter_read")
int on_enter_read(struct trace_event_raw_sys_enter *ctx)
{
	msg_enter(ctx->args[1], ctx->args[2]);
	return 0;
}

SEC("tracepoint/syscalls/sys_exit_read")
int on_exit_read(struct trace_event_raw_sys_exit *ctx)
{
	msg_exit(ctx->ret);
	return 0;
}

/* ---- page faults and RSS (D2.4) ---- */

static __always_inline struct mem_stats *tgid_mem(__u32 tgid)
{
	struct mem_stats zero = {};
	struct mem_stats *s;

	s = bpf_map_lookup_elem(&mem_faults, &tgid);
	if (s)
		return s;
	bpf_map_update_elem(&mem_faults, &tgid, &zero, BPF_NOEXIST);
	return bpf_map_lookup_elem(&mem_faults, &tgid);
}

static __always_inline struct rss_stats *tgid_rss(__u32 tgid)
{
	struct rss_stats zero = {};
	struct rss_stats *r;

	r = bpf_map_lookup_elem(&rss_map, &tgid);
	if (r)
		return r;
	bpf_map_update_elem(&rss_map, &tgid, &zero, BPF_NOEXIST);
	return bpf_map_lookup_elem(&rss_map, &tgid);
}

static __always_inline void seed_rss_from_mm(struct rss_stats *r,
					     struct mm_struct *mm)
{
	__s64 filep, anonp, shmemp;

	if (!mm) {
		r->seen = 1;
		return;
	}
	filep = BPF_CORE_READ(mm, rss_stat[MM_FILEPAGES].count);
	anonp = BPF_CORE_READ(mm, rss_stat[MM_ANONPAGES].count);
	shmemp = BPF_CORE_READ(mm, rss_stat[MM_SHMEMPAGES].count);
	r->members[MM_FILEPAGES] = filep > 0 ? (__u64)filep * obs_page_size : 0;
	r->members[MM_ANONPAGES] = anonp > 0 ? (__u64)anonp * obs_page_size : 0;
	r->members[MM_SHMEMPAGES] =
		shmemp > 0 ? (__u64)shmemp * obs_page_size : 0;
	r->seen = 1;
}

SEC("fexit/handle_mm_fault")
int BPF_PROG(on_mm_fault, struct vm_area_struct *vma, unsigned long address,
	     unsigned int flags, struct pt_regs *regs, vm_fault_t ret)
{
	__u32 tgid = bpf_get_current_pid_tgid() >> 32;
	struct mem_stats *s;

	(void)vma;
	(void)address;
	(void)regs;
	if (!is_target(tgid))
		return 0;
	if (ret & (VM_FAULT_OOM | VM_FAULT_SIGBUS | VM_FAULT_SIGSEGV |
		   VM_FAULT_HWPOISON | VM_FAULT_HWPOISON_LARGE))
		return 0;
	if ((ret & VM_FAULT_RETRY) && !(ret & VM_FAULT_MAJOR))
		return 0;
	if ((flags & FAULT_FLAG_TRIED) && !(ret & VM_FAULT_MAJOR))
		return 0;
	s = tgid_mem(tgid);
	if (!s)
		return 0;
	if (ret & VM_FAULT_MAJOR)
		s->major_faults++;
	else
		s->minor_faults++;
	return 0;
}

SEC("tracepoint/kmem/rss_stat")
int on_rss_stat(struct trace_event_raw_rss_stat *ctx)
{
	__u32 tgid = bpf_get_current_pid_tgid() >> 32;
	__u32 m = (__u32)ctx->member;
	struct rss_stats *r;

	if (!ctx->curr || !is_target(tgid))
		return 0;
	if (m >= RSS_MEMBERS || m == MM_SWAPENTS)
		return 0;
	r = tgid_rss(tgid);
	if (!r)
		return 0;
	if (!r->seen) {
		struct task_struct *task =
			(struct task_struct *)bpf_get_current_task();

		seed_rss_from_mm(r, BPF_CORE_READ(task, mm));
	}
	r->members[m] = ctx->size > 0 ? (__u64)ctx->size : 0;
	r->seen = 1;
	return 0;
}

SEC("iter/task")
int seed_rss(struct bpf_iter__task *ctx)
{
	struct task_struct *task = ctx->task;
	struct rss_stats *r;
	__u32 tgid;

	if (!task)
		return 0;
	tgid = task->tgid;
	if (task->pid != tgid || !is_target(tgid))
		return 0;
	r = tgid_rss(tgid);
	if (!r || r->seen)
		return 0;
	seed_rss_from_mm(r, task->mm);
	return 0;
}
