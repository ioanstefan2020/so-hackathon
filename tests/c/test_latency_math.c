// SPDX-License-Identifier: GPL-2.0
/*
 * Unit tests for per-message latency math, packet-offset bounds,
 * log2 histogram percentiles, stale ratio, C1 "msg" JSON, and --stale-us CLI.
 */
#include <errno.h>
#include <limits.h>
#include <stdint.h>
#include <string.h>
#include <linux/types.h>

#include "check.h"
#include "observer/cli.h"
#include "observer/msg_account.h"
#include "observer/msg_latency.h"
#include "observer/observer.h"
#include "observer/stats.h"

#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))

static int near_d(double a, double b, double eps)
{
	double d = a - b;

	return (d < 0 ? -d : d) <= eps;
}

static void test_ns_to_us_rounding(void)
{
	CHECK_EQ(msg_ns_to_us(0), 0ULL);
	CHECK_EQ(msg_ns_to_us(499), 0ULL);
	CHECK_EQ(msg_ns_to_us(500), 1ULL);
	CHECK_EQ(msg_ns_to_us(999), 1ULL);
	CHECK_EQ(msg_ns_to_us(1000), 1ULL);
	CHECK_EQ(msg_ns_to_us(1499), 1ULL);
	CHECK_EQ(msg_ns_to_us(1500), 2ULL);
	CHECK_EQ(msg_ns_to_us(1000500), 1001ULL);
	CHECK_EQ(msg_ns_to_us(UINT64_MAX), 18446744073709552ULL);
}

static void test_log2_bucket_boundaries(void)
{
	CHECK_EQ(msg_log2_bucket(0), 0);
	CHECK_EQ(msg_log2_bucket(1), 1);
	CHECK_EQ(msg_log2_bucket(2), 2);
	CHECK_EQ(msg_log2_bucket(3), 2);
	CHECK_EQ(msg_log2_bucket(4), 3);
	CHECK_EQ(msg_log2_bucket(7), 3);
	CHECK_EQ(msg_log2_bucket(8), 4);
	CHECK_EQ(msg_log2_bucket(511), 9);
	CHECK_EQ(msg_log2_bucket(512), 10);
	CHECK_EQ(msg_log2_bucket(1023), 10);
	CHECK_EQ(msg_log2_bucket(1024), 11);
	CHECK_EQ(msg_log2_bucket((1ULL << 30) - 1), 30);
	CHECK_EQ(msg_log2_bucket(1ULL << 30), 31);
	CHECK_EQ(msg_log2_bucket(UINT64_MAX), 31);
}

static void test_percentile_empty_and_single_bucket(void)
{
	__u64 h[MSG_HIST_BUCKETS];
	__u64 p50, p99;

	memset(h, 0, sizeof(h));
	CHECK_EQ(msg_hist_percentile(h, 50), 0ULL);
	CHECK_EQ(msg_hist_percentile(h, 99), 0ULL);
	CHECK_EQ(msg_hist_percentile(h, 0), 0ULL);

	/* Single sample in bucket 0 (0 us) */
	h[0] = 1;
	CHECK_EQ(msg_hist_percentile(h, 50), 0ULL);
	CHECK_EQ(msg_hist_percentile(h, 99), 0ULL);
	CHECK_EQ(msg_hist_percentile(h, 0), 0ULL);

	/* Single sample in bucket 1 (1 us) */
	memset(h, 0, sizeof(h));
	h[1] = 1;
	CHECK_EQ(msg_hist_percentile(h, 50), 1ULL);
	CHECK_EQ(msg_hist_percentile(h, 99), 1ULL);

	/* Single sample in bucket 6: [32, 64) */
	memset(h, 0, sizeof(h));
	h[6] = 1;
	p50 = msg_hist_percentile(h, 50);
	p99 = msg_hist_percentile(h, 99);
	CHECK(p50 >= 32 && p50 <= 63);
	CHECK(p99 >= 32 && p99 <= 63);

	/* 50 samples in bucket 10: [512, 1024) */
	memset(h, 0, sizeof(h));
	h[10] = 50;
	p50 = msg_hist_percentile(h, 50);
	p99 = msg_hist_percentile(h, 99);
	CHECK(p50 >= 512 && p50 <= 1023);
	CHECK(p99 >= 512 && p99 <= 1023);
	CHECK(p50 <= p99);
}

static void test_percentile_100_samples(void)
{
	__u64 h[MSG_HIST_BUCKETS];
	__u64 p1, p50, p90, p99, p100;

	/* 98 in bucket 5 ([16, 32)) + 2 in bucket 12 ([2048, 4096)) */
	memset(h, 0, sizeof(h));
	h[5] = 98;
	h[12] = 2;
	p50 = msg_hist_percentile(h, 50);
	p99 = msg_hist_percentile(h, 99);
	CHECK(p50 >= 16 && p50 <= 31);
	CHECK(p99 >= 2048 && p99 <= 4095);

	/* 99 in bucket 5 + 1 in bucket 12: rank 99 is in bucket 5, 100 in 12 */
	memset(h, 0, sizeof(h));
	h[5] = 99;
	h[12] = 1;
	p1 = msg_hist_percentile(h, 1);
	p50 = msg_hist_percentile(h, 50);
	p90 = msg_hist_percentile(h, 90);
	p99 = msg_hist_percentile(h, 99);
	p100 = msg_hist_percentile(h, 100);
	CHECK(p99 >= 16 && p99 <= 31);
	CHECK(p100 >= 2048 && p100 <= 4095);
	CHECK(p1 <= p50 && p50 <= p90 && p90 <= p99 && p99 <= p100);
}

static void test_stale_ratio_math(void)
{
	CHECK(msg_stale_ratio(0, 0) == 0.0);
	CHECK(msg_stale_ratio(5, 0) == 0.0);
	CHECK(msg_stale_ratio(0, 1000) == 0.0);
	CHECK(near_d(msg_stale_ratio(1, 1000), 0.001, 1e-9));
	CHECK(near_d(msg_stale_ratio(250, 1000), 0.25, 1e-9));
	CHECK(msg_stale_ratio(1000, 1000) == 1.0);
	CHECK(msg_stale_ratio(1200, 1000) == 1.0);
}

static void test_packet_offset_loop_bounds(void)
{
	/* net layout: 27-byte packet, timestamp at offset 11 */
	CHECK_EQ(msg_packet_count(0, MSG_NET_PKT_SIZE, MSG_NET_TS_OFFSET), 0);
	CHECK_EQ(msg_packet_count(26, MSG_NET_PKT_SIZE, MSG_NET_TS_OFFSET), 0);
	CHECK_EQ(msg_packet_count(27, MSG_NET_PKT_SIZE, MSG_NET_TS_OFFSET), 1);
	CHECK_EQ(msg_packet_count(53, MSG_NET_PKT_SIZE, MSG_NET_TS_OFFSET), 1);
	/* 2.5 packets = 67 bytes -> 2 packets */
	CHECK_EQ(msg_packet_count(67, MSG_NET_PKT_SIZE, MSG_NET_TS_OFFSET), 2);
	CHECK_EQ(msg_packet_ts_offset(0, MSG_NET_PKT_SIZE, MSG_NET_TS_OFFSET),
		 11ULL);
	CHECK_EQ(msg_packet_ts_offset(1, MSG_NET_PKT_SIZE, MSG_NET_TS_OFFSET),
		 38ULL);
	CHECK_EQ(msg_packet_count(216, MSG_NET_PKT_SIZE, MSG_NET_TS_OFFSET),
		 MSG_MAX_PKTS_PER_READ);
	CHECK_EQ(msg_packet_ts_offset(7, MSG_NET_PKT_SIZE, MSG_NET_TS_OFFSET),
		 200ULL);
	CHECK_EQ(msg_packet_count(1000, MSG_NET_PKT_SIZE, MSG_NET_TS_OFFSET),
		 MSG_MAX_PKTS_PER_READ);

	/* unix layout: 32-byte packet, timestamp at offset 0 */
	CHECK_EQ(msg_packet_count(16, MSG_UNIX_PKT_SIZE, MSG_UNIX_TS_OFFSET),
		 0);
	CHECK_EQ(msg_packet_count(31, MSG_UNIX_PKT_SIZE, MSG_UNIX_TS_OFFSET),
		 0);
	CHECK_EQ(msg_packet_count(32, MSG_UNIX_PKT_SIZE, MSG_UNIX_TS_OFFSET),
		 1);
	/* 2.5 packets = 80 bytes -> 2 packets */
	CHECK_EQ(msg_packet_count(80, MSG_UNIX_PKT_SIZE, MSG_UNIX_TS_OFFSET),
		 2);
	CHECK_EQ(msg_packet_ts_offset(0, MSG_UNIX_PKT_SIZE, MSG_UNIX_TS_OFFSET),
		 0ULL);
	CHECK_EQ(msg_packet_ts_offset(1, MSG_UNIX_PKT_SIZE, MSG_UNIX_TS_OFFSET),
		 32ULL);
	CHECK_EQ(msg_packet_count(256, MSG_UNIX_PKT_SIZE, MSG_UNIX_TS_OFFSET),
		 MSG_MAX_PKTS_PER_READ);
	CHECK_EQ(msg_packet_ts_offset(7, MSG_UNIX_PKT_SIZE, MSG_UNIX_TS_OFFSET),
		 224ULL);
	CHECK_EQ(msg_packet_count(4096, MSG_UNIX_PKT_SIZE, MSG_UNIX_TS_OFFSET),
		 MSG_MAX_PKTS_PER_READ);

	/* invalid layouts */
	CHECK_EQ(msg_packet_count(100, 0, 0), 0);
	CHECK_EQ(msg_packet_count(100, 20, 10), 0);
	CHECK_EQ(msg_packet_count(100, 32, UINT32_MAX), 0);
}

static void test_timespec_latency_validation(void)
{
	__u64 now = 10ULL * 1000000000ULL + 500000ULL;
	__u64 lat = 12345;

	CHECK_EQ(msg_timespec_latency(now, 10, 0, &lat), 1);
	CHECK_EQ(lat, 500000ULL);

	/* zero timestamp rejected */
	CHECK_EQ(msg_timespec_latency(now, 0, 0, &lat), 0);
	/* negative fields rejected */
	CHECK_EQ(msg_timespec_latency(now, -1, 0, &lat), 0);
	CHECK_EQ(msg_timespec_latency(now, 10, -5, &lat), 0);
	/* invalid tv_nsec >= 1e9 rejected */
	CHECK_EQ(msg_timespec_latency(now, 10, 1000000000LL, &lat), 0);
	/* future timestamp rejected */
	CHECK_EQ(msg_timespec_latency(now, 10, 600000LL, &lat), 0);
	/* too old (> 60s) rejected */
	CHECK_EQ(msg_timespec_latency(100ULL * 1000000000ULL, 10, 0, &lat), 0);
	/* huge tv_sec overflow guard */
	CHECK_EQ(msg_timespec_latency(now, 100000000000LL, 0, &lat), 0);
}

static void test_percpu_sum_and_interval(void)
{
	struct msg_stats percpu[4], cur, prev;
	struct msg_report r;

	memset(percpu, 0, sizeof(percpu));
	percpu[0].count = 40;
	percpu[0].stale = 1;
	percpu[0].hist[5] = 40;
	percpu[0].max_ns = 30000;
	percpu[0].max_epoch = 7;

	percpu[1].count = 60;
	percpu[1].stale = 2;
	percpu[1].hist[5] = 58;
	percpu[1].hist[12] = 2;
	percpu[1].max_ns = 2500000;
	percpu[1].max_epoch = 7;

	/* Stale epoch on CPU 2 must be ignored for max_ns */
	percpu[2].max_ns = 99999999ULL;
	percpu[2].max_epoch = 6;

	msg_sum_percpu(percpu, ARRAY_SIZE(percpu), 7, &cur);
	CHECK_EQ(cur.count, 100ULL);
	CHECK_EQ(cur.stale, 3ULL);
	CHECK_EQ(cur.hist[5], 98ULL);
	CHECK_EQ(cur.hist[12], 2ULL);
	CHECK_EQ(cur.max_ns, 2500000ULL);
	CHECK_EQ(cur.max_epoch, 7ULL);

	/* Empty interval */
	prev = cur;
	msg_interval(&cur, &prev, &r);
	CHECK_EQ(r.count, 0ULL);
	CHECK_EQ(r.p50_us, 0ULL);
	CHECK_EQ(r.p99_us, 0ULL);
	CHECK_EQ(r.max_us, 0ULL);
	CHECK(r.stale_ratio == 0.0);

	/* Normal interval */
	memset(&prev, 0, sizeof(prev));
	msg_interval(&cur, &prev, &r);
	CHECK_EQ(r.count, 100ULL);
	CHECK(r.p50_us <= r.p99_us && r.p99_us <= r.max_us);
	CHECK_EQ(r.max_us, 2500ULL);
	CHECK(near_d(r.stale_ratio, 0.03, 1e-9));

	/* Clamp when real max_ns is below bucket upper bound */
	memset(&cur, 0, sizeof(cur));
	cur.count = 1;
	cur.hist[6] = 1;    /* [32, 64) -> midpoint ~48 */
	cur.max_ns = 33000; /* 33 us */
	msg_interval(&cur, &prev, &r);
	CHECK_EQ(r.max_us, 33ULL);
	CHECK(r.p99_us <= r.max_us);
	CHECK(r.p50_us <= r.p99_us);

	/* Epoch-boundary race: cur->max_ns == 0 while delta hist non-empty */
	cur.max_ns = 0;
	msg_interval(&cur, &prev, &r);
	CHECK_EQ(r.count, 1ULL);
	CHECK(r.p50_us <= r.p99_us && r.p99_us <= r.max_us);
	CHECK(r.max_us >= 32ULL);

	/* Map reset underflow: cur < prev takes cur whole */
	memset(&prev, 0, sizeof(prev));
	prev.count = 500;
	prev.stale = 50;
	prev.hist[5] = 500;
	memset(&cur, 0, sizeof(cur));
	cur.count = 10;
	cur.stale = 1;
	cur.hist[4] = 10;
	cur.max_ns = 12000;
	msg_interval(&cur, &prev, &r);
	CHECK_EQ(r.count, 10ULL);
	CHECK(near_d(r.stale_ratio, 0.1, 1e-9));
	CHECK_EQ(r.max_us, 12ULL);
}

static void test_json_format_and_enospc(void)
{
	struct sample_meta m = {
		.ts_ms = 1765300001000LL, .pid = 4242, .interval_ms = 1000};
	struct syscall_stats s;
	struct msg_report mr = {
		.count = 1000,
		.p50_us = 24,
		.p99_us = 85,
		.max_us = 120,
		.stale_ratio = 0.0020,
	};
	char buf[1024];
	char tiny[128];
	int n;

	memset(&s, 0, sizeof(s));
	n = format_sample_msg(buf, sizeof(buf), &m, &s, NULL, -1, NULL, NULL,
			      -1, &mr);
	CHECK(n > 0);
	CHECK(strstr(buf, "\"msg\":{\"count\":1000,\"p50_us\":24,"
			  "\"p99_us\":85,\"max_us\":120,"
			  "\"stale_ratio\":0.0020}") != NULL);

	/* Absent when msg == NULL */
	n = format_sample_msg(buf, sizeof(buf), &m, &s, NULL, -1, NULL, NULL,
			      -1, NULL);
	CHECK(n > 0);
	CHECK(strstr(buf, "\"msg\"") == NULL);

	/* Buffer too small -> -ENOSPC */
	CHECK_EQ(format_sample_msg(tiny, sizeof(tiny), &m, &s, NULL, -1, NULL,
				   NULL, -1, &mr),
		 -ENOSPC);
}

static int parse_cli(struct observer_opts *o, char *err, size_t errlen,
		     const char *a0, const char *a1, const char *a2,
		     const char *a3)
{
	char *argv[5];
	int argc = 0;

	if (a0)
		argv[argc++] = (char *)a0;
	if (a1)
		argv[argc++] = (char *)a1;
	if (a2)
		argv[argc++] = (char *)a2;
	if (a3)
		argv[argc++] = (char *)a3;
	argv[argc] = NULL;
	return observer_parse_args(argc, argv, o, err, errlen);
}

static void test_cli_stale_us(void)
{
	struct observer_opts o;
	char err[128];

	CHECK_EQ(
		parse_cli(&o, err, sizeof(err), "observer", "4242", NULL, NULL),
		0);
	CHECK_EQ(o.stale_us, 1000);

	CHECK_EQ(parse_cli(&o, err, sizeof(err), "observer", "--stale-us",
			   "500", "4242"),
		 0);
	CHECK_EQ(o.stale_us, 500);

	CHECK_EQ(parse_cli(&o, err, sizeof(err), "observer", "--stale-us", "0",
			   "4242"),
		 0);
	CHECK_EQ(o.stale_us, 0);

	CHECK_EQ(parse_cli(&o, err, sizeof(err), "observer", "--stale-us", "-1",
			   "4242"),
		 -1);
	CHECK(err[0] != '\0');

	CHECK_EQ(parse_cli(&o, err, sizeof(err), "observer", "--stale-us",
			   "abc", "4242"),
		 -1);
	CHECK(err[0] != '\0');

	CHECK_EQ(parse_cli(&o, err, sizeof(err), "observer", "--stale-us", NULL,
			   NULL),
		 -1);
	CHECK(err[0] != '\0');
}

int main(void)
{
	RUN(test_ns_to_us_rounding);
	RUN(test_log2_bucket_boundaries);
	RUN(test_percentile_empty_and_single_bucket);
	RUN(test_percentile_100_samples);
	RUN(test_stale_ratio_math);
	RUN(test_packet_offset_loop_bounds);
	RUN(test_timespec_latency_validation);
	RUN(test_percpu_sum_and_interval);
	RUN(test_json_format_and_enospc);
	RUN(test_cli_stale_us);
	return check_report();
}
