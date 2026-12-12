// SPDX-License-Identifier: GPL-2.0
/*
 * Unit tests for the observer's pure logic: duration buckets, stats deltas,
 * per-CPU sums and the C1 sample line (docs/CONTRACTS.md).
 */
#include <errno.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <linux/types.h>

#include "check.h"
#include "observer/buckets.h"
#include "observer/stats.h"

static void test_bucket_edges(void)
{
	CHECK_EQ(duration_bucket(0), 0);
	CHECK_EQ(duration_bucket(9999), 0);
	CHECK_EQ(duration_bucket(10000), 1);
	CHECK_EQ(duration_bucket(99999), 1);
	CHECK_EQ(duration_bucket(100000), 2);
	CHECK_EQ(duration_bucket(999999), 2);
	CHECK_EQ(duration_bucket(1000000), 3);
	CHECK_EQ(duration_bucket(9999999), 3);
	CHECK_EQ(duration_bucket(10000000), 4);
	CHECK_EQ(duration_bucket(UINT64_MAX), 4);
}

static void test_bucket_always_in_range(void)
{
	__u64 ns;

	for (ns = 1; ns < (1ULL << 62); ns *= 3)
		CHECK(duration_bucket(ns) < SYSCALL_HIST_BUCKETS);
}

/* Every field gets a distinct value so a missed field shows up. */
static void fill(struct syscall_stats *s, __u64 base)
{
	int b;

	for (b = 0; b < SYSCALL_HIST_BUCKETS; b++)
		s->duration_hist[b] = base + b;
	s->errors = base + 10;
	s->unmatched_exits = base + 20;
	s->start_failures = base + 30;
}

static void test_stats_add_every_field(void)
{
	struct syscall_stats a, b;
	int i;

	fill(&a, 100);
	fill(&b, 1000);
	stats_add(&a, &b);
	for (i = 0; i < SYSCALL_HIST_BUCKETS; i++)
		CHECK_EQ(a.duration_hist[i], 1100 + 2 * i);
	CHECK_EQ(a.errors, 1120);
	CHECK_EQ(a.unmatched_exits, 1140);
	CHECK_EQ(a.start_failures, 1160);
}

static void test_stats_sub_every_field(void)
{
	struct syscall_stats cur, prev;
	int i;

	fill(&cur, 1000);
	memset(&prev, 0, sizeof(prev));
	prev.duration_hist[0] = 1;
	prev.duration_hist[1] = 2;
	prev.duration_hist[2] = 3;
	prev.duration_hist[3] = 4;
	prev.duration_hist[4] = 5;
	prev.errors = 6;
	prev.unmatched_exits = 7;
	prev.start_failures = 8;

	stats_sub(&cur, &prev);
	for (i = 0; i < SYSCALL_HIST_BUCKETS; i++)
		CHECK_EQ(cur.duration_hist[i], 1000 + i - (i + 1));
	CHECK_EQ(cur.errors, 1010 - 6);
	CHECK_EQ(cur.unmatched_exits, 1020 - 7);
	CHECK_EQ(cur.start_failures, 1030 - 8);
}

static void test_stats_sub_equal_is_zero(void)
{
	struct syscall_stats a, b, zero;

	fill(&a, 77);
	fill(&b, 77);
	memset(&zero, 0, sizeof(zero));
	stats_sub(&a, &b);
	CHECK(memcmp(&a, &zero, sizeof(a)) == 0);
}

static void test_stats_sub_clamps_on_reset(void)
{
	struct syscall_stats cur, prev;
	int i;

	/* cur < prev in every field: the map was reset, never wrap around. */
	fill(&cur, 5);
	fill(&prev, 1000);
	stats_sub(&cur, &prev);
	for (i = 0; i < SYSCALL_HIST_BUCKETS; i++)
		CHECK_EQ(cur.duration_hist[i], 0);
	CHECK_EQ(cur.errors, 0);
	CHECK_EQ(cur.unmatched_exits, 0);
	CHECK_EQ(cur.start_failures, 0);

	/* Mixed: only the field that went backwards clamps. */
	fill(&cur, 1000);
	fill(&prev, 10);
	prev.errors = 5000;
	stats_sub(&cur, &prev);
	CHECK_EQ(cur.errors, 0);
	CHECK_EQ(cur.duration_hist[0], 990);
	CHECK_EQ(cur.start_failures, 990);
}

static void test_sum_percpu(int ncpus)
{
	struct syscall_stats *percpu;
	struct syscall_stats total;
	__u64 expect_base = 0;
	int cpu, i;

	percpu = calloc(ncpus, sizeof(*percpu));
	CHECK(percpu != NULL);
	if (!percpu)
		return;

	/* Even CPUs carry data, odd CPUs stay all-zero. */
	for (cpu = 0; cpu < ncpus; cpu += 2) {
		fill(&percpu[cpu], (__u64)cpu * 100);
		expect_base += (__u64)cpu * 100;
	}
	memset(&total, 0xff,
	       sizeof(total)); /* must be overwritten, not added */
	stats_sum_percpu(percpu, ncpus, &total);

	{
		__u64 n = (ncpus + 1) / 2; /* CPUs with data */

		for (i = 0; i < SYSCALL_HIST_BUCKETS; i++)
			CHECK_EQ(total.duration_hist[i], expect_base + n * i);
		CHECK_EQ(total.errors, expect_base + n * 10);
		CHECK_EQ(total.unmatched_exits, expect_base + n * 20);
		CHECK_EQ(total.start_failures, expect_base + n * 30);
	}
	free(percpu);
}

static void test_sum_percpu_1(void)
{
	test_sum_percpu(1);
}

static void test_sum_percpu_2(void)
{
	test_sum_percpu(2);
}

static void test_sum_percpu_64(void)
{
	test_sum_percpu(64);
}

static void test_sum_percpu_all_zero(void)
{
	struct syscall_stats percpu[4], total, zero;

	memset(percpu, 0, sizeof(percpu));
	memset(&zero, 0, sizeof(zero));
	memset(&total, 0xff, sizeof(total));
	stats_sum_percpu(percpu, 4, &total);
	CHECK(memcmp(&total, &zero, sizeof(total)) == 0);
}

static void test_syscall_count_is_hist_sum(void)
{
	struct syscall_stats s;

	fill(&s, 10); /* 10+11+12+13+14 */
	CHECK_EQ(stats_syscall_count(&s), 60);
}

static const struct sample_meta META = {
	.ts_ms = 1765300001234LL,
	.pid = 4242,
	.interval_ms = 1000,
};

static const char EXPECTED[] =
	"{\"v\":1,\"timestamp\":1765300001,\"ts_ms\":1765300001234,"
	"\"event\":\"sample\",\"pid\":4242,\"interval_ms\":1000,"
	"\"syscall_count\":5021,\"syscall_errors\":3,"
	"\"unmatched_exits\":1,\"start_failures\":2,"
	"\"syscall_duration_histogram\":[4980,35,6,0,0]}\n";

static void example_stats(struct syscall_stats *s)
{
	memset(s, 0, sizeof(*s));
	s->duration_hist[0] = 4980;
	s->duration_hist[1] = 35;
	s->duration_hist[2] = 6;
	s->errors = 3;
	s->unmatched_exits = 1;
	s->start_failures = 2;
}

static void test_format_sample_exact(void)
{
	struct syscall_stats s;
	char buf[512];
	int n;

	example_stats(&s);
	memset(buf, 'x', sizeof(buf));
	n = format_sample(buf, sizeof(buf), &META, &s);
	CHECK_EQ(n, strlen(EXPECTED));
	CHECK_STR_EQ(buf, EXPECTED);
}

static void test_format_sample_zero_and_max(void)
{
	struct syscall_stats s;
	char buf[1024];
	int n, b;

	memset(&s, 0, sizeof(s));
	n = format_sample(buf, sizeof(buf), &META, &s);
	CHECK(n > 0);
	CHECK(strstr(buf, "\"syscall_count\":0,") != NULL);
	CHECK(strstr(buf, "[0,0,0,0,0]}\n") != NULL);

	/* Large counters print as full unsigned integers, never negative. */
	for (b = 0; b < SYSCALL_HIST_BUCKETS; b++)
		s.duration_hist[b] = 1ULL << 60;
	s.errors = UINT64_MAX;
	n = format_sample(buf, sizeof(buf), &META, &s);
	CHECK(n > 0);
	CHECK(strstr(buf, "\"syscall_errors\":18446744073709551615,") != NULL);
	CHECK(strstr(buf, "\"syscall_count\":5764607523034234880,") != NULL);
	CHECK(strchr(buf, '-') == NULL);
	CHECK_EQ(buf[n - 1], '\n');
	CHECK_EQ(buf[n], '\0');
}

static void test_format_sample_buffer_too_small(void)
{
	size_t need = strlen(EXPECTED) + 1; /* line + NUL */
	struct syscall_stats s;
	char buf[512];
	int n;

	example_stats(&s);

	/* Exactly enough room works. */
	n = format_sample(buf, need, &META, &s);
	CHECK_EQ(n, need - 1);
	CHECK_STR_EQ(buf, EXPECTED);

	/* One byte short (no room for NUL) is an error, not a cut line. */
	n = format_sample(buf, need - 1, &META, &s);
	CHECK_EQ(n, -ENOSPC);
	n = format_sample(buf, 10, &META, &s);
	CHECK_EQ(n, -ENOSPC);
	n = format_sample(buf, 0, &META, &s);
	CHECK_EQ(n, -ENOSPC);
	n = format_sample(NULL, 0, &META, &s);
	CHECK_EQ(n, -ENOSPC);
}

int main(void)
{
	RUN(test_bucket_edges);
	RUN(test_bucket_always_in_range);
	RUN(test_stats_add_every_field);
	RUN(test_stats_sub_every_field);
	RUN(test_stats_sub_equal_is_zero);
	RUN(test_stats_sub_clamps_on_reset);
	RUN(test_sum_percpu_1);
	RUN(test_sum_percpu_2);
	RUN(test_sum_percpu_64);
	RUN(test_sum_percpu_all_zero);
	RUN(test_syscall_count_is_hist_sum);
	RUN(test_format_sample_exact);
	RUN(test_format_sample_zero_and_max);
	RUN(test_format_sample_buffer_too_small);
	return check_report();
}
