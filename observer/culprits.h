/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Wait culprits (D2.3) on the user side: merge the per-CPU charges, keep
 * the top 5 and format "wait_culprits" and "slow_wait" (contract C1).
 * Pure logic, no libbpf.
 */
#ifndef OBSERVER_CULPRITS_H
#define OBSERVER_CULPRITS_H

#include <stddef.h>
#include <linux/types.h>

#include "observer.h"

/* Entries in wait_culprits. */
#define CULPRIT_TOP_N 5

/* One culprit process of one target, for one interval. */
struct culprit_entry {
	__u32 pid; /* culprit tgid; the target's own pid: self-contention */
	__u32 cpu; /* the CPU where it took the most wait */
	__u64 wait_ns;
	__u64 cpu_wait_ns; /* wait on that CPU (picks cpu when merging) */
	char comm[OBSERVER_COMM_LEN]; /* NUL-terminated */
};

/*
 * Add wait_ns on cpu for culprit pid to tab[0..n). The same pid is merged:
 * wait summed; cpu and comm come from the bigger contribution on one CPU.
 * comm need not be NUL-terminated (at most OBSERVER_COMM_LEN bytes read).
 * wait_ns 0 adds nothing. Returns the new n, or -ENOSPC if a new pid
 * doesn't fit in cap (tab unchanged).
 */
int culprit_add(struct culprit_entry *tab, int n, int cap, __u32 pid, __u32 cpu,
		__u64 wait_ns, const char *comm);

/*
 * Add one culprits map value (ncpus per-CPU copies, index = CPU) for
 * culprit pid. Returns the new n or -ENOSPC.
 */
int culprit_add_percpu(struct culprit_entry *tab, int n, int cap, __u32 pid,
		       const struct culprit_stats *percpu, int ncpus);

/*
 * Sort by wait_ns desc, then pid asc; keep the first top_n. Returns the
 * number kept.
 */
int culprit_top(struct culprit_entry *e, int n, int top_n);

/*
 * Append ,"wait_culprits":[{"pid":..,"comm":"..","cpu":..,"wait_ms":..}]
 * to buf at *off (comm JSON-escaped, wait_ms with 3 decimals). n 0 gives
 * []. Returns 0 or -ENOSPC.
 */
int culprit_append_json(char *buf, size_t len, size_t *off,
			const struct culprit_entry *e, int n);

/* One slow_wait event, as read from the ring buffer. */
struct slow_wait {
	int pid; /* target tgid */
	int tid;
	int cpu;
	__u64 wait_ns;
	int culprit; /* tgid; <= 0: none found, "culprit" is left out */
	char comm[OBSERVER_COMM_LEN]; /* culprit comm, need not be terminated */
};

/*
 * C1 "slow_wait" line, ending in '\n':
 * {..,"event":"slow_wait","pid":..,"tid":..,"cpu":..,"wait_us":..,
 *  "culprit":{"pid":..,"comm":".."}}
 * wait_us is rounded down. Returns the length or -ENOSPC.
 */
int format_slow_wait(char *buf, size_t len, long long ts_ms,
		     const struct slow_wait *w);

#endif /* OBSERVER_CULPRITS_H */
