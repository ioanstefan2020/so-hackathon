// SPDX-License-Identifier: GPL-2.0
/*
 * Command-line argument parser for the observer (contract C5).
 */
#include <errno.h>
#include <limits.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cli.h"

static void set_err(char *err, size_t errlen, const char *fmt, ...)
{
	va_list ap;

	if (!err || errlen == 0)
		return;
	va_start(ap, fmt);
	vsnprintf(err, errlen, fmt, ap);
	va_end(ap);
	err[errlen - 1] = '\0';
}

static int parse_u32(const char *s, unsigned long minv, unsigned long maxv,
		     unsigned int *out)
{
	char *end;
	unsigned long val;

	if (!s || s[0] < '0' || s[0] > '9')
		return -1;
	errno = 0;
	val = strtoul(s, &end, 10);
	if (errno != 0 || *end != '\0' || val < minv || val > maxv)
		return -1;
	*out = (unsigned int)val;
	return 0;
}

static const char *next_val(int argc, char **argv, int *idx, const char *flag,
			    char *err, size_t errlen)
{
	if (*idx + 1 >= argc) {
		set_err(err, errlen, "missing value for %s", flag);
		return NULL;
	}
	(*idx)++;
	return argv[*idx];
}

int observer_parse_args(int argc, char **argv, struct observer_opts *o,
			char *err, size_t errlen)
{
	int i;
	int seen_v = 0;
	int seen_q = 0;

	if (err && errlen > 0)
		err[0] = '\0';
	if (!o || !argv || argc < 1) {
		set_err(err, errlen, "invalid arguments");
		return -1;
	}

	memset(o, 0, sizeof(*o));
	o->interval_ms = 1000;
	o->slow_wait_us = 1000;
	o->stale_us = 1000;
	o->msg_layout = MSG_LAYOUT_NONE;

	for (i = 1; i < argc; i++) {
		const char *arg = argv[i];
		const char *val;

		if (strcmp(arg, "--") == 0) {
			if (o->npids > 0) {
				set_err(err, errlen,
					"cannot specify PIDs and -- CMD");
				return -1;
			}
			if (i + 1 >= argc) {
				set_err(err, errlen,
					"missing command after --");
				return -1;
			}
			o->cmd_argv = &argv[i + 1];
			break;
		}
		if (strcmp(arg, "-i") == 0) {
			val = next_val(argc, argv, &i, arg, err, errlen);
			if (!val)
				return -1;
			if (parse_u32(val, 10, 60000, &o->interval_ms) < 0) {
				set_err(err, errlen,
					"invalid -i '%s' (need 10..60000)",
					val);
				return -1;
			}
		} else if (strcmp(arg, "-d") == 0) {
			val = next_val(argc, argv, &i, arg, err, errlen);
			if (!val)
				return -1;
			if (parse_u32(val, 0, UINT_MAX, &o->duration_s) < 0) {
				set_err(err, errlen, "invalid -d '%s'", val);
				return -1;
			}
		} else if (strcmp(arg, "-o") == 0) {
			val = next_val(argc, argv, &i, arg, err, errlen);
			if (!val)
				return -1;
			o->out_path = val;
		} else if (strcmp(arg, "-v") == 0) {
			seen_v = 1;
			o->verbosity = 1;
		} else if (strcmp(arg, "-q") == 0) {
			seen_q = 1;
			o->verbosity = -1;
		} else if (strcmp(arg, "--slow-wait-us") == 0) {
			val = next_val(argc, argv, &i, arg, err, errlen);
			if (!val)
				return -1;
			if (parse_u32(val, 0, UINT_MAX, &o->slow_wait_us) < 0) {
				set_err(err, errlen,
					"invalid --slow-wait-us '%s'", val);
				return -1;
			}
		} else if (strcmp(arg, "--stale-us") == 0) {
			val = next_val(argc, argv, &i, arg, err, errlen);
			if (!val)
				return -1;
			if (parse_u32(val, 0, UINT_MAX, &o->stale_us) < 0) {
				set_err(err, errlen, "invalid --stale-us '%s'",
					val);
				return -1;
			}
		} else if (strcmp(arg, "--msg-layout") == 0) {
			val = next_val(argc, argv, &i, arg, err, errlen);
			if (!val)
				return -1;
			if (strcmp(val, "net") == 0) {
				o->msg_layout = MSG_LAYOUT_NET;
			} else if (strcmp(val, "unix") == 0) {
				o->msg_layout = MSG_LAYOUT_UNIX;
			} else {
				set_err(err, errlen,
					"invalid --msg-layout '%s'", val);
				return -1;
			}
		} else if (arg[0] == '-') {
			set_err(err, errlen, "unknown option '%s'", arg);
			return -1;
		}

		if (arg[0] != '-') {
			unsigned int pid_val;

			if (parse_u32(arg, 1, (unsigned long)INT_MAX,
				      &pid_val) < 0) {
				set_err(err, errlen, "invalid pid '%s'", arg);
				return -1;
			}
			if (o->npids >= OBSERVER_MAX_PIDS) {
				set_err(err, errlen, "too many PIDs (max %d)",
					OBSERVER_MAX_PIDS);
				return -1;
			}
			o->pids[o->npids++] = (pid_t)pid_val;
		}

		if (seen_v && seen_q) {
			set_err(err, errlen, "cannot use both -v and -q");
			return -1;
		}
	}

	if (o->npids == 0 && o->cmd_argv == NULL) {
		set_err(err, errlen, "missing target PID or -- CMD");
		return -1;
	}
	return 0;
}
