/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Per-thread scheduler state machine. Shared by observer.bpf.c (which feeds
 * it sched_switch / sched_wakeup events) and the unit tests, so the kernel
 * and the tests run the same code.
 *
 * A thread is in one of three states once seen:
 *
 *	ON_CPU --preempt--> RUNNABLE --switch-in--> ON_CPU
 *	ON_CPU --block----> BLOCKED --wakeup--> RUNNABLE --switch-in--> ON_CPU
 *
 * Each event returns what to add to the thread's process totals: on-CPU
 * time, runnable delay (ready, waiting for a CPU), off-CPU time split into
 * blocked vs runnable, and the switch kind.
 *
 * The includer provides __u32/__u64 (vmlinux.h in BPF, <linux/types.h> in
 * user space).
 */
#ifndef OBSERVER_SCHED_ACCOUNT_H
#define OBSERVER_SCHED_ACCOUNT_H

#ifndef __bpf__
#include <sys/cdefs.h> /* __always_inline in user space */
#endif

enum sched_state {
	SCHED_UNKNOWN = 0, /* never seen: a zeroed map value */
	SCHED_ON_CPU = 1,
	SCHED_BLOCKED = 2,
	SCHED_RUNNABLE = 3,
};

enum sched_event {
	SCHED_EV_SWITCH_IN = 1, /* got a CPU */
	SCHED_EV_PREEMPT = 2,	/* switched out while still runnable */
	SCHED_EV_BLOCK = 3,	/* switched out to sleep / wait */
	SCHED_EV_WAKEUP = 4,	/* made runnable (sched_wakeup[_new]) */
};

struct sched_thread {
	__u64 last_ts;	      /* newest event applied; older ones are ignored */
	__u64 on_since;	      /* ON_CPU: when it got the CPU */
	__u64 off_since;      /* off CPU since (0: unknown) */
	__u64 runnable_since; /* RUNNABLE: since when */
	__u32 state;	      /* enum sched_state */
	__u32 tgid;	      /* owning process, for user space */
};

struct sched_delta {
	__u64 on_cpu_ns;
	__u64 delay_ns; /* runnable delay that just ended (if has_delay) */
	__u64 off_blocked_ns;
	__u64 off_runnable_ns;
	__u32 voluntary;
	__u32 involuntary;
	__u32 has_delay;
	__u32 pad;
};

/* STUB until the tests are locked (D2.2). */
static __always_inline void sched_account(struct sched_thread *t, __u32 ev,
					  __u64 now, struct sched_delta *d)
{
	(void)t;
	(void)ev;
	(void)now;
	__builtin_memset(d, 0, sizeof(*d));
}

static __always_inline __u64 sched_inflight_ns(const struct sched_thread *t,
					       __u64 now)
{
	(void)t;
	(void)now;
	return 0;
}

#endif /* OBSERVER_SCHED_ACCOUNT_H */
