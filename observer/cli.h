/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Command-line argument parser for the observer (contract C5).
 * Pure C with no libbpf dependency so it can be unit-tested without root.
 */
#ifndef OBSERVER_CLI_H
#define OBSERVER_CLI_H

#include <stddef.h>
#include <sys/types.h>

#define OBSERVER_MAX_PIDS 16

enum msg_layout {
	MSG_LAYOUT_NONE = 0,
	MSG_LAYOUT_NET,
	MSG_LAYOUT_UNIX,
};

struct observer_opts {
	unsigned int interval_ms;   /* default 1000, range 10..60000 */
	unsigned int duration_s;    /* 0 = until targets exit */
	const char *out_path;	    /* NULL = stdout */
	int verbosity;		    /* -1 quiet, 0 normal, 1 verbose */
	unsigned int slow_wait_us;  /* default 1000 */
	unsigned int stale_us;	    /* default 1000 */
	enum msg_layout msg_layout; /* default MSG_LAYOUT_NONE */
	pid_t pids[OBSERVER_MAX_PIDS];
	int npids;
	char **cmd_argv; /* points into argv after "--", or NULL */
};

/*
 * Parse argv[1..argc-1] into *o.
 * Returns 0 on success, -1 on error (NUL-terminated message in err if errlen > 0).
 */
int observer_parse_args(int argc, char **argv, struct observer_opts *o,
			char *err, size_t errlen);

#endif /* OBSERVER_CLI_H */
