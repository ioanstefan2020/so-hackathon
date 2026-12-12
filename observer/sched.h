/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Scheduler metrics (D2.2) on the user side: sum the per-CPU counters,
 * take this interval's delta and format the C1 fields. Pure logic, no
 * libbpf.
 */
#ifndef OBSERVER_SCHED_H
#define OBSERVER_SCHED_H

#include <stddef.h>
#include <linux/types.h>

#include "observer.h"

/* One target's scheduler numbers for one interval (C1 optional fields). */
struct sched_report {
	__u64 cpu_time_ns; /* cumulative since attach */
	double cpu_percent;
	__u64 voluntary;
	__u64 involuntary;
	__u64 delay_ns;
	__u64 delay_hist[SYSCALL_HIST_BUCKETS];
	__u64 off_blocked_ns;
	__u64 off_runnable_ns;
	__u64 migrations;
	long long threads; /* -1: not known, the key is left out */
};

/* Sum over CPUs; threads comes from the copy with the newest threads_ts. */
void sched_sum_percpu(const struct sched_stats *percpu, int ncpus,
		      struct sched_stats *total);

/* cpu_ns / interval_ns * 100; 0 when interval_ns is 0. */
double sched_cpu_percent(__u64 cpu_ns, __u64 interval_ns);

/*
 * This interval's report from two cumulative snapshots. cpu_now_ns and
 * cpu_prev_ns are the process's total CPU time (completed slices plus the
 * slices running at snapshot time), so a thread that never leaves its CPU
 * still counts. Counters below their previous value mean the key was
 * recreated: cur is taken whole. A negative CPU delta counts as 0.
 */
void sched_interval(const struct sched_stats *cur,
		    const struct sched_stats *prev, __u64 cpu_now_ns,
		    __u64 cpu_prev_ns, __u64 interval_ns,
		    struct sched_report *out);

/*
 * Append the C1 scheduler fields to buf at *off, starting with a comma:
 * ,"cpu_time_ms":..,"cpu_percent":..,...,"cpu_migrations":..[,"threads":..]
 * Returns 0, or -ENOSPC (nothing cut silently: the caller fails the line).
 */
int sched_append_json(char *buf, size_t len, size_t *off,
		      const struct sched_report *r);

#endif /* OBSERVER_SCHED_H */
