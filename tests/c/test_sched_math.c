// SPDX-License-Identifier: GPL-2.0
/* Unit tests for the scheduler metrics (D2.2): the per-thread state
 * machine shared with BPF, the per-CPU sum, the interval delta,
 * cpu_percent and the C1 JSON fields.
 */
#include <errno.h>
#include <string.h>
#include <linux/types.h>

#include "check.h"
#include "observer/buckets.h"
#include "observer/observer.h"
#include "observer/sched.h"
#include "observer/sched_account.h"

#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))

static struct sched_delta step(struct sched_thread *t, __u32 ev, __u64 now)
{
	struct sched_delta d;

	memset(&d, 0xff, sizeof(d)); /* must be fully written */
	sched_account(t, ev, now, &d);
	return d;
}

static int delta_is_zero(const struct sched_delta *d)
{
	return d->on_cpu_ns == 0 && d->delay_ns == 0 &&
	       d->off_blocked_ns == 0 && d->off_runnable_ns == 0 &&
	       d->voluntary == 0 && d->involuntary == 0 && d->has_delay == 0;
}

/* ---- cpu_percent ---- */

static void test_cpu_percent(void)
{
	CHECK(sched_cpu_percent(500000000ULL, 1000000000ULL) == 50.0);
	CHECK(sched_cpu_percent(0, 1000000000ULL) == 0.0);
	/* two threads busy for the whole interval */
	CHECK(sched_cpu_percent(2000000000ULL, 1000000000ULL) == 200.0);
}

static void test_cpu_percent_zero_interval_is_zero(void)
{
	double p = sched_cpu_percent(123456, 0);

	CHECK(p == 0.0); /* not NaN, not inf, no crash */
}

/* ---- runnable delay histogram: same buckets as syscalls ---- */

static void test_delay_bucket_edges(void)
{
	struct sched_thread t;
	struct sched_delta d;
	static const struct {
		__u64 delay;
		__u32 bucket;
	} cases[] = {
		{ 9999, 0 },	{ 10000, 1 },	  { 99999, 1 },
		{ 100000, 2 },	{ 999999, 2 },	  { 1000000, 3 },
		{ 9999999, 3 }, { 10000000, 4 },
	};
	unsigned int i;

	for (i = 0; i < ARRAY_SIZE(cases); i++) {
		memset(&t, 0, sizeof(t));
		step(&t, SCHED_EV_SWITCH_IN, 1000);
		step(&t, SCHED_EV_PREEMPT, 2000);
		d = step(&t, SCHED_EV_SWITCH_IN, 2000 + cases[i].delay);
		CHECK_EQ(d.has_delay, 1);
		CHECK_EQ(d.delay_ns, cases[i].delay);
		CHECK_EQ(duration_bucket(d.delay_ns), cases[i].bucket);
	}
}

/* ---- the state machine ---- */

static void test_preempt_then_switch_in(void)
{
	struct sched_thread t;
	struct sched_delta d;

	memset(&t, 0, sizeof(t));
	step(&t, SCHED_EV_SWITCH_IN, 100);

	d = step(&t, SCHED_EV_PREEMPT, 1100);
	CHECK_EQ(d.on_cpu_ns, 1000);
	CHECK_EQ(d.involuntary, 1);
	CHECK_EQ(d.voluntary, 0);
	CHECK_EQ(d.has_delay, 0);
	CHECK_EQ(t.state, SCHED_RUNNABLE);

	d = step(&t, SCHED_EV_SWITCH_IN, 1600);
	CHECK_EQ(d.has_delay, 1);
	CHECK_EQ(d.delay_ns, 500);
	CHECK_EQ(d.off_runnable_ns, 500);
	CHECK_EQ(d.off_blocked_ns, 0);
	CHECK_EQ(d.on_cpu_ns, 0);
	CHECK_EQ(d.involuntary + d.voluntary, 0); /* switch-in isn't a switch */
	CHECK_EQ(t.state, SCHED_ON_CPU);
}

static void test_block_wake_switch_in(void)
{
	struct sched_thread t;
	struct sched_delta d;

	memset(&t, 0, sizeof(t));
	step(&t, SCHED_EV_SWITCH_IN, 1000);

	d = step(&t, SCHED_EV_BLOCK, 3000);
	CHECK_EQ(d.on_cpu_ns, 2000);
	CHECK_EQ(d.voluntary, 1);
	CHECK_EQ(d.involuntary, 0);
	CHECK_EQ(t.state, SCHED_BLOCKED);

	d = step(&t, SCHED_EV_WAKEUP, 8000);
	CHECK(delta_is_zero(&d));
	CHECK_EQ(t.state, SCHED_RUNNABLE);

	d = step(&t, SCHED_EV_SWITCH_IN, 8300);
	CHECK_EQ(d.has_delay, 1);
	CHECK_EQ(d.delay_ns, 300);
	CHECK_EQ(d.off_runnable_ns, 300);
	CHECK_EQ(d.off_blocked_ns, 5000);
}

static void test_wake_without_block_changes_nothing(void)
{
	struct sched_thread t;
	struct sched_delta d;

	/* woken while on the CPU */
	memset(&t, 0, sizeof(t));
	step(&t, SCHED_EV_SWITCH_IN, 1000);
	d = step(&t, SCHED_EV_WAKEUP, 1500);
	CHECK(delta_is_zero(&d));
	CHECK_EQ(t.state, SCHED_ON_CPU);
	d = step(&t, SCHED_EV_PREEMPT, 2000);
	CHECK_EQ(d.on_cpu_ns, 1000); /* on_since not reset by the wakeup */

	/* woken while already runnable: the wait started at the preempt */
	d = step(&t, SCHED_EV_WAKEUP, 2500);
	CHECK(delta_is_zero(&d));
	d = step(&t, SCHED_EV_SWITCH_IN, 3000);
	CHECK_EQ(d.delay_ns, 1000);
}

static void test_first_sight_switch_in_counts_nothing(void)
{
	struct sched_thread t;
	struct sched_delta d;

	memset(&t, 0, sizeof(t));
	d = step(&t, SCHED_EV_SWITCH_IN, 5000);
	CHECK(delta_is_zero(&d));
	CHECK_EQ(t.state, SCHED_ON_CPU);

	d = step(&t, SCHED_EV_PREEMPT, 6000);
	CHECK_EQ(d.on_cpu_ns, 1000);
}

static void test_first_sight_switch_out_counts_the_switch_only(void)
{
	struct sched_thread t;
	struct sched_delta d;

	memset(&t, 0, sizeof(t));
	d = step(&t, SCHED_EV_PREEMPT, 5000);
	CHECK_EQ(d.on_cpu_ns, 0); /* unknown start */
	CHECK_EQ(d.involuntary, 1);

	memset(&t, 0, sizeof(t));
	d = step(&t, SCHED_EV_BLOCK, 5000);
	CHECK_EQ(d.on_cpu_ns, 0);
	CHECK_EQ(d.voluntary, 1);
}

static void test_first_sight_wakeup_new_thread(void)
{
	struct sched_thread t;
	struct sched_delta d;

	/* sched_wakeup_new: a new thread waits for its first CPU */
	memset(&t, 0, sizeof(t));
	d = step(&t, SCHED_EV_WAKEUP, 5000);
	CHECK(delta_is_zero(&d));
	d = step(&t, SCHED_EV_SWITCH_IN, 5700);
	CHECK_EQ(d.has_delay, 1);
	CHECK_EQ(d.delay_ns, 700);
	CHECK_EQ(d.off_runnable_ns, 700);
	CHECK_EQ(d.off_blocked_ns, 0); /* never blocked as far as we know */
}

static void test_missed_wakeup_counts_as_blocked(void)
{
	struct sched_thread t;
	struct sched_delta d;

	memset(&t, 0, sizeof(t));
	step(&t, SCHED_EV_SWITCH_IN, 1000);
	step(&t, SCHED_EV_BLOCK, 2000);
	d = step(&t, SCHED_EV_SWITCH_IN, 9000);
	CHECK_EQ(d.has_delay, 0);
	CHECK_EQ(d.delay_ns, 0);
	CHECK_EQ(d.off_blocked_ns, 7000);
	CHECK_EQ(d.off_runnable_ns, 0);
}

static void test_clock_going_backwards_is_ignored(void)
{
	struct sched_thread t, before;
	struct sched_delta d;

	memset(&t, 0, sizeof(t));
	step(&t, SCHED_EV_SWITCH_IN, 5000);
	before = t;

	d = step(&t, SCHED_EV_PREEMPT, 4000);
	CHECK(delta_is_zero(&d));
	CHECK(memcmp(&t, &before, sizeof(t)) == 0);

	d = step(&t, SCHED_EV_PREEMPT, 6000);
	CHECK_EQ(d.on_cpu_ns, 1000);
	CHECK_EQ(d.involuntary, 1);
}

static void test_inflight(void)
{
	struct sched_thread t;

	memset(&t, 0, sizeof(t));
	CHECK_EQ(sched_inflight_ns(&t, 9000), 0); /* never seen */

	step(&t, SCHED_EV_SWITCH_IN, 1000);
	CHECK_EQ(sched_inflight_ns(&t, 4000), 3000);
	CHECK_EQ(sched_inflight_ns(&t, 500), 0); /* now before on_since */

	step(&t, SCHED_EV_BLOCK, 4000);
	CHECK_EQ(sched_inflight_ns(&t, 9000), 0);
}

/* ---- per-CPU sum ---- */

static void test_sum_percpu(void)
{
	struct sched_stats pc[3], tot;

	memset(pc, 0, sizeof(pc));
	pc[0].cpu_ns = 100;
	pc[0].voluntary = 1;
	pc[0].delay_hist[0] = 2;
	pc[0].threads = 3;
	pc[0].threads_ts = 50;
	pc[1].cpu_ns = 200;
	pc[1].involuntary = 4;
	pc[1].delay_ns = 30;
	pc[1].delay_hist[4] = 1;
	pc[1].off_blocked_ns = 7;
	pc[1].off_runnable_ns = 8;
	pc[1].migrations = 2;
	pc[1].threads = 5; /* newest snapshot wins, not the sum */
	pc[1].threads_ts = 90;
	pc[2].cpu_ns = 300;
	pc[2].threads = 4;
	pc[2].threads_ts = 70;

	memset(&tot, 0xff, sizeof(tot));
	sched_sum_percpu(pc, 3, &tot);
	CHECK_EQ(tot.cpu_ns, 600);
	CHECK_EQ(tot.voluntary, 1);
	CHECK_EQ(tot.involuntary, 4);
	CHECK_EQ(tot.delay_ns, 30);
	CHECK_EQ(tot.delay_hist[0], 2);
	CHECK_EQ(tot.delay_hist[4], 1);
	CHECK_EQ(tot.delay_hist[1], 0);
	CHECK_EQ(tot.off_blocked_ns, 7);
	CHECK_EQ(tot.off_runnable_ns, 8);
	CHECK_EQ(tot.migrations, 2);
	CHECK_EQ(tot.threads, 5);
	CHECK_EQ(tot.threads_ts, 90);
}

static void test_sum_percpu_threads_never_seen(void)
{
	struct sched_stats pc[2], tot;

	memset(pc, 0, sizeof(pc));
	pc[0].cpu_ns = 5;
	sched_sum_percpu(pc, 2, &tot);
	CHECK_EQ(tot.threads_ts, 0);
	CHECK_EQ(tot.cpu_ns, 5);
}

/* ---- interval delta ---- */

static void test_interval_delta(void)
{
	struct sched_stats prev, cur;
	struct sched_report r;

	memset(&prev, 0, sizeof(prev));
	memset(&cur, 0, sizeof(cur));
	prev.voluntary = 10;
	prev.involuntary = 3;
	prev.delay_ns = 1000;
	prev.delay_hist[1] = 4;
	prev.off_blocked_ns = 50;
	prev.off_runnable_ns = 60;
	prev.migrations = 1;
	cur.voluntary = 110;
	cur.involuntary = 5;
	cur.delay_ns = 501000;
	cur.delay_hist[1] = 6;
	cur.delay_hist[2] = 1;
	cur.off_blocked_ns = 550;
	cur.off_runnable_ns = 560;
	cur.migrations = 51;
	cur.threads = 5;
	cur.threads_ts = 123;

	sched_interval(&cur, &prev, 1500000000ULL, 1000000000ULL,
		       1000000000ULL, &r);
	CHECK_EQ(r.cpu_time_ns, 1500000000ULL); /* cumulative */
	CHECK(r.cpu_percent == 50.0);
	CHECK_EQ(r.voluntary, 100);
	CHECK_EQ(r.involuntary, 2);
	CHECK_EQ(r.delay_ns, 500000);
	CHECK_EQ(r.delay_hist[1], 2);
	CHECK_EQ(r.delay_hist[2], 1);
	CHECK_EQ(r.delay_hist[0], 0);
	CHECK_EQ(r.off_blocked_ns, 500);
	CHECK_EQ(r.off_runnable_ns, 500);
	CHECK_EQ(r.migrations, 50);
	CHECK_EQ(r.threads, 5);
}

static void test_interval_first_sample_and_unknown_threads(void)
{
	struct sched_stats prev, cur;
	struct sched_report r;

	memset(&prev, 0, sizeof(prev));
	memset(&cur, 0, sizeof(cur));
	cur.voluntary = 7;
	sched_interval(&cur, &prev, 0, 0, 1000000000ULL, &r);
	CHECK_EQ(r.voluntary, 7);
	CHECK(r.cpu_percent == 0.0);
	CHECK(r.threads == -1); /* never seen: the key is left out */
}

static void test_interval_recreated_key_takes_cur(void)
{
	struct sched_stats prev, cur;
	struct sched_report r;

	memset(&prev, 0, sizeof(prev));
	memset(&cur, 0, sizeof(cur));
	prev.voluntary = 1000;
	prev.migrations = 40;
	cur.voluntary = 4;
	cur.migrations = 2;
	sched_interval(&cur, &prev, 0, 0, 1000000000ULL, &r);
	CHECK_EQ(r.voluntary, 4);
	CHECK_EQ(r.migrations, 2);
}

static void test_interval_cpu_going_down_counts_zero(void)
{
	struct sched_stats z;
	struct sched_report r;

	memset(&z, 0, sizeof(z));
	/* an in-flight slice read late last time, then not this time */
	sched_interval(&z, &z, 900, 1000, 1000000000ULL, &r);
	CHECK(r.cpu_percent == 0.0);
	CHECK_EQ(r.cpu_time_ns, 900);
}

static void test_interval_zero_length(void)
{
	struct sched_stats z;
	struct sched_report r;

	memset(&z, 0, sizeof(z));
	sched_interval(&z, &z, 5000000, 0, 0, &r);
	CHECK(r.cpu_percent == 0.0);
}

/* ---- C1 JSON fields ---- */

static void sample_report(struct sched_report *r)
{
	memset(r, 0, sizeof(*r));
	r->cpu_time_ns = 1234567890ULL;
	r->cpu_percent = 99.84;
	r->voluntary = 1;
	r->involuntary = 2;
	r->delay_ns = 250000;
	r->delay_hist[0] = 1;
	r->delay_hist[1] = 2;
	r->off_blocked_ns = 10000000;
	r->off_runnable_ns = 250000;
	r->migrations = 4;
	r->threads = 5;
}

static void test_json_fields(void)
{
	struct sched_report r;
	char buf[512] = "{\"x\":1";
	size_t off = strlen(buf);

	sample_report(&r);
	CHECK_EQ(sched_append_json(buf, sizeof(buf), &off, &r), 0);
	CHECK_STR_EQ(buf, "{\"x\":1"
			  ",\"cpu_time_ms\":1234"
			  ",\"cpu_percent\":99.8"
			  ",\"context_switches\":3"
			  ",\"voluntary_switches\":1"
			  ",\"involuntary_switches\":2"
			  ",\"runnable_delay_ms\":0.250"
			  ",\"runnable_delay_histogram_us\":[1,2,0,0,0]"
			  ",\"off_cpu_blocked_ms\":10.000"
			  ",\"off_cpu_runnable_ms\":0.250"
			  ",\"cpu_migrations\":4"
			  ",\"threads\":5");
	CHECK_EQ(off, strlen(buf));
}

static void test_json_unknown_threads_left_out(void)
{
	struct sched_report r;
	char buf[512] = "";
	size_t off = 0;

	sample_report(&r);
	r.threads = -1;
	CHECK_EQ(sched_append_json(buf, sizeof(buf), &off, &r), 0);
	CHECK(strstr(buf, "\"threads\"") == NULL);
	CHECK(strstr(buf, "\"cpu_migrations\":4") != NULL);
}

static void test_json_too_small_is_an_error(void)
{
	struct sched_report r;
	char buf[40] = "";
	size_t off = 0;

	sample_report(&r);
	CHECK_EQ(sched_append_json(buf, sizeof(buf), &off, &r), -ENOSPC);
}

int main(void)
{
	RUN(test_cpu_percent);
	RUN(test_cpu_percent_zero_interval_is_zero);
	RUN(test_delay_bucket_edges);
	RUN(test_preempt_then_switch_in);
	RUN(test_block_wake_switch_in);
	RUN(test_wake_without_block_changes_nothing);
	RUN(test_first_sight_switch_in_counts_nothing);
	RUN(test_first_sight_switch_out_counts_the_switch_only);
	RUN(test_first_sight_wakeup_new_thread);
	RUN(test_missed_wakeup_counts_as_blocked);
	RUN(test_clock_going_backwards_is_ignored);
	RUN(test_inflight);
	RUN(test_sum_percpu);
	RUN(test_sum_percpu_threads_never_seen);
	RUN(test_interval_delta);
	RUN(test_interval_first_sample_and_unknown_threads);
	RUN(test_interval_recreated_key_takes_cur);
	RUN(test_interval_cpu_going_down_counts_zero);
	RUN(test_interval_zero_length);
	RUN(test_json_fields);
	RUN(test_json_unknown_threads_left_out);
	RUN(test_json_too_small_is_an_error);
	return check_report();
}
