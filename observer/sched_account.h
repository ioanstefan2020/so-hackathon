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

enum sched_thread_state {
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
	__u32 state;	      /* enum sched_thread_state */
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

static __always_inline void sched_zero_delta(struct sched_delta *d)
{
	d->on_cpu_ns = 0;
	d->delay_ns = 0;
	d->off_blocked_ns = 0;
	d->off_runnable_ns = 0;
	d->voluntary = 0;
	d->involuntary = 0;
	d->has_delay = 0;
	d->pad = 0;
}

static __always_inline void sched_switch_out(struct sched_thread *t, __u64 now,
					     struct sched_delta *d, int preempt)
{
	if (t->state == SCHED_ON_CPU && now >= t->on_since)
		d->on_cpu_ns = now - t->on_since;
	t->off_since = now;
	if (preempt) {
		d->involuntary = 1;
		t->state = SCHED_RUNNABLE;
		t->runnable_since = now;
	} else {
		d->voluntary = 1;
		t->state = SCHED_BLOCKED;
		t->runnable_since = 0;
	}
}

static __always_inline void sched_switch_in(struct sched_thread *t, __u64 now,
					    struct sched_delta *d)
{
	if (t->state == SCHED_RUNNABLE && t->runnable_since &&
	    now >= t->runnable_since) {
		d->delay_ns = now - t->runnable_since;
		d->has_delay = 1;
		d->off_runnable_ns = d->delay_ns;
		if (t->off_since && t->off_since <= t->runnable_since)
			d->off_blocked_ns = t->runnable_since - t->off_since;
	} else if (t->state == SCHED_BLOCKED && t->off_since &&
		   now >= t->off_since) {
		/* the wakeup was missed: all of it counts as blocked */
		d->off_blocked_ns = now - t->off_since;
	}
	t->state = SCHED_ON_CPU;
	t->on_since = now;
	t->off_since = 0;
	t->runnable_since = 0;
}

/*
 * Apply one event at time now (ns) to t and write what it adds into d.
 * An event older than the last one applied is ignored (d stays zero, t
 * unchanged). A wakeup for a thread that isn't blocked changes nothing.
 * A thread seen for the first time starts timing from this event: nothing
 * before it is counted, except that its switch is.
 */
static __always_inline void sched_account(struct sched_thread *t, __u32 ev,
					  __u64 now, struct sched_delta *d)
{
	sched_zero_delta(d);
	if (now < t->last_ts)
		return;
	t->last_ts = now;

	switch (ev) {
	case SCHED_EV_SWITCH_IN:
		sched_switch_in(t, now, d);
		break;
	case SCHED_EV_PREEMPT:
		sched_switch_out(t, now, d, 1);
		break;
	case SCHED_EV_BLOCK:
		sched_switch_out(t, now, d, 0);
		break;
	case SCHED_EV_WAKEUP:
		if (t->state == SCHED_BLOCKED || t->state == SCHED_UNKNOWN) {
			t->state = SCHED_RUNNABLE;
			t->runnable_since = now;
		}
		break;
	}
}

/* CPU time of the slice running right now (0 if not on a CPU). */
static __always_inline __u64 sched_inflight_ns(const struct sched_thread *t,
					       __u64 now)
{
	if (t->state != SCHED_ON_CPU || now < t->on_since)
		return 0;
	return now - t->on_since;
}

#endif /* OBSERVER_SCHED_ACCOUNT_H */
