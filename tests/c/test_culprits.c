// SPDX-License-Identifier: GPL-2.0
/* Unit tests for wait culprits (D2.3): the per-CPU slice history and wait
 * split shared with BPF, the merge across CPUs and intervals, the top 5,
 * and the C1 "wait_culprits" / "slow_wait" JSON.
 */
#include <errno.h>
#include <string.h>
#include <linux/types.h>

#include "check.h"
#include "observer/observer.h"
#include "observer/culprit_account.h"
#include "observer/culprits.h"
#include "observer/stats.h"

#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))

#define TARGET 50
#define BACKUP 77
#define PRODUCER 60

static __u64 charged_to(const struct culprit_charge *c, int n, __u32 tgid)
{
	__u64 sum = 0;
	int i;

	for (i = 0; i < n; i++)
		if (c[i].tgid == tgid)
			sum += c[i].ns;
	return sum;
}

/* dst is a char[OBSERVER_COMM_LEN] */
static void set_comm(char *dst, const char *s)
{
	memset(dst, 0, OBSERVER_COMM_LEN);
	memcpy(dst, s, strnlen(s, OBSERVER_COMM_LEN - 1));
}

/* ---- comm copy ---- */

static void test_copy_comm_unterminated_16_bytes(void)
{
	const char src[OBSERVER_COMM_LEN] = {'a', 'b', 'c', 'd', 'e', 'f',
					     'g', 'h', 'i', 'j', 'k', 'l',
					     'm', 'n', 'o', 'p'};
	char dst[OBSERVER_COMM_LEN + 1];

	memset(dst, 'X', sizeof(dst));
	culprit_copy_comm(dst, src);
	CHECK_STR_EQ(dst, "abcdefghijklmno");
	CHECK_EQ(dst[OBSERVER_COMM_LEN], 'X'); /* nothing written past 16 */
}

static void test_copy_comm_short_is_nul_padded(void)
{
	const char src[OBSERVER_COMM_LEN] = {'a', 'b', 0, 'g', 'a', 'r', 'b'};
	char dst[OBSERVER_COMM_LEN];
	int i;

	memset(dst, 'X', sizeof(dst));
	culprit_copy_comm(dst, src);
	CHECK_STR_EQ(dst, "ab");
	for (i = 2; i < OBSERVER_COMM_LEN; i++)
		CHECK_EQ(dst[i], 0);
}

/* ---- the slice history and the wait split (shared with BPF) ---- */

static void test_last_task_is_not_blamed_for_the_whole_wait(void)
{
	struct cpu_slices h;
	struct culprit_charge c[CULPRIT_HIST];
	int n, best;

	memset(&h, 0, sizeof(h));
	culprit_record(&h, 0, "swapper/3", 1000);	/* idle [0, 1000] */
	culprit_record(&h, BACKUP, "backup-job", 4000); /* [1000, 4000] */
	culprit_record(&h, PRODUCER, "feed-net", 4010); /* [4000, 4010] */
	/* the target waited from 1000 and gets the CPU at 4010 */
	n = culprit_split(&h, 1000, 4010, c);
	CHECK_EQ(n, 2);
	CHECK_EQ(charged_to(c, n, BACKUP), 3000);
	CHECK_EQ(charged_to(c, n, PRODUCER), 10);
	CHECK_EQ(charged_to(c, n, 0), 0); /* idle is never a culprit */
	best = culprit_biggest(c, n);
	CHECK(best >= 0);
	if (best >= 0) {
		CHECK_EQ(c[best].tgid, BACKUP);
		CHECK_STR_EQ(h.s[c[best].slot].comm, "backup-job");
	}
}

static void test_same_process_in_several_slices(void)
{
	struct cpu_slices h;
	struct culprit_charge c[CULPRIT_HIST];
	int n;

	memset(&h, 0, sizeof(h));
	culprit_record(&h, BACKUP, "backup-job", 3000);
	culprit_record(&h, PRODUCER, "feed-net", 3010);
	culprit_record(&h, BACKUP, "backup-job", 6000);
	n = culprit_split(&h, 1000, 6000, c);
	CHECK_EQ(n, 3);
	CHECK_EQ(charged_to(c, n, BACKUP), 2000 + 2990);
	CHECK_EQ(charged_to(c, n, PRODUCER), 10);
}

static void test_only_the_overlap_is_charged(void)
{
	struct cpu_slices h;
	struct culprit_charge c[CULPRIT_HIST];
	int n;

	memset(&h, 0, sizeof(h));
	/* first slice after attach: start unknown (0) */
	culprit_record(&h, BACKUP, "backup-job", 5000);
	CHECK_EQ(h.s[0].start, 0);
	CHECK_EQ(h.cur_since, 5000);
	n = culprit_split(&h, 2000, 5000, c);
	CHECK_EQ(n, 1);
	CHECK_EQ(charged_to(c, n, BACKUP), 3000);

	/* a slice that ended before the wait began */
	n = culprit_split(&h, 5000, 9000, c);
	CHECK_EQ(n, 0);
	CHECK_EQ(culprit_biggest(c, n), -1);
}

static void test_self_contention_is_charged_to_own_pid(void)
{
	struct cpu_slices h;
	struct culprit_charge c[CULPRIT_HIST];
	int n;

	memset(&h, 0, sizeof(h));
	culprit_record(&h, 0, "swapper/1", 100);
	/* another thread of the waiting process held the CPU */
	culprit_record(&h, TARGET, "md-worker", 2100);
	n = culprit_split(&h, 100, 2100, c);
	CHECK_EQ(n, 1);
	CHECK_EQ(c[0].tgid, TARGET);
	CHECK_EQ(c[0].ns, 2000);
}

static void test_wait_on_idle_cpu_has_no_culprit(void)
{
	struct cpu_slices h;
	struct culprit_charge c[CULPRIT_HIST];

	memset(&h, 0, sizeof(h));
	culprit_record(&h, 0, "swapper/2", 1500); /* wakeup latency only */
	CHECK_EQ(culprit_split(&h, 1000, 1500, c), 0);
}

static void test_empty_history_charges_nothing(void)
{
	struct cpu_slices h;
	struct culprit_charge c[CULPRIT_HIST];

	memset(&h, 0, sizeof(h));
	CHECK_EQ(culprit_split(&h, 0, 1000000, c), 0);
}

static void test_history_wraps_and_forgets_old_slices(void)
{
	struct cpu_slices h;
	struct culprit_charge c[CULPRIT_HIST];
	int i, n;

	memset(&h, 0, sizeof(h));
	/* 20 slices of 100 ns: [0,100] [100,200] ... [1900,2000] */
	for (i = 1; i <= 20; i++)
		culprit_record(&h, 1000 + i, "worker", i * 100);
	CHECK_EQ(h.next, 20 % CULPRIT_HIST);
	n = culprit_split(&h, 0, 2000, c);
	CHECK_EQ(n, CULPRIT_HIST);
	/* only the newest 16 slices are left: 1600 ns of the 2000 */
	CHECK_EQ(charged_to(c, n, 1001), 0);
	CHECK_EQ(charged_to(c, n, 1004), 0);
	CHECK_EQ(charged_to(c, n, 1005), 100);
	CHECK_EQ(charged_to(c, n, 1020), 100);
}

static void test_biggest_ties_pick_lower_tgid(void)
{
	struct culprit_charge c[] = {
		{.tgid = 9, .slot = 0, .ns = 500},
		{.tgid = 4, .slot = 1, .ns = 500},
		{.tgid = 7, .slot = 2, .ns = 100},
	};

	CHECK_EQ(culprit_biggest(c, 3), 1);
	CHECK_EQ(culprit_biggest(c, 0), -1);
}

/* ---- merge across CPUs and intervals ---- */

static void test_add_sums_same_pid(void)
{
	struct culprit_entry t[4];
	int n = 0;

	n = culprit_add(t, n, 4, BACKUP, 3, 1000, "backup-job");
	n = culprit_add(t, n, 4, PRODUCER, 3, 10, "feed-net");
	n = culprit_add(t, n, 4, BACKUP, 3, 2000, "backup-job");
	CHECK_EQ(n, 2);
	CHECK_EQ(t[0].pid, BACKUP);
	CHECK_EQ(t[0].wait_ns, 3000);
	CHECK_EQ(t[0].cpu, 3);
	CHECK_STR_EQ(t[0].comm, "backup-job");
	CHECK_EQ(t[1].pid, PRODUCER);
	CHECK_EQ(t[1].wait_ns, 10);
}

static void test_add_zero_wait_adds_nothing(void)
{
	struct culprit_entry t[2];

	CHECK_EQ(culprit_add(t, 0, 2, BACKUP, 1, 0, "backup-job"), 0);
}

static void test_add_full_table_is_enospc(void)
{
	struct culprit_entry t[2];
	int n = 0;

	n = culprit_add(t, n, 2, 1, 0, 10, "a");
	n = culprit_add(t, n, 2, 2, 0, 10, "b");
	CHECK_EQ(culprit_add(t, n, 2, 3, 0, 10, "c"), -ENOSPC);
	/* a known pid still merges when full */
	CHECK_EQ(culprit_add(t, n, 2, 2, 0, 5, "b"), 2);
	CHECK_EQ(t[1].wait_ns, 15);
}

static void test_add_copies_unterminated_comm_safely(void)
{
	struct culprit_entry t[1];
	const char comm[OBSERVER_COMM_LEN] = {'0', '1', '2', '3', '4', '5',
					      '6', '7', '8', '9', 'a', 'b',
					      'c', 'd', 'e', 'f'};

	CHECK_EQ(culprit_add(t, 0, 1, BACKUP, 0, 10, comm), 1);
	CHECK_STR_EQ(t[0].comm, "0123456789abcde");
}

static void test_add_percpu_merges_cpus(void)
{
	struct culprit_stats pc[4];
	struct culprit_entry t[4];
	int n;

	memset(pc, 0, sizeof(pc));
	pc[1].wait_ns = 1000000;
	pc[1].waits = 2;
	set_comm(pc[1].comm, "old-name");
	pc[3].wait_ns = 5000000;
	pc[3].waits = 7;
	set_comm(pc[3].comm, "backup-job");
	n = culprit_add_percpu(t, 0, 4, BACKUP, pc, 4);
	CHECK_EQ(n, 1);
	CHECK_EQ(t[0].pid, BACKUP);
	CHECK_EQ(t[0].wait_ns, 6000000);
	CHECK_EQ(t[0].cpu, 3); /* where it took the most wait */
	CHECK_STR_EQ(t[0].comm, "backup-job");
}

static void test_add_percpu_all_zero_adds_nothing(void)
{
	struct culprit_stats pc[2];
	struct culprit_entry t[2];

	memset(pc, 0, sizeof(pc));
	CHECK_EQ(culprit_add_percpu(t, 0, 2, BACKUP, pc, 2), 0);
}

static void test_merge_two_reads_same_pid(void)
{
	struct culprit_stats a[6], b[6];
	struct culprit_entry t[4];
	int n;

	memset(a, 0, sizeof(a));
	memset(b, 0, sizeof(b));
	a[2].wait_ns = 4000;
	set_comm(a[2].comm, "backup-job");
	b[2].wait_ns = 3000;
	set_comm(b[2].comm, "backup-job");
	b[5].wait_ns = 5000;
	set_comm(b[5].comm, "backup-job");
	n = culprit_add_percpu(t, 0, 4, BACKUP, a, 6);
	n = culprit_add_percpu(t, n, 4, BACKUP, b, 6);
	CHECK_EQ(n, 1);
	CHECK_EQ(t[0].wait_ns, 12000);
	CHECK_EQ(t[0].cpu, 2); /* 7000 on CPU 2 beats 5000 on CPU 5 */
}

/* ---- top 5 ---- */

static void test_top_sorts_by_wait_then_pid_and_cuts(void)
{
	static const struct {
		__u32 pid;
		__u64 wait;
	} in[] = {
		{30, 100}, {10, 900}, {20, 500}, {5, 500},
		{40, 50},  {50, 700}, {60, 1},
	};
	static const __u32 want[] = {10, 50, 5, 20, 30};
	struct culprit_entry t[8];
	unsigned int i;
	int n = 0;

	for (i = 0; i < ARRAY_SIZE(in); i++)
		n = culprit_add(t, n, 8, in[i].pid, 0, in[i].wait, "x");
	CHECK_EQ(n, 7);
	n = culprit_top(t, n, CULPRIT_TOP_N);
	CHECK_EQ(n, 5);
	for (i = 0; i < ARRAY_SIZE(want); i++)
		CHECK_EQ(t[i].pid, want[i]);
}

static void test_top_fewer_than_n(void)
{
	struct culprit_entry t[2];
	int n = 0;

	n = culprit_add(t, n, 2, 1, 0, 10, "a");
	n = culprit_add(t, n, 2, 2, 0, 20, "b");
	CHECK_EQ(culprit_top(t, n, CULPRIT_TOP_N), 2);
	CHECK_EQ(t[0].pid, 2);
	CHECK_EQ(culprit_top(t, 0, CULPRIT_TOP_N), 0);
}

/* ---- JSON ---- */

static void test_json_two_entries(void)
{
	struct culprit_entry t[2];
	char buf[256];
	size_t off = 0;
	int n = 0;

	n = culprit_add(t, n, 2, 4411, 3, 12345678, "backup-job");
	n = culprit_add(t, n, 2, 4242, 3, 1000, "md-net-consumer");
	CHECK_EQ(culprit_append_json(buf, sizeof(buf), &off, t, n), 0);
	CHECK_STR_EQ(buf,
		     ",\"wait_culprits\":["
		     "{\"pid\":4411,\"comm\":\"backup-job\",\"cpu\":3,"
		     "\"wait_ms\":12.346},"
		     "{\"pid\":4242,\"comm\":\"md-net-consumer\",\"cpu\":3,"
		     "\"wait_ms\":0.001}]");
	CHECK_EQ(off, strlen(buf));
}

static void test_json_empty_list(void)
{
	char buf[64];
	size_t off = 0;

	CHECK_EQ(culprit_append_json(buf, sizeof(buf), &off, NULL, 0), 0);
	CHECK_STR_EQ(buf, ",\"wait_culprits\":[]");
}

static void test_json_escapes_comm(void)
{
	struct culprit_entry t[1];
	char buf[128];
	size_t off = 0;

	culprit_add(t, 0, 1, 7, 0, 1000000, "a\"b\\c");
	CHECK_EQ(culprit_append_json(buf, sizeof(buf), &off, t, 1), 0);
	CHECK_STR_EQ(buf, ",\"wait_culprits\":[{\"pid\":7,"
			  "\"comm\":\"a\\\"b\\\\c\",\"cpu\":0,"
			  "\"wait_ms\":1.000}]");
}

static void test_json_too_small_is_enospc(void)
{
	struct culprit_entry t[1];
	char buf[30];
	size_t off = 0;

	culprit_add(t, 0, 1, 4411, 3, 1000, "backup-job");
	CHECK_EQ(culprit_append_json(buf, sizeof(buf), &off, t, 1), -ENOSPC);
}

static void test_sample_line_with_culprits(void)
{
	struct sample_meta m = {
		.ts_ms = 1765300001000LL, .pid = 4242, .interval_ms = 1000};
	struct syscall_stats s;
	struct culprit_entry t[1];
	char buf[1024];
	const char *tail = ",\"wait_culprits\":[{\"pid\":4411,"
			   "\"comm\":\"backup-job\",\"cpu\":3,"
			   "\"wait_ms\":2.000}]}\n";
	int n;

	memset(&s, 0, sizeof(s));
	culprit_add(t, 0, 1, 4411, 3, 2000000, "backup-job");
	n = format_sample_all(buf, sizeof(buf), &m, &s, NULL, -1, NULL, t, 1);
	CHECK(n > 0);
	CHECK(n > (int)strlen(tail) && !strcmp(buf + n - strlen(tail), tail));

	/* nculprits < 0: key left out, same as format_sample_full */
	n = format_sample_all(buf, sizeof(buf), &m, &s, NULL, -1, NULL, NULL,
			      -1);
	CHECK(n > 0);
	CHECK(!strstr(buf, "wait_culprits"));
}

static void test_slow_wait_line(void)
{
	struct slow_wait w = {
		.pid = 4242,
		.tid = 4243,
		.cpu = 3,
		.wait_ns = 2900999,
		.culprit = 4411,
	};
	char buf[256];
	int n;

	set_comm(w.comm, "backup-job");
	n = format_slow_wait(buf, sizeof(buf), 1765300021000LL, &w);
	CHECK_STR_EQ(buf,
		     "{\"v\":1,\"timestamp\":1765300021,"
		     "\"ts_ms\":1765300021000,\"event\":\"slow_wait\","
		     "\"pid\":4242,\"tid\":4243,\"cpu\":3,"
		     "\"wait_us\":2900,"
		     "\"culprit\":{\"pid\":4411,\"comm\":\"backup-job\"}}\n");
	CHECK_EQ(n, strlen(buf));
}

static void test_slow_wait_without_culprit(void)
{
	struct slow_wait w = {.pid = 1, .tid = 2, .cpu = 0, .wait_ns = 1500000};
	char buf[256];

	CHECK(format_slow_wait(buf, sizeof(buf), 1000, &w) > 0);
	CHECK(strstr(buf, "\"wait_us\":1500}\n") != NULL);
	CHECK(!strstr(buf, "culprit"));
}

static void test_slow_wait_unterminated_comm_and_small_buffer(void)
{
	struct slow_wait w = {
		.pid = 1, .tid = 1, .wait_ns = 2000000, .culprit = 9};
	char buf[256];

	memset(w.comm, 'z', sizeof(w.comm)); /* no NUL at all */
	CHECK(format_slow_wait(buf, sizeof(buf), 1000, &w) > 0);
	CHECK(strstr(buf, "\"comm\":\"zzzzzzzzzzzzzzz\"}}") != NULL);
	CHECK_EQ(format_slow_wait(buf, 40, 1000, &w), -ENOSPC);
}

int main(void)
{
	RUN(test_copy_comm_unterminated_16_bytes);
	RUN(test_copy_comm_short_is_nul_padded);
	RUN(test_last_task_is_not_blamed_for_the_whole_wait);
	RUN(test_same_process_in_several_slices);
	RUN(test_only_the_overlap_is_charged);
	RUN(test_self_contention_is_charged_to_own_pid);
	RUN(test_wait_on_idle_cpu_has_no_culprit);
	RUN(test_empty_history_charges_nothing);
	RUN(test_history_wraps_and_forgets_old_slices);
	RUN(test_biggest_ties_pick_lower_tgid);
	RUN(test_add_sums_same_pid);
	RUN(test_add_zero_wait_adds_nothing);
	RUN(test_add_full_table_is_enospc);
	RUN(test_add_copies_unterminated_comm_safely);
	RUN(test_add_percpu_merges_cpus);
	RUN(test_add_percpu_all_zero_adds_nothing);
	RUN(test_merge_two_reads_same_pid);
	RUN(test_top_sorts_by_wait_then_pid_and_cuts);
	RUN(test_top_fewer_than_n);
	RUN(test_json_two_entries);
	RUN(test_json_empty_list);
	RUN(test_json_escapes_comm);
	RUN(test_json_too_small_is_enospc);
	RUN(test_sample_line_with_culprits);
	RUN(test_slow_wait_line);
	RUN(test_slow_wait_without_culprit);
	RUN(test_slow_wait_unterminated_comm_and_small_buffer);
	return check_report();
}
