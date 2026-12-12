// SPDX-License-Identifier: GPL-2.0
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "syscall_names.h"
#include "syscall_top.h"

#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))

void sc_sum_percpu(const struct syscall_nr_stats *percpu, int ncpus,
		   __u64 epoch, struct sc_counts *out)
{
	int cpu;

	memset(out, 0, sizeof(*out));
	for (cpu = 0; cpu < ncpus; cpu++) {
		const struct syscall_nr_stats *v = &percpu[cpu];

		out->count += v->count;
		out->errors += v->errors;
		out->total_ns += v->total_ns;
		if (v->max_epoch == epoch && v->max_ns > out->max_ns)
			out->max_ns = v->max_ns;
	}
}

int sc_interval(const struct sc_counts *cur, const struct sc_counts *prev,
		struct sc_top_entry *out, int cap)
{
	static const struct sc_counts zero;
	int nr, n = 0;

	for (nr = 0; nr < SC_MAX_NR && n < cap; nr++) {
		const struct sc_counts *c = &cur[nr], *p = &prev[nr];
		struct sc_top_entry *e;

		if (c->count == p->count)
			continue; /* nothing new */
		/* A counter went down: the key was recreated, take cur whole. */
		if (c->count < p->count || c->errors < p->errors ||
		    c->total_ns < p->total_ns)
			p = &zero;
		if (!c->count)
			continue; /* key gone: nothing to report */

		e = &out[n++];
		e->nr = nr;
		e->count = c->count - p->count;
		e->errors = c->errors - p->errors;
		e->total_ns = c->total_ns - p->total_ns;
		/*
		 * A call ending between the epoch bump and the map read is
		 * counted in this interval but its max lands in the next one;
		 * never report a max longer than the interval's total.
		 */
		e->max_ns = c->max_ns < e->total_ns ? c->max_ns : e->total_ns;
	}
	return n;
}

static int cmp_entry(const void *a, const void *b)
{
	const struct sc_top_entry *x = a, *y = b;

	if (x->total_ns != y->total_ns)
		return x->total_ns > y->total_ns ? -1 : 1;
	if (x->count != y->count)
		return x->count > y->count ? -1 : 1;
	if (x->nr != y->nr)
		return x->nr < y->nr ? -1 : 1;
	return 0;
}

int sc_top(struct sc_top_entry *e, int n, int top_n)
{
	if (n <= 0)
		return 0;
	qsort(e, n, sizeof(*e), cmp_entry);
	return n < top_n ? n : top_n;
}

const char *syscall_name(__u32 nr, char *buf, size_t len)
{
	if (nr < ARRAY_SIZE(syscall_names) && syscall_names[nr])
		return syscall_names[nr];
	snprintf(buf, len, "sys_%u", nr);
	return buf;
}
