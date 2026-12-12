// SPDX-License-Identifier: GPL-2.0
/* Unit tests for the C1 observer_start and target_exit lines (D1.2). */
#include <errno.h>
#include <string.h>
#include <linux/types.h>

#include "check.h"
#include "observer/stats.h"

#define TS 1765300001234LL

static void test_observer_start_exact(void)
{
	const int pids[] = { 4242, 4243 };
	char buf[512];
	int n;

	n = format_observer_start(buf, sizeof(buf), TS, pids, 2, 200,
				  "7.0.0-48-generic");
	CHECK_STR_EQ(buf, "{\"v\":1,\"timestamp\":1765300001,"
			  "\"ts_ms\":1765300001234,"
			  "\"event\":\"observer_start\",\"pid\":4242,"
			  "\"targets\":[4242,4243],\"interval_ms\":200,"
			  "\"kernel\":\"7.0.0-48-generic\"}\n");
	CHECK_EQ(n, strlen(buf));
}

static void test_observer_start_one_target(void)
{
	const int pids[] = { 7 };
	char buf[512];

	CHECK(format_observer_start(buf, sizeof(buf), TS, pids, 1, 1000,
				    "k") > 0);
	CHECK(strstr(buf, "\"pid\":7,\"targets\":[7],") != NULL);
}

static void test_observer_start_escapes_kernel(void)
{
	const int pids[] = { 1 };
	char buf[512];

	CHECK(format_observer_start(buf, sizeof(buf), TS, pids, 1, 1000,
				    "a\"b\\c\nd") > 0);
	CHECK(strstr(buf, "\"kernel\":\"a\\\"b\\\\c\\u000ad\"}\n") != NULL);
}

static void test_observer_start_bad_input(void)
{
	const int pids[] = { 1 };
	char buf[512];

	CHECK_EQ(format_observer_start(buf, sizeof(buf), TS, pids, 0, 1000,
				       "k"),
		 -EINVAL);
	CHECK_EQ(format_observer_start(buf, 20, TS, pids, 1, 1000, "k"),
		 -ENOSPC);
	CHECK_EQ(format_observer_start(NULL, 0, TS, pids, 1, 1000, "k"),
		 -ENOSPC);
}

static void test_target_exit_normal(void)
{
	char buf[256];
	int n;

	n = format_target_exit(buf, sizeof(buf), TS, 4242, 3, 0);
	CHECK_STR_EQ(buf, "{\"v\":1,\"timestamp\":1765300001,"
			  "\"ts_ms\":1765300001234,"
			  "\"event\":\"target_exit\",\"pid\":4242,"
			  "\"exit_code\":3}\n");
	CHECK_EQ(n, strlen(buf));
}

static void test_target_exit_signal(void)
{
	char buf[256];

	/* Killed by SIGKILL: shell-style 128 + signal, and the signal. */
	CHECK(format_target_exit(buf, sizeof(buf), TS, 4242, 137, 9) > 0);
	CHECK(strstr(buf, "\"pid\":4242,\"exit_code\":137,\"signal\":9}\n") !=
	      NULL);
}

static void test_target_exit_unknown_code(void)
{
	char buf[256];

	/* Unknown exit code: the key is absent, never a made-up 0. */
	CHECK(format_target_exit(buf, sizeof(buf), TS, 4242, -1, 0) > 0);
	CHECK(strstr(buf, "\"event\":\"target_exit\",\"pid\":4242}\n") !=
	      NULL);
	CHECK(strstr(buf, "exit_code") == NULL);
}

static void test_target_exit_too_small(void)
{
	char buf[256];
	int need;

	need = format_target_exit(buf, sizeof(buf), TS, 4242, 0, 0) + 1;
	CHECK(need > 1);
	CHECK_EQ(format_target_exit(buf, need, TS, 4242, 0, 0), need - 1);
	CHECK_EQ(format_target_exit(buf, need - 1, TS, 4242, 0, 0), -ENOSPC);
}

int main(void)
{
	RUN(test_observer_start_exact);
	RUN(test_observer_start_one_target);
	RUN(test_observer_start_escapes_kernel);
	RUN(test_observer_start_bad_input);
	RUN(test_target_exit_normal);
	RUN(test_target_exit_signal);
	RUN(test_target_exit_unknown_code);
	RUN(test_target_exit_too_small);
	return check_report();
}
