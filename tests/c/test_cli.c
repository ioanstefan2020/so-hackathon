// SPDX-License-Identifier: GPL-2.0
/*
 * Unit tests for the observer CLI parser (observer/cli.c, contract C5).
 */
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include <sys/types.h>

#include "check.h"
#include "observer/cli.h"

static int parse_v(struct observer_opts *o, char *err, size_t errlen, ...)
{
	char *argv[32];
	int argc = 0;
	va_list ap;
	char *arg;

	va_start(ap, errlen);
	while (argc < 31 && (arg = va_arg(ap, char *)) != NULL)
		argv[argc++] = arg;
	va_end(ap);
	argv[argc] = NULL;
	return observer_parse_args(argc, argv, o, err, errlen);
}

static void expect_err_v(const char *first, ...)
{
	char *argv[32];
	int argc = 0;
	va_list ap;
	char *arg;
	struct observer_opts o;
	char err[128];

	argv[argc++] = (char *)first;
	va_start(ap, first);
	while (argc < 31 && (arg = va_arg(ap, char *)) != NULL)
		argv[argc++] = arg;
	va_end(ap);
	argv[argc] = NULL;

	memset(err, 0, sizeof(err));
	CHECK_EQ(observer_parse_args(argc, argv, &o, err, sizeof(err)), -1);
	CHECK(err[0] != '\0');
}

static void test_defaults_single_pid(void)
{
	struct observer_opts o;
	char err[128] = "dirty";
	int rc;

	memset(&o, 0x5a, sizeof(o));
	rc = parse_v(&o, err, sizeof(err), "observer", "4242", NULL);
	CHECK_EQ(rc, 0);
	CHECK_EQ(o.interval_ms, 1000);
	CHECK_EQ(o.duration_s, 0);
	CHECK(o.out_path == NULL);
	CHECK_EQ(o.verbosity, 0);
	CHECK_EQ(o.slow_wait_us, 1000);
	CHECK_EQ(o.msg_layout, MSG_LAYOUT_NONE);
	CHECK_EQ(o.npids, 1);
	CHECK_EQ(o.pids[0], 4242);
	CHECK(o.cmd_argv == NULL);
}

static void test_each_flag_alone(void)
{
	struct observer_opts o;
	char err[128];

	CHECK_EQ(parse_v(&o, err, sizeof(err), "observer", "-i", "250", "4242",
			 NULL),
		 0);
	CHECK_EQ(o.interval_ms, 250);

	CHECK_EQ(parse_v(&o, err, sizeof(err), "observer", "-i", "10", "4242",
			 NULL),
		 0);
	CHECK_EQ(o.interval_ms, 10);

	CHECK_EQ(parse_v(&o, err, sizeof(err), "observer", "-i", "60000",
			 "4242", NULL),
		 0);
	CHECK_EQ(o.interval_ms, 60000);

	CHECK_EQ(parse_v(&o, err, sizeof(err), "observer", "-d", "5", "4242",
			 NULL),
		 0);
	CHECK_EQ(o.duration_s, 5);

	CHECK_EQ(parse_v(&o, err, sizeof(err), "observer", "-o", "f.jsonl",
			 "4242", NULL),
		 0);
	CHECK_STR_EQ(o.out_path, "f.jsonl");

	CHECK_EQ(parse_v(&o, err, sizeof(err), "observer", "-v", "4242", NULL),
		 0);
	CHECK_EQ(o.verbosity, 1);

	CHECK_EQ(parse_v(&o, err, sizeof(err), "observer", "-q", "4242", NULL),
		 0);
	CHECK_EQ(o.verbosity, -1);

	CHECK_EQ(parse_v(&o, err, sizeof(err), "observer", "--slow-wait-us",
			 "500", "4242", NULL),
		 0);
	CHECK_EQ(o.slow_wait_us, 500);

	CHECK_EQ(parse_v(&o, err, sizeof(err), "observer", "--msg-layout",
			 "net", "4242", NULL),
		 0);
	CHECK_EQ(o.msg_layout, MSG_LAYOUT_NET);

	CHECK_EQ(parse_v(&o, err, sizeof(err), "observer", "--msg-layout",
			 "unix", "4242", NULL),
		 0);
	CHECK_EQ(o.msg_layout, MSG_LAYOUT_UNIX);
}

static void test_multiple_pids_and_limit(void)
{
	struct observer_opts o;
	char err[128];
	char buf[16][16];
	char *argv16[18];
	char *argv17[19];
	int i;

	CHECK_EQ(parse_v(&o, err, sizeof(err), "observer", "100", "200", "300",
			 NULL),
		 0);
	CHECK_EQ(o.npids, 3);
	CHECK_EQ(o.pids[0], 100);
	CHECK_EQ(o.pids[1], 200);
	CHECK_EQ(o.pids[2], 300);

	argv16[0] = "observer";
	argv17[0] = "observer";
	for (i = 0; i < 16; i++) {
		snprintf(buf[i], sizeof(buf[i]), "%d", 1001 + i);
		argv16[i + 1] = buf[i];
		argv17[i + 1] = buf[i];
	}
	argv16[17] = NULL;
	argv17[17] = "1017";
	argv17[18] = NULL;

	CHECK_EQ(observer_parse_args(17, argv16, &o, err, sizeof(err)), 0);
	CHECK_EQ(o.npids, 16);
	CHECK_EQ(o.pids[0], 1001);
	CHECK_EQ(o.pids[15], 1016);

	memset(err, 0, sizeof(err));
	CHECK_EQ(observer_parse_args(18, argv17, &o, err, sizeof(err)), -1);
	CHECK(err[0] != '\0');
}

static void test_launch_cmd_passthrough(void)
{
	char *argv[10];
	struct observer_opts o;
	char err[128];

	argv[0] = "observer";
	argv[1] = "-i";
	argv[2] = "500";
	argv[3] = "--";
	argv[4] = "cmd";
	argv[5] = "-x";
	argv[6] = "--y";
	argv[7] = "-v";
	argv[8] = "-q";
	argv[9] = NULL;

	CHECK_EQ(observer_parse_args(9, argv, &o, err, sizeof(err)), 0);
	CHECK_EQ(o.interval_ms, 500);
	CHECK_EQ(o.verbosity, 0);
	CHECK_EQ(o.npids, 0);
	CHECK(o.cmd_argv == &argv[4]);
	CHECK_STR_EQ(o.cmd_argv[0], "cmd");
	CHECK_STR_EQ(o.cmd_argv[1], "-x");
	CHECK_STR_EQ(o.cmd_argv[2], "--y");
	CHECK_STR_EQ(o.cmd_argv[3], "-v");
	CHECK_STR_EQ(o.cmd_argv[4], "-q");
	CHECK(o.cmd_argv[5] == NULL);
}

static void test_errors_missing_and_conflict_targets(void)
{
	expect_err_v("observer", NULL);
	expect_err_v("observer", "-i", "500", NULL);
	expect_err_v("observer", "--", NULL);
	expect_err_v("observer", "4242", "--", "cmd", NULL);
	expect_err_v("observer", "-v", "4242", "--", "cmd", NULL);
}

static void test_errors_invalid_values(void)
{
	expect_err_v("observer", "-i", "0", "4242", NULL);
	expect_err_v("observer", "-i", "9", "4242", NULL);
	expect_err_v("observer", "-i", "-5", "4242", NULL);
	expect_err_v("observer", "-i", "abc", "4242", NULL);
	expect_err_v("observer", "-i", "60001", "4242", NULL);
	expect_err_v("observer", "-i", NULL);

	expect_err_v("observer", "0", NULL);
	expect_err_v("observer", "-3", NULL);
	expect_err_v("observer", "12x", NULL);
	expect_err_v("observer", "999999999999999999999", NULL);

	expect_err_v("observer", "--unknown", "4242", NULL);
	expect_err_v("observer", "-z", "4242", NULL);

	expect_err_v("observer", "-v", "-q", "4242", NULL);
	expect_err_v("observer", "-q", "-v", "4242", NULL);

	expect_err_v("observer", "4242", "-o", NULL);
	expect_err_v("observer", "-d", "-1", "4242", NULL);
	expect_err_v("observer", "-d", "abc", "4242", NULL);
	expect_err_v("observer", "-d", NULL);

	expect_err_v("observer", "--slow-wait-us", "-1", "4242", NULL);
	expect_err_v("observer", "--slow-wait-us", "abc", "4242", NULL);
	expect_err_v("observer", "--slow-wait-us", NULL);

	expect_err_v("observer", "--msg-layout", "tcp", "4242", NULL);
	expect_err_v("observer", "--msg-layout", NULL);
}

static void test_err_buffer_nul_terminated(void)
{
	struct observer_opts o;
	char err8[8];
	char err1[1];

	memset(err8, 'X', sizeof(err8));
	CHECK_EQ(parse_v(&o, err8, sizeof(err8), "observer", NULL), -1);
	CHECK(memchr(err8, '\0', sizeof(err8)) != NULL);
	CHECK(err8[0] != '\0');

	err1[0] = 'X';
	CHECK_EQ(parse_v(&o, err1, sizeof(err1), "observer", NULL), -1);
	CHECK_EQ(err1[0], '\0');

	CHECK_EQ(parse_v(&o, NULL, 0, "observer", NULL), -1);
}

int main(void)
{
	RUN(test_defaults_single_pid);
	RUN(test_each_flag_alone);
	RUN(test_multiple_pids_and_limit);
	RUN(test_launch_cmd_passthrough);
	RUN(test_errors_missing_and_conflict_targets);
	RUN(test_errors_invalid_values);
	RUN(test_err_buffer_nul_terminated);
	return check_report();
}
