// SPDX-License-Identifier: GPL-2.0
/* Wait culprits (D2.3), user side. See culprits.h. */
#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "culprits.h"
#include "stats.h"

/* At most OBSERVER_COMM_LEN - 1 bytes of src, NUL-terminated and padded. */
static void copy_comm(char *dst, const char *src)
{
	size_t n = src ? strnlen(src, OBSERVER_COMM_LEN - 1) : 0;

	memset(dst, 0, OBSERVER_COMM_LEN);
	if (n)
		memcpy(dst, src, n);
}

int culprit_add(struct culprit_entry *tab, int n, int cap, __u32 pid, __u32 cpu,
		__u64 wait_ns, const char *comm)
{
	struct culprit_entry *e;
	int i;

	if (!wait_ns)
		return n;
	for (i = 0; i < n; i++) {
		e = &tab[i];
		if (e->pid != pid)
			continue;
		e->wait_ns += wait_ns;
		if (e->cpu == cpu) {
			e->cpu_wait_ns += wait_ns;
		} else if (wait_ns > e->cpu_wait_ns) {
			e->cpu = cpu;
			e->cpu_wait_ns = wait_ns;
			copy_comm(e->comm, comm);
		}
		return n;
	}
	if (n >= cap)
		return -ENOSPC;
	e = &tab[n];
	e->pid = pid;
	e->cpu = cpu;
	e->wait_ns = wait_ns;
	e->cpu_wait_ns = wait_ns;
	copy_comm(e->comm, comm);
	return n + 1;
}

int culprit_add_percpu(struct culprit_entry *tab, int n, int cap, __u32 pid,
		       const struct culprit_stats *percpu, int ncpus)
{
	int c;

	for (c = 0; c < ncpus && n >= 0; c++)
		n = culprit_add(tab, n, cap, pid, c, percpu[c].wait_ns,
				percpu[c].comm);
	return n;
}

static int by_wait_desc(const void *a, const void *b)
{
	const struct culprit_entry *x = a, *y = b;

	if (x->wait_ns != y->wait_ns)
		return x->wait_ns < y->wait_ns ? 1 : -1;
	if (x->pid != y->pid)
		return x->pid < y->pid ? -1 : 1;
	return 0;
}

int culprit_top(struct culprit_entry *e, int n, int top_n)
{
	if (n <= 0)
		return 0;
	qsort(e, n, sizeof(*e), by_wait_desc);
	return n < top_n ? n : top_n;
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

int culprit_append_json(char *buf, size_t len, size_t *off,
			const struct culprit_entry *e, int n)
{
	int i;

	if (!buf || !off || put(buf, len, off, ",\"wait_culprits\":["))
		return -ENOSPC;
	for (i = 0; i < n; i++) {
		char comm[OBSERVER_COMM_LEN];

		copy_comm(comm, e[i].comm);
		if (put(buf, len, off, "%s{\"pid\":%u,\"comm\":", i ? "," : "",
			e[i].pid) ||
		    json_append_str(buf, len, off, comm) ||
		    put(buf, len, off, ",\"cpu\":%u,\"wait_ms\":%.3f}",
			e[i].cpu, (double)e[i].wait_ns / 1e6))
			return -ENOSPC;
	}
	return put(buf, len, off, "]");
}

int format_slow_wait(char *buf, size_t len, long long ts_ms,
		     const struct slow_wait *w)
{
	size_t off = 0;

	if (!buf || len == 0)
		return -ENOSPC;
	if (put(buf, len, &off, "{\"v\":1,\"timestamp\":%lld,\"ts_ms\":%lld,",
		ts_ms / 1000, ts_ms) ||
	    put(buf, len, &off, "\"event\":\"slow_wait\",\"pid\":%d,",
		w->pid) ||
	    put(buf, len, &off, "\"tid\":%d,\"cpu\":%d,\"wait_us\":%llu",
		w->tid, w->cpu, (unsigned long long)(w->wait_ns / 1000)))
		return -ENOSPC;
	if (w->culprit > 0) {
		char comm[OBSERVER_COMM_LEN];

		copy_comm(comm, w->comm);
		if (put(buf, len, &off,
			",\"culprit\":{\"pid\":%d,\"comm\":", w->culprit) ||
		    json_append_str(buf, len, &off, comm) ||
		    put(buf, len, &off, "}"))
			return -ENOSPC;
	}
	if (put(buf, len, &off, "}\n"))
		return -ENOSPC;
	return (int)off;
}
