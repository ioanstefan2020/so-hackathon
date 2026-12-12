// SPDX-License-Identifier: GPL-2.0
/* Wait culprits (D2.3), user side. See culprits.h. */
#include <errno.h>

#include "culprits.h"
#include "stats.h"

/* TODO(D2.3): stubs so the tests build; implemented after lock-tests. */

int culprit_add(struct culprit_entry *tab, int n, int cap, __u32 pid, __u32 cpu,
		__u64 wait_ns, const char *comm)
{
	(void)tab, (void)cap, (void)pid, (void)cpu, (void)wait_ns, (void)comm;
	return n;
}

int culprit_add_percpu(struct culprit_entry *tab, int n, int cap, __u32 pid,
		       const struct culprit_stats *percpu, int ncpus)
{
	(void)tab, (void)cap, (void)pid, (void)percpu, (void)ncpus;
	return n;
}

int culprit_top(struct culprit_entry *e, int n, int top_n)
{
	(void)e, (void)top_n;
	return n;
}

int culprit_append_json(char *buf, size_t len, size_t *off,
			const struct culprit_entry *e, int n)
{
	(void)buf, (void)len, (void)off, (void)e, (void)n;
	return -ENOSPC;
}

int format_slow_wait(char *buf, size_t len, long long ts_ms,
		     const struct slow_wait *w)
{
	(void)buf, (void)len, (void)ts_ms, (void)w;
	return -ENOSPC;
}
