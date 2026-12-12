/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Shared CLI parsing, update-file loader, signal handling and absolute-deadline
 * pacing loop for feed-{net,unix,shm}-producer (task I1.3).
 */
#ifndef FEED_COMMON_H
#define FEED_COMMON_H

#include <signal.h>
#include <stddef.h>

struct feed_cfg {
	unsigned long rate;
	unsigned long duration_s;
	const char *file_path;
	int loop;
};

struct feed_record {
	char symbol[7];
	unsigned int price;
};

typedef int (*feed_send_fn)(void *ctx, const struct feed_record *rec);

extern volatile sig_atomic_t feed_stop;

/* Parse CLI flags (--rate, --duration, --file, --loop). Returns 0 or -1. */
int feed_parse_args(int argc, char **argv, struct feed_cfg *cfg);

/* Install SIGINT/SIGTERM handlers and ignore SIGPIPE. */
void feed_install_signals(void);

/* Load SYMBOL PRICE lines from path. Caller frees *out. Returns 0 or -1. */
int feed_load_records(const char *path, struct feed_record **out, size_t *n);

/* Run paced send loop, calling send_fn for each update, and print JSON summary. */
int feed_run_loop(const struct feed_cfg *cfg, const struct feed_record *recs,
		  size_t nrecs, feed_send_fn send_fn, void *ctx);

/* Reliable send_all helper for stream sockets. Returns 0 on ok, -1 on error. */
int feed_send_all(int fd, const void *buf, size_t len);

#endif /* FEED_COMMON_H */
