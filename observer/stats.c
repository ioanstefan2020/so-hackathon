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
	return format_sample_top(buf, len, m, s, NULL, -1);
}

static int append_top(char *buf, size_t len, size_t *off,
		      const struct sc_top_entry *top, int ntop)
{
	char name[32];
	int i;

	if (append(buf, len, off, ",\"syscalls_top\":["))
		return -ENOSPC;
	for (i = 0; i < ntop; i++) {
		const struct sc_top_entry *e = &top[i];

		if (append(buf, len, off, "%s{\"name\":\"%s\",\"nr\":%u,",
			   i ? "," : "",
			   syscall_name(e->nr, name, sizeof(name)), e->nr) ||
		    append(buf, len, off, "\"count\":%llu,\"errors\":%llu,",
			   (unsigned long long)e->count,
			   (unsigned long long)e->errors) ||
		    append(buf, len, off, "\"total_us\":%llu,\"max_us\":%llu}",
			   (unsigned long long)(e->total_ns / 1000),
			   (unsigned long long)(e->max_ns / 1000)))
			return -ENOSPC;
	}
	return append(buf, len, off, "]");
}

int format_sample_top(char *buf, size_t len, const struct sample_meta *m,
		      const struct syscall_stats *s,
		      const struct sc_top_entry *top, int ntop)
{
	return format_sample_full(buf, len, m, s, top, ntop, NULL);
}

int format_sample_full(char *buf, size_t len, const struct sample_meta *m,
		       const struct syscall_stats *s,
		       const struct sc_top_entry *top, int ntop,
		       const struct sched_report *sched)
{
	return format_sample_all(buf, len, m, s, top, ntop, sched, NULL, -1);
}

int format_sample_all(char *buf, size_t len, const struct sample_meta *m,
		      const struct syscall_stats *s,
		      const struct sc_top_entry *top, int ntop,
		      const struct sched_report *sched,
		      const struct culprit_entry *culprits, int nculprits)
{
	return format_sample_msg(buf, len, m, s, top, ntop, sched, culprits,
				 nculprits, NULL);
}

int format_sample_msg(char *buf, size_t len, const struct sample_meta *m,
		      const struct syscall_stats *s,
		      const struct sc_top_entry *top, int ntop,
		      const struct sched_report *sched,
		      const struct culprit_entry *culprits, int nculprits,
		      const struct msg_report *msg)
{
	return format_sample_mem(buf, len, m, s, top, ntop, sched, culprits,
				 nculprits, msg, NULL);
}

int format_sample_mem(char *buf, size_t len, const struct sample_meta *m,
		      const struct syscall_stats *s,
		      const struct sc_top_entry *top, int ntop,
		      const struct sched_report *sched,
		      const struct culprit_entry *culprits, int nculprits,
		      const struct msg_report *msg,
		      const struct mem_report *mem)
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
	if (append(buf, len, &off, "]"))
		return -ENOSPC;

	if (ntop >= 0 && append_top(buf, len, &off, top, ntop))
		return -ENOSPC;
	if (sched && sched_append_json(buf, len, &off, sched))
		return -ENOSPC;
	if (nculprits >= 0 &&
	    culprit_append_json(buf, len, &off, culprits, nculprits))
		return -ENOSPC;
	if (msg && msg_append_json(buf, len, &off, msg))
		return -ENOSPC;
	if (mem && mem_append_json(buf, len, &off, mem))
		return -ENOSPC;
	if (append(buf, len, &off, "}\n"))
		return -ENOSPC;
	return (int)off;
}

/* Common head of every C1 line: {"v":1,...,"event":"<event>","pid":N */
static int append_head(char *buf, size_t len, size_t *off, long long ts_ms,
		       const char *event, int pid)
{
	return append(buf, len, off,
		      "{\"v\":1,\"timestamp\":%lld,\"ts_ms\":%lld,",
		      ts_ms / 1000, ts_ms) ||
	       append(buf, len, off, "\"event\":\"%s\",\"pid\":%d", event, pid);
}

int json_append_str(char *buf, size_t len, size_t *off, const char *s)
{
	const unsigned char *c;

	if (append(buf, len, off, "\""))
		return -ENOSPC;
	for (c = (const unsigned char *)s; *c; c++) {
		int err;

		if (*c == '"' || *c == '\\')
			err = append(buf, len, off, "\\%c", *c);
		else if (*c < 0x20)
			err = append(buf, len, off, "\\u%04x", *c);
		else
			err = append(buf, len, off, "%c", *c);
		if (err)
			return -ENOSPC;
	}
	return append(buf, len, off, "\"");
}

int format_observer_start(char *buf, size_t len, long long ts_ms,
			  const int *pids, int npids, unsigned int interval_ms,
			  const char *kernel)
{
	size_t off = 0;
	int i;

	if (npids < 1)
		return -EINVAL;
	if (!buf || len == 0)
		return -ENOSPC;
	if (append_head(buf, len, &off, ts_ms, "observer_start", pids[0]) ||
	    append(buf, len, &off, ",\"targets\":["))
		return -ENOSPC;
	for (i = 0; i < npids; i++)
		if (append(buf, len, &off, "%s%d", i ? "," : "", pids[i]))
			return -ENOSPC;
	if (append(buf, len, &off,
		   "],\"interval_ms\":%u,\"kernel\":", interval_ms) ||
	    json_append_str(buf, len, &off, kernel) ||
	    append(buf, len, &off, "}\n"))
		return -ENOSPC;
	return (int)off;
}

int format_target_exit(char *buf, size_t len, long long ts_ms, int pid,
		       int exit_code, int signal)
{
	size_t off = 0;

	if (!buf || len == 0)
		return -ENOSPC;
	if (append_head(buf, len, &off, ts_ms, "target_exit", pid))
		return -ENOSPC;
	if (exit_code >= 0 &&
	    append(buf, len, &off, ",\"exit_code\":%d", exit_code))
		return -ENOSPC;
	if (signal > 0 && append(buf, len, &off, ",\"signal\":%d", signal))
		return -ENOSPC;
	if (append(buf, len, &off, "}\n"))
		return -ENOSPC;
	return (int)off;
}
