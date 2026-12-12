/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Memory and page-fault metrics on the user side (D2.4): sum per-CPU fault
 * counters, compute interval deltas, compute RSS from FILE+ANON+SHMEM
 * members, and format C1 JSON fields. Pure logic, no libbpf.
 */
#ifndef OBSERVER_MEM_H
#define OBSERVER_MEM_H

#include <stddef.h>
#include <linux/types.h>

#include "observer.h"

struct mem_report {
	__u64 page_faults;
	__u64 minor_page_faults;
	__u64 major_page_faults;
	long long rss_bytes; /* -1: not measured yet, key omitted */
};

/* Sum per-CPU fault counters into total (overwritten). */
void mem_sum_percpu(const struct mem_stats *percpu, int ncpus,
		    struct mem_stats *total);

/*
 * Total RSS in bytes: FILE (0) + ANON (1) + SHMEM (3), excluding SWAPENTS (2).
 * Returns -1 if rss is NULL or not yet seen.
 */
long long mem_rss_bytes(const struct rss_stats *rss);

/*
 * Compute interval deltas from cur and prev fault snapshots, plus rss_bytes.
 * Underflow (e.g. map reset) treats cur as the interval delta.
 */
void mem_interval(const struct mem_stats *cur, const struct mem_stats *prev,
		  const struct rss_stats *rss, struct mem_report *out);

/*
 * Append ,"page_faults":..,"minor_page_faults":..,"major_page_faults":..
 * [,"rss_bytes":..] to buf at *off. Returns 0 or -ENOSPC.
 */
int mem_append_json(char *buf, size_t len, size_t *off,
		    const struct mem_report *r);

#endif /* OBSERVER_MEM_H */
