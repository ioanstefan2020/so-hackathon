// SPDX-License-Identifier: GPL-2.0
/* Scheduler metrics, user side (D2.2). STUB until the tests are locked. */
#include <errno.h>
#include <string.h>

#include "sched.h"

void sched_sum_percpu(const struct sched_stats *percpu, int ncpus,
		      struct sched_stats *total)
{
	(void)percpu;
	(void)ncpus;
	memset(total, 0, sizeof(*total));
}

double sched_cpu_percent(__u64 cpu_ns, __u64 interval_ns)
{
	(void)cpu_ns;
	(void)interval_ns;
	return -1;
}

void sched_interval(const struct sched_stats *cur,
		    const struct sched_stats *prev, __u64 cpu_now_ns,
		    __u64 cpu_prev_ns, __u64 interval_ns,
		    struct sched_report *out)
{
	(void)cur;
	(void)prev;
	(void)cpu_now_ns;
	(void)cpu_prev_ns;
	(void)interval_ns;
	memset(out, 0, sizeof(*out));
}

int sched_append_json(char *buf, size_t len, size_t *off,
		      const struct sched_report *r)
{
	(void)buf;
	(void)len;
	(void)off;
	(void)r;
	return -ENOSPC;
}
