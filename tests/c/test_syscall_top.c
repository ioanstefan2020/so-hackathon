// SPDX-License-Identifier: GPL-2.0
/* Unit tests for the per-syscall breakdown (D2.1): sums, deltas, top-N,
 * names and the syscalls_top JSON.
 */
#include <errno.h>
#include <string.h>
#include <linux/types.h>

#include "check.h"
#include "observer/stats.h"
#include "observer/syscall_top.h"

static struct sc_top_entry E(__u32 nr, __u64 count, __u64 total_ns)
{
	struct sc_top_entry e = { .nr = nr, .count = count,
				  .total_ns = total_ns };
	return e;
}

static void test_top_orders_by_total_time(void)
{
	struct sc_top_entry e[3] = { E(1, 10, 100), E(2, 1, 900), E(3, 5, 500) };

	CHECK_EQ(sc_top(e, 3, 8), 3);
	CHECK_EQ(e[0].nr, 2);
	CHECK_EQ(e[1].nr, 3);
	CHECK_EQ(e[2].nr, 1);
}

static void test_top_ties_by_count_then_nr(void)
{
	struct sc_top_entry e[4] = { E(9, 1, 100), E(7, 3, 100), E(4, 3, 100),
				     E(5, 2, 100) };

	CHECK_EQ(sc_top(e, 4, 8), 4);
	CHECK_EQ(e[0].nr, 4); /* count 3, lower nr */
	CHECK_EQ(e[1].nr, 7); /* count 3 */
	CHECK_EQ(e[2].nr, 5); /* count 2 */
	CHECK_EQ(e[3].nr, 9); /* count 1 */
}

static void test_top_keeps_n(void)
{
	struct sc_top_entry e[10];
	int i;

	for (i = 0; i < 10; i++)
		e[i] = E(i, 1, (__u64)i * 10);
	CHECK_EQ(sc_top(e, 10, 8), 8);
	CHECK_EQ(e[0].nr, 9);
	CHECK_EQ(e[7].nr, 2);
}

static void test_top_empty(void)
{
	struct sc_top_entry e[1];

	CHECK_EQ(sc_top(e, 0, 8), 0);
}

static void test_sum_percpu_max_only_this_epoch(void)
{
	struct syscall_nr_stats pc[3] = {
		{ .count = 2, .errors = 1, .total_ns = 30, .max_ns = 20,
		  .max_epoch = 5 },
		{ .count = 3, .errors = 0, .total_ns = 70, .max_ns = 999,
		  .max_epoch = 4 }, /* old interval: its max doesn't count */
		{ .count = 1, .errors = 1, .total_ns = 25, .max_ns = 25,
		  .max_epoch = 5 },
	};
	struct sc_counts out;

	sc_sum_percpu(pc, 3, 5, &out);
	CHECK_EQ(out.count, 6);
	CHECK_EQ(out.errors, 2);
	CHECK_EQ(out.total_ns, 125);
	CHECK_EQ(out.max_ns, 25);

	sc_sum_percpu(pc, 0, 5, &out);
	CHECK_EQ(out.count, 0);
	CHECK_EQ(out.max_ns, 0);
}

static struct sc_counts cur[SC_MAX_NR], prev[SC_MAX_NR];

static void test_interval_delta(void)
{
	struct sc_top_entry out[SC_MAX_NR];
	int n;

	memset(cur, 0, sizeof(cur));
	memset(prev, 0, sizeof(prev));
	prev[39] = (struct sc_counts){ .count = 100, .errors = 0,
				       .total_ns = 1000 };
	cur[39] = (struct sc_counts){ .count = 300, .errors = 0,
				      .total_ns = 3500, .max_ns = 40 };
	/* unchanged: not listed */
	prev[1] = (struct sc_counts){ .count = 7, .total_ns = 70 };
	cur[1] = prev[1];

	n = sc_interval(cur, prev, out, SC_MAX_NR);
	CHECK_EQ(n, 1);
	CHECK_EQ(out[0].nr, 39);
	CHECK_EQ(out[0].count, 200);
	CHECK_EQ(out[0].total_ns, 2500);
	CHECK_EQ(out[0].max_ns, 40);
}

static void test_interval_key_disappeared_and_reappeared(void)
{
	struct sc_top_entry out[SC_MAX_NR];
	int n;

	memset(cur, 0, sizeof(cur));
	memset(prev, 0, sizeof(prev));
	/* Disappeared: was there, now gone (cur zero) -> nothing, no wrap. */
	prev[3] = (struct sc_counts){ .count = 50, .errors = 50,
				      .total_ns = 500 };
	/* Reappeared with fresh counters below the old ones: all new. */
	prev[0] = (struct sc_counts){ .count = 1000, .total_ns = 99999 };
	cur[0] = (struct sc_counts){ .count = 4, .errors = 1, .total_ns = 40,
				     .max_ns = 15 };

	n = sc_interval(cur, prev, out, SC_MAX_NR);
	CHECK_EQ(n, 1);
	CHECK_EQ(out[0].nr, 0);
	CHECK_EQ(out[0].count, 4);
	CHECK_EQ(out[0].errors, 1);
	CHECK_EQ(out[0].total_ns, 40);
}

static void test_interval_respects_cap(void)
{
	struct sc_top_entry out[2];
	int i;

	memset(cur, 0, sizeof(cur));
	memset(prev, 0, sizeof(prev));
	for (i = 0; i < 5; i++)
		cur[i].count = 1;
	CHECK_EQ(sc_interval(cur, prev, out, 2), 2);
}

static void test_names(void)
{
	char buf[32];

	CHECK_STR_EQ(syscall_name(0, buf, sizeof(buf)), "read");
	CHECK_STR_EQ(syscall_name(1, buf, sizeof(buf)), "write");
	CHECK_STR_EQ(syscall_name(3, buf, sizeof(buf)), "close");
	CHECK_STR_EQ(syscall_name(39, buf, sizeof(buf)), "getpid");
	CHECK_STR_EQ(syscall_name(74, buf, sizeof(buf)), "fsync");
	CHECK_STR_EQ(syscall_name(202, buf, sizeof(buf)), "futex");
	CHECK_STR_EQ(syscall_name(400, buf, sizeof(buf)), "sys_400");
	CHECK_STR_EQ(syscall_name(9999, buf, sizeof(buf)), "sys_9999");
}

static const struct sample_meta META = {
	.ts_ms = 1765300001234LL,
	.pid = 4242,
	.interval_ms = 1000,
};

static void test_format_with_top(void)
{
	struct sc_top_entry top[2] = {
		{ .nr = 74, .count = 10, .errors = 0, .total_ns = 51999,
		  .max_ns = 9999 },
		{ .nr = 3, .count = 500, .errors = 500, .total_ns = 300000,
		  .max_ns = 1500 },
	};
	struct syscall_stats s;
	char buf[1024];
	int n;

	memset(&s, 0, sizeof(s));
	s.duration_hist[0] = 510;
	s.errors = 500;
	n = format_sample_top(buf, sizeof(buf), &META, &s, top, 2);
	CHECK_STR_EQ(buf,
		     "{\"v\":1,\"timestamp\":1765300001,\"ts_ms\":1765300001234,"
		     "\"event\":\"sample\",\"pid\":4242,\"interval_ms\":1000,"
		     "\"syscall_count\":510,\"syscall_errors\":500,"
		     "\"unmatched_exits\":0,\"start_failures\":0,"
		     "\"syscall_duration_histogram\":[510,0,0,0,0],"
		     "\"syscalls_top\":["
		     "{\"name\":\"fsync\",\"nr\":74,\"count\":10,\"errors\":0,"
		     "\"total_us\":51,\"max_us\":9},"
		     "{\"name\":\"close\",\"nr\":3,\"count\":500,\"errors\":500,"
		     "\"total_us\":300,\"max_us\":1}]}\n");
	CHECK_EQ(n, strlen(buf));
}

static void test_format_empty_and_absent(void)
{
	struct syscall_stats s;
	char a[1024], b[1024];

	memset(&s, 0, sizeof(s));
	CHECK(format_sample_top(a, sizeof(a), &META, &s, NULL, 0) > 0);
	CHECK(strstr(a, ",\"syscalls_top\":[]}\n") != NULL);

	/* ntop < 0: not measured -> key absent, same as format_sample(). */
	CHECK(format_sample_top(a, sizeof(a), &META, &s, NULL, -1) > 0);
	CHECK(format_sample(b, sizeof(b), &META, &s) > 0);
	CHECK_STR_EQ(a, b);
}

static void test_format_top_too_small(void)
{
	struct sc_top_entry top[1] = { { .nr = 39, .count = 1 } };
	struct syscall_stats s;
	char buf[1024];
	int need;

	memset(&s, 0, sizeof(s));
	need = format_sample_top(buf, sizeof(buf), &META, &s, top, 1) + 1;
	CHECK(need > 1);
	CHECK_EQ(format_sample_top(buf, need, &META, &s, top, 1), need - 1);
	CHECK_EQ(format_sample_top(buf, need - 1, &META, &s, top, 1), -ENOSPC);
	CHECK_EQ(format_sample_top(buf, need - 20, &META, &s, top, 1),
		 -ENOSPC);
}

int main(void)
{
	RUN(test_top_orders_by_total_time);
	RUN(test_top_ties_by_count_then_nr);
	RUN(test_top_keeps_n);
	RUN(test_top_empty);
	RUN(test_sum_percpu_max_only_this_epoch);
	RUN(test_interval_delta);
	RUN(test_interval_key_disappeared_and_reappeared);
	RUN(test_interval_respects_cap);
	RUN(test_names);
	RUN(test_format_with_top);
	RUN(test_format_empty_and_absent);
	RUN(test_format_top_too_small);
	return check_report();
}
