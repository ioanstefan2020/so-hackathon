/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Per-message latency aggregation and C1 "msg" JSON formatting (D2.5).
 * Pure logic, no libbpf.
 */
#ifndef OBSERVER_MSG_LATENCY_H
#define OBSERVER_MSG_LATENCY_H

#include <stddef.h>
#include <linux/types.h>

#include "observer.h"

struct msg_report {
	__u64 count;
	__u64 p50_us;
	__u64 p99_us;
	__u64 max_us;
	double stale_ratio;
};

/*
 * Sum percpu[0..ncpus-1] into total. max_ns is the max over CPUs whose
 * max_epoch == epoch; total->max_epoch is set to epoch.
 */
void msg_sum_percpu(const struct msg_stats *percpu, int ncpus, __u64 epoch,
		    struct msg_stats *total);

/* Estimate pct (0..100) percentile in microseconds from a log2 histogram. */
__u64 msg_hist_percentile(const __u64 *hist, unsigned int pct);

/* Fraction of messages exceeding the stale threshold (clamped to [0, 1]). */
double msg_stale_ratio(__u64 stale, __u64 count);

/*
 * Compute this interval's msg_report from cumulative snapshots cur and prev.
 * Handles map reset underflow and guarantees 0 <= p50_us <= p99_us <= max_us.
 */
void msg_interval(const struct msg_stats *cur, const struct msg_stats *prev,
		  struct msg_report *out);

/*
 * Append ,"msg":{"count":..,"p50_us":..,"p99_us":..,"max_us":..,"stale_ratio":..}
 * to buf at *off. Returns 0 or -ENOSPC.
 */
int msg_append_json(char *buf, size_t len, size_t *off,
		    const struct msg_report *r);

#endif /* OBSERVER_MSG_LATENCY_H */
