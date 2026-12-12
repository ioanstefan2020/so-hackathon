/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Per-syscall breakdown (C1 "syscalls_top"): which syscalls, how many, how
 * long. Pure logic, no libbpf.
 */
#ifndef OBSERVER_SYSCALL_TOP_H
#define OBSERVER_SYSCALL_TOP_H

#include <stddef.h>
#include <linux/types.h>

#include "observer.h"

/* Syscall numbers tracked per target (x86_64 tops out around 470). */
#define SC_MAX_NR 512
/* Entries in syscalls_top. */
#define SC_TOP_N 8

/* Totals of one syscall nr, summed over CPUs. */
struct sc_counts {
	__u64 count;
	__u64 errors;
	__u64 total_ns;
	__u64 max_ns; /* longest call in the current interval only */
};

struct sc_top_entry {
	__u32 nr;
	__u64 count;
	__u64 errors;
	__u64 total_ns;
	__u64 max_ns;
};

/*
 * Sum one map value over CPUs. max_ns is the max over the CPUs whose
 * max_epoch == epoch (the interval that just ended), not a sum.
 */
void sc_sum_percpu(const struct syscall_nr_stats *percpu, int ncpus,
		   __u64 epoch, struct sc_counts *out);

/*
 * This interval's activity: cur - prev for every nr (arrays of SC_MAX_NR).
 * A counter below its previous value means the key was recreated, so cur
 * is taken whole. max_ns is capped at the entry's total_ns. Writes up to
 * cap entries with count > 0; returns how many.
 */
int sc_interval(const struct sc_counts *cur, const struct sc_counts *prev,
		struct sc_top_entry *out, int cap);

/*
 * Sort by total_ns desc, then count desc, then nr asc; keep the first
 * top_n. Returns the number kept.
 */
int sc_top(struct sc_top_entry *e, int n, int top_n);

/* Name of syscall nr ("read"), or "sys_<nr>" written into buf. */
const char *syscall_name(__u32 nr, char *buf, size_t len);

#endif /* OBSERVER_SYSCALL_TOP_H */
