// SPDX-License-Identifier: GPL-2.0
/* Memory and page-fault metrics, user side (D2.4). See mem.h. */
#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "mem.h"

void mem_sum_percpu(const struct mem_stats *percpu, int ncpus,
		    struct mem_stats *total)
{
	int c;

	memset(total, 0, sizeof(*total));
	for (c = 0; c < ncpus; c++) {
		total->minor_faults += percpu[c].minor_faults;
		total->major_faults += percpu[c].major_faults;
	}
}

long long mem_rss_bytes(const struct rss_stats *rss)
{
	__u64 sum;

	if (!rss || !rss->seen)
		return -1;
	/* MM_FILEPAGES (0) + MM_ANONPAGES (1) + MM_SHMEMPAGES (3); skip SWAPENTS (2). */
	sum = rss->members[0] + rss->members[1] + rss->members[3];
	return (long long)sum;
}

static __u64 delta(__u64 cur, __u64 prev)
{
	return cur >= prev ? cur - prev : cur;
}

void mem_interval(const struct mem_stats *cur, const struct mem_stats *prev,
		  const struct rss_stats *rss, struct mem_report *out)
{
	memset(out, 0, sizeof(*out));
	out->minor_page_faults = delta(cur->minor_faults, prev->minor_faults);
	out->major_page_faults = delta(cur->major_faults, prev->major_faults);
	out->page_faults = out->minor_page_faults + out->major_page_faults;
	out->rss_bytes = mem_rss_bytes(rss);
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

int mem_append_json(char *buf, size_t len, size_t *off,
		    const struct mem_report *r)
{
	if (!buf || !off || !r)
		return -ENOSPC;
	if (put(buf, len, off,
		",\"page_faults\":%llu,\"minor_page_faults\":%llu,",
		(unsigned long long)r->page_faults,
		(unsigned long long)r->minor_page_faults) ||
	    put(buf, len, off, "\"major_page_faults\":%llu",
		(unsigned long long)r->major_page_faults))
		return -ENOSPC;
	if (r->rss_bytes >= 0 &&
	    put(buf, len, off, ",\"rss_bytes\":%lld", r->rss_bytes))
		return -ENOSPC;
	return 0;
}
