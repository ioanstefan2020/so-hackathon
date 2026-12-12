// SPDX-License-Identifier: GPL-2.0
/*
 * Scheduler metrics, user side (D2.2): per-CPU sum, interval delta,
 * cpu_percent and the C1 JSON fields. Pure logic, no libbpf.
 */
#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "sched.h"

void sched_sum_percpu(const struct sched_stats *percpu, int ncpus,
		      struct sched_stats *total)
{
	int c, b;

	memset(total, 0, sizeof(*total));
	for (c = 0; c < ncpus; c++) {
		const struct sched_stats *p = &percpu[c];

		total->cpu_ns += p->cpu_ns;
		total->voluntary += p->voluntary;
		total->involuntary += p->involuntary;
		total->delay_ns += p->delay_ns;
		for (b = 0; b < SYSCALL_HIST_BUCKETS; b++)
			total->delay_hist[b] += p->delay_hist[b];
		total->off_blocked_ns += p->off_blocked_ns;
		total->off_runnable_ns += p->off_runnable_ns;
		total->migrations += p->migrations;
		/* a snapshot, not a counter: the newest copy wins */
		if (p->threads_ts > total->threads_ts) {
			total->threads = p->threads;
			total->threads_ts = p->threads_ts;
		}
	}
}

double sched_cpu_percent(__u64 cpu_ns, __u64 interval_ns)
{
	if (interval_ns == 0)
		return 0.0;
	return (double)cpu_ns * 100.0 / (double)interval_ns;
}

/* cur - prev, or cur whole if the counter went down (key recreated) */
static __u64 delta(__u64 cur, __u64 prev)
{
	return cur >= prev ? cur - prev : cur;
}

void sched_interval(const struct sched_stats *cur,
		    const struct sched_stats *prev, __u64 cpu_now_ns,
		    __u64 cpu_prev_ns, __u64 interval_ns,
		    struct sched_report *out)
{
	__u64 cpu = cpu_now_ns > cpu_prev_ns ? cpu_now_ns - cpu_prev_ns : 0;
	int b;

	memset(out, 0, sizeof(*out));
	out->cpu_time_ns = cpu_now_ns;
	out->cpu_percent = sched_cpu_percent(cpu, interval_ns);
	out->voluntary = delta(cur->voluntary, prev->voluntary);
	out->involuntary = delta(cur->involuntary, prev->involuntary);
	out->delay_ns = delta(cur->delay_ns, prev->delay_ns);
	for (b = 0; b < SYSCALL_HIST_BUCKETS; b++)
		out->delay_hist[b] =
			delta(cur->delay_hist[b], prev->delay_hist[b]);
	out->off_blocked_ns = delta(cur->off_blocked_ns, prev->off_blocked_ns);
	out->off_runnable_ns =
		delta(cur->off_runnable_ns, prev->off_runnable_ns);
	out->migrations = delta(cur->migrations, prev->migrations);
	out->threads = cur->threads_ts ? (long long)cur->threads : -1;
}

static int put(char *buf, size_t len, size_t *off, const char *fmt, ...)
{
	va_list ap;
	int n;

	if (*off >= len)
		return -ENOSPC;
	va_start(ap, fmt);
	n = vsnprintf(buf + *off, len - *off, fmt, ap);
	va_end(ap);
	if (n < 0 || (size_t)n >= len - *off)
		return -ENOSPC;
	*off += n;
	return 0;
}

static double ms(__u64 ns)
{
	return (double)ns / 1e6;
}

int sched_append_json(char *buf, size_t len, size_t *off,
		      const struct sched_report *r)
{
	int b;

	if (!buf || !off)
		return -ENOSPC;
	if (put(buf, len, off, ",\"cpu_time_ms\":%llu,\"cpu_percent\":%.1f",
		(unsigned long long)(r->cpu_time_ns / 1000000),
		r->cpu_percent) ||
	    put(buf, len, off, ",\"context_switches\":%llu",
		(unsigned long long)(r->voluntary + r->involuntary)) ||
	    put(buf, len, off,
		",\"voluntary_switches\":%llu,\"involuntary_switches\":%llu",
		(unsigned long long)r->voluntary,
		(unsigned long long)r->involuntary) ||
	    put(buf, len, off, ",\"runnable_delay_ms\":%.3f",
		ms(r->delay_ns)) ||
	    put(buf, len, off, ",\"runnable_delay_histogram_us\":["))
		return -ENOSPC;
	for (b = 0; b < SYSCALL_HIST_BUCKETS; b++)
		if (put(buf, len, off, "%s%llu", b ? "," : "",
			(unsigned long long)r->delay_hist[b]))
			return -ENOSPC;
	if (put(buf, len, off, "],\"off_cpu_blocked_ms\":%.3f",
		ms(r->off_blocked_ns)) ||
	    put(buf, len, off, ",\"off_cpu_runnable_ms\":%.3f",
		ms(r->off_runnable_ns)) ||
	    put(buf, len, off, ",\"cpu_migrations\":%llu",
		(unsigned long long)r->migrations))
		return -ENOSPC;
	if (r->threads >= 0 &&
	    put(buf, len, off, ",\"threads\":%lld", r->threads))
		return -ENOSPC;
	return 0;
}
