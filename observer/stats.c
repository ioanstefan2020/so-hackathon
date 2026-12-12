// SPDX-License-Identifier: GPL-2.0
#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "stats.h"

void stats_add(struct syscall_stats *dst, const struct syscall_stats *src)
{
	int b;

	for (b = 0; b < SYSCALL_HIST_BUCKETS; b++)
		dst->duration_hist[b] += src->duration_hist[b];
	dst->errors += src->errors;
	dst->unmatched_exits += src->unmatched_exits;
	dst->start_failures += src->start_failures;
}

static __u64 sub_clamp(__u64 a, __u64 b)
{
	return a >= b ? a - b : 0;
}

void stats_sub(struct syscall_stats *dst, const struct syscall_stats *src)
{
	int b;

	for (b = 0; b < SYSCALL_HIST_BUCKETS; b++)
		dst->duration_hist[b] =
			sub_clamp(dst->duration_hist[b], src->duration_hist[b]);
	dst->errors = sub_clamp(dst->errors, src->errors);
	dst->unmatched_exits =
		sub_clamp(dst->unmatched_exits, src->unmatched_exits);
	dst->start_failures =
		sub_clamp(dst->start_failures, src->start_failures);
}

void stats_sum_percpu(const struct syscall_stats *percpu, int ncpus,
		      struct syscall_stats *total)
{
	int cpu;

	memset(total, 0, sizeof(*total));
	for (cpu = 0; cpu < ncpus; cpu++)
		stats_add(total, &percpu[cpu]);
}

__u64 stats_syscall_count(const struct syscall_stats *s)
{
	__u64 n = 0;
	int b;

	for (b = 0; b < SYSCALL_HIST_BUCKETS; b++)
		n += s->duration_hist[b];
	return n;
}

/* Append to buf at *off; returns -ENOSPC if the text didn't fit. */
static int append(char *buf, size_t len, size_t *off, const char *fmt, ...)
{
	va_list ap;
	int n;

	va_start(ap, fmt);
	n = vsnprintf(buf + *off, len - *off, fmt, ap);
	va_end(ap);
	if (n < 0 || (size_t)n >= len - *off)
		return -ENOSPC;
	*off += n;
	return 0;
}

int format_sample(char *buf, size_t len, const struct sample_meta *m,
		  const struct syscall_stats *s)
{
	size_t off = 0;
	int b;

	if (!buf || len == 0)
		return -ENOSPC;

	if (append(buf, len, &off,
		   "{\"v\":1,\"timestamp\":%lld,\"ts_ms\":%lld,",
		   m->ts_ms / 1000, m->ts_ms) ||
	    append(buf, len, &off, "\"event\":\"sample\",\"pid\":%d,",
		   m->pid) ||
	    append(buf, len, &off, "\"interval_ms\":%lld,", m->interval_ms) ||
	    append(buf, len, &off, "\"syscall_count\":%llu,",
		   (unsigned long long)stats_syscall_count(s)) ||
	    append(buf, len, &off, "\"syscall_errors\":%llu,",
		   (unsigned long long)s->errors) ||
	    append(buf, len, &off, "\"unmatched_exits\":%llu,",
		   (unsigned long long)s->unmatched_exits) ||
	    append(buf, len, &off, "\"start_failures\":%llu,",
		   (unsigned long long)s->start_failures) ||
	    append(buf, len, &off, "\"syscall_duration_histogram\":["))
		return -ENOSPC;

	for (b = 0; b < SYSCALL_HIST_BUCKETS; b++)
		if (append(buf, len, &off, "%s%llu", b ? "," : "",
			   (unsigned long long)s->duration_hist[b]))
			return -ENOSPC;

	if (append(buf, len, &off, "]}\n"))
		return -ENOSPC;
	return (int)off;
}
