// SPDX-License-Identifier: GPL-2.0
/* Per-message latency aggregation and formatting (D2.5). */
#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "msg_latency.h"
#include "msg_account.h"

void msg_sum_percpu(const struct msg_stats *percpu, int ncpus, __u64 epoch,
		    struct msg_stats *total)
{
	int c, b;

	memset(total, 0, sizeof(*total));
	total->max_epoch = epoch;
	for (c = 0; c < ncpus; c++) {
		const struct msg_stats *p = &percpu[c];

		total->count += p->count;
		total->stale += p->stale;
		for (b = 0; b < MSG_HIST_BUCKETS; b++)
			total->hist[b] += p->hist[b];
		if (p->max_epoch == epoch && p->max_ns > total->max_ns)
			total->max_ns = p->max_ns;
	}
}

__u64 msg_hist_percentile(const __u64 *hist, unsigned int pct)
{
	__u64 total = 0, cum = 0, rank;
	int b;

	if (!hist || pct == 0)
		return 0;
	if (pct > 100)
		pct = 100;
	for (b = 0; b < MSG_HIST_BUCKETS; b++)
		total += hist[b];
	if (total == 0)
		return 0;

	rank = (total / 100ULL) * pct +
	       ((total % 100ULL) * pct + 99ULL) / 100ULL;
	if (rank == 0)
		rank = 1;
	if (rank > total)
		rank = total;

	for (b = 0; b < MSG_HIST_BUCKETS; b++) {
		__u64 prev_cum = cum;

		cum += hist[b];
		if (cum < rank)
			continue;
		if (b == 0)
			return 0;
		{
			__u64 lo = 1ULL << (b - 1);
			__u64 w = lo;
			__u64 pos = rank - prev_cum;
			double frac = ((double)pos - 0.5) / (double)hist[b];
			__u64 off = (__u64)(frac * (double)w);

			if (off >= w)
				off = w - 1;
			return lo + off;
		}
	}
	return 0;
}

double msg_stale_ratio(__u64 stale, __u64 count)
{
	if (count == 0)
		return 0.0;
	if (stale >= count)
		return 1.0;
	return (double)stale / (double)count;
}

static __u64 delta(__u64 cur, __u64 prev)
{
	return cur >= prev ? cur - prev : cur;
}

void msg_interval(const struct msg_stats *cur, const struct msg_stats *prev,
		  struct msg_report *out)
{
	__u64 dhist[MSG_HIST_BUCKETS];
	__u64 count = 0, stale, hi_lo;
	int b, hi_b = 0;

	memset(out, 0, sizeof(*out));
	for (b = 0; b < MSG_HIST_BUCKETS; b++) {
		dhist[b] = delta(cur->hist[b], prev->hist[b]);
		count += dhist[b];
		if (dhist[b] > 0)
			hi_b = b;
	}
	if (count == 0)
		return;

	stale = delta(cur->stale, prev->stale);
	out->count = count;
	out->p50_us = msg_hist_percentile(dhist, 50);
	out->p99_us = msg_hist_percentile(dhist, 99);
	out->max_us = msg_ns_to_us(cur->max_ns);

	hi_lo = hi_b ? (1ULL << (hi_b - 1)) : 0;
	if (out->max_us < hi_lo) {
		out->max_us = out->p99_us;
	} else {
		if (out->p99_us > out->max_us)
			out->p99_us = out->max_us;
		if (out->p50_us > out->p99_us)
			out->p50_us = out->p99_us;
	}
	out->stale_ratio = msg_stale_ratio(stale, count);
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

int msg_append_json(char *buf, size_t len, size_t *off,
		    const struct msg_report *r)
{
	if (!buf || !off || !r)
		return -ENOSPC;
	if (put(buf, len, off, ",\"msg\":{\"count\":%llu,\"p50_us\":%llu,",
		(unsigned long long)r->count, (unsigned long long)r->p50_us) ||
	    put(buf, len, off,
		"\"p99_us\":%llu,\"max_us\":%llu,\"stale_ratio\":%.4f}",
		(unsigned long long)r->p99_us, (unsigned long long)r->max_us,
		r->stale_ratio))
		return -ENOSPC;
	return 0;
}
