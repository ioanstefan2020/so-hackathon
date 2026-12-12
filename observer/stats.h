/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Pure user-space logic for syscall stats: sums, deltas and the C1 sample
 * line (docs/CONTRACTS.md). No libbpf here, so it is unit-tested without root.
 */
#ifndef OBSERVER_STATS_H
#define OBSERVER_STATS_H

#include <stddef.h>
#include <linux/types.h>

#include "observer.h"
#include "culprits.h"
#include "mem.h"
#include "msg_latency.h"
#include "sched.h"
#include "syscall_top.h"

/* What a sample line says besides the counters. */
struct sample_meta {
	long long ts_ms;       /* Unix time, ms */
	int pid;	       /* target tgid */
	long long interval_ms; /* real length of the interval */
};

/* dst += src, every field. */
void stats_add(struct syscall_stats *dst, const struct syscall_stats *src);

/* dst -= src, every field; a field where dst < src (map reset) becomes 0. */
void stats_sub(struct syscall_stats *dst, const struct syscall_stats *src);

/* total = sum of percpu[0..ncpus-1]. total is overwritten, not added to. */
void stats_sum_percpu(const struct syscall_stats *percpu, int ncpus,
		      struct syscall_stats *total);

/* Completed syscalls = sum of the duration histogram. */
__u64 stats_syscall_count(const struct syscall_stats *s);

/*
 * Write one C1 "sample" line, ending in '\n', NUL-terminated, into buf.
 * Returns the length without the NUL, or -ENOSPC if it doesn't fit (buf
 * content is then unspecified; nothing is silently cut).
 */
int format_sample(char *buf, size_t len, const struct sample_meta *m,
		  const struct syscall_stats *s);

/*
 * format_sample() plus "syscalls_top" (ntop entries, already sorted).
 * ntop < 0 leaves the key out (not measured); 0 gives [].
 */
int format_sample_top(char *buf, size_t len, const struct sample_meta *m,
		      const struct syscall_stats *s,
		      const struct sc_top_entry *top, int ntop);

/*
 * C1 "observer_start" line. pid is pids[0]; kernel is JSON-escaped.
 * Returns the length, -EINVAL if npids < 1, or -ENOSPC if it doesn't fit.
 */
/*
 * format_sample_top plus the scheduler fields (D2.2) when sched isn't NULL.
 * Same return values.
 */
int format_sample_full(char *buf, size_t len, const struct sample_meta *m,
		       const struct syscall_stats *s,
		       const struct sc_top_entry *top, int ntop,
		       const struct sched_report *sched);

/*
 * format_sample_full plus "wait_culprits" (D2.3): nculprits entries,
 * already sorted and cut to the top 5. nculprits < 0 leaves the key out.
 * Same return values.
 */
int format_sample_all(char *buf, size_t len, const struct sample_meta *m,
		      const struct syscall_stats *s,
		      const struct sc_top_entry *top, int ntop,
		      const struct sched_report *sched,
		      const struct culprit_entry *culprits, int nculprits);

/*
 * format_sample_all plus "msg" (D2.5) when msg is not NULL.
 * Same return values.
 */
int format_sample_msg(char *buf, size_t len, const struct sample_meta *m,
		      const struct syscall_stats *s,
		      const struct sc_top_entry *top, int ntop,
		      const struct sched_report *sched,
		      const struct culprit_entry *culprits, int nculprits,
		      const struct msg_report *msg);

/*
 * format_sample_msg plus page faults and RSS (D2.4) when mem is not NULL.
 * Same return values.
 */
int format_sample_mem(char *buf, size_t len, const struct sample_meta *m,
		      const struct syscall_stats *s,
		      const struct sc_top_entry *top, int ntop,
		      const struct sched_report *sched,
		      const struct culprit_entry *culprits, int nculprits,
		      const struct msg_report *msg,
		      const struct mem_report *mem);

/* Append s as a JSON string (quotes included, escaped). 0 or -ENOSPC. */
int json_append_str(char *buf, size_t len, size_t *off, const char *s);

int format_observer_start(char *buf, size_t len, long long ts_ms,
			  const int *pids, int npids, unsigned int interval_ms,
			  const char *kernel);

/*
 * C1 "target_exit" line. exit_code < 0 means unknown (key left out);
 * signal > 0 adds "signal" (exit_code is then 128 + signal by convention).
 * Returns the length or -ENOSPC.
 */
int format_target_exit(char *buf, size_t len, long long ts_ms, int pid,
		       int exit_code, int signal);

#endif /* OBSERVER_STATS_H */
