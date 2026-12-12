// SPDX-License-Identifier: GPL-2.0
/*
 * Shared CLI, file loading, pacing loop and socket I/O for feed producers.
 */
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <limits.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>

#include "common.h"

volatile sig_atomic_t feed_stop;

static void on_signal(int sig)
{
	(void)sig;
	feed_stop = 1;
}

void feed_install_signals(void)
{
	struct sigaction sa;

	memset(&sa, 0, sizeof(sa));
	sa.sa_handler = on_signal;
	sigaction(SIGINT, &sa, NULL);
	sigaction(SIGTERM, &sa, NULL);
	signal(SIGPIPE, SIG_IGN);
}

static int parse_ulong(const char *s, unsigned long minv, unsigned long maxv,
		       unsigned long *out)
{
	char *end;
	unsigned long v;

	if (!s || s[0] < '0' || s[0] > '9')
		return -1;
	errno = 0;
	v = strtoul(s, &end, 10);
	if (errno != 0 || *end != '\0' || v < minv || v > maxv)
		return -1;
	*out = v;
	return 0;
}

static void print_usage(const char *prog)
{
	fprintf(stderr,
		"Usage: %s [--rate N] [--duration S] [--file F] [--loop]\n",
		prog);
}

int feed_parse_args(int argc, char **argv, struct feed_cfg *cfg)
{
	int i;

	memset(cfg, 0, sizeof(*cfg));
	cfg->rate = 1000;
	cfg->duration_s = 30;
	cfg->file_path = getenv("FEED_DATA");

	for (i = 1; i < argc; i++) {
		const char *a = argv[i];

		if (strcmp(a, "--loop") == 0) {
			cfg->loop = 1;
		} else if (strcmp(a, "--rate") == 0) {
			if (i + 1 >= argc || parse_ulong(argv[++i], 1, 10000000,
							 &cfg->rate) < 0) {
				print_usage(argv[0]);
				return -1;
			}
		} else if (strcmp(a, "--duration") == 0) {
			if (i + 1 >= argc ||
			    parse_ulong(argv[++i], 1, 86400, &cfg->duration_s) <
				    0) {
				print_usage(argv[0]);
				return -1;
			}
		} else if (strcmp(a, "--file") == 0) {
			if (i + 1 >= argc) {
				print_usage(argv[0]);
				return -1;
			}
			cfg->file_path = argv[++i];
		} else {
			print_usage(argv[0]);
			return -1;
		}
	}

	if (!cfg->file_path || cfg->file_path[0] == '\0') {
		fprintf(stderr,
			"error: no input file (--file PATH or $FEED_DATA)\n");
		return -1;
	}
	return 0;
}

int feed_load_records(const char *path, struct feed_record **out, size_t *n)
{
	FILE *fp;
	char line[256];
	struct feed_record *recs = NULL;
	size_t cap = 0;
	size_t len = 0;

	fp = fopen(path, "r");
	if (!fp) {
		fprintf(stderr, "error: cannot open '%s': %s\n", path,
			strerror(errno));
		return -1;
	}

	while (fgets(line, sizeof(line), fp)) {
		char sym[64];
		unsigned long price;
		size_t slen;

		if (line[0] == '\n' || line[0] == '\r' || line[0] == '\0')
			continue;
		if (sscanf(line, "%63s %lu", sym, &price) != 2)
			continue;
		if (price > UINT_MAX)
			continue;
		if (len == cap) {
			size_t ncap = cap ? cap * 2 : 1024;
			struct feed_record *tmp =
				realloc(recs, ncap * sizeof(*recs));

			if (!tmp) {
				free(recs);
				fclose(fp);
				return -1;
			}
			recs = tmp;
			cap = ncap;
		}
		memset(&recs[len], 0, sizeof(recs[len]));
		slen = strlen(sym);
		if (slen >= sizeof(recs[len].symbol))
			slen = sizeof(recs[len].symbol) - 1;
		memcpy(recs[len].symbol, sym, slen);
		recs[len].symbol[slen] = '\0';
		recs[len].price = (unsigned int)price;
		len++;
	}
	fclose(fp);

	if (len == 0) {
		fprintf(stderr, "error: no valid updates in '%s'\n", path);
		free(recs);
		return -1;
	}
	*out = recs;
	*n = len;
	return 0;
}

static void timespec_add_ns(struct timespec *ts, long long ns)
{
	ts->tv_nsec += ns % 1000000000LL;
	ts->tv_sec += ns / 1000000000LL;
	if (ts->tv_nsec >= 1000000000LL) {
		ts->tv_nsec -= 1000000000LL;
		ts->tv_sec += 1;
	}
}

static int timespec_ge(const struct timespec *a, const struct timespec *b)
{
	if (a->tv_sec != b->tv_sec)
		return a->tv_sec > b->tv_sec;
	return a->tv_nsec >= b->tv_nsec;
}

int feed_run_loop(const struct feed_cfg *cfg, const struct feed_record *recs,
		  size_t nrecs, feed_send_fn send_fn, void *ctx)
{
	struct timespec start, next, now, end;
	long long period_ns;
	unsigned long long sent = 0;
	double secs;
	double rate;

	clock_gettime(CLOCK_MONOTONIC, &start);
	end = start;
	timespec_add_ns(&end, (long long)cfg->duration_s * 1000000000LL);
	next = start;

	period_ns = 1000000000LL / (long long)cfg->rate;
	if (period_ns < 1)
		period_ns = 1;

	while (!feed_stop) {
		int rc;

		if (!cfg->loop && sent >= nrecs)
			break;
		clock_gettime(CLOCK_MONOTONIC, &now);
		if (timespec_ge(&now, &end))
			break;

		rc = send_fn(ctx, &recs[sent % nrecs]);
		if (rc < 0) {
			if (feed_stop)
				break;
			return -1;
		}
		if (rc > 0)
			break;
		sent++;
		if (feed_stop)
			break;

		timespec_add_ns(&next, period_ns);
		do {
			rc = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME,
					     &next, NULL);
		} while (rc == EINTR && !feed_stop);
		if (feed_stop)
			break;
	}

	clock_gettime(CLOCK_MONOTONIC, &now);
	secs = (double)(now.tv_sec - start.tv_sec) +
	       (double)(now.tv_nsec - start.tv_nsec) / 1e9;
	rate = secs > 0.0 ? (double)sent / secs : 0.0;

	printf("{\"sent\":%llu,\"seconds\":%.3f,\"rate\":%.2f}\n", sent, secs,
	       rate);
	fflush(stdout);
	return 0;
}

int feed_send_all(int fd, const void *buf, size_t len)
{
	const char *p = buf;

	while (len > 0) {
		ssize_t n = send(fd, p, len, 0);

		if (n < 0 && errno == EINTR && !feed_stop)
			continue;
		if (n <= 0)
			return -1;
		p += n;
		len -= (size_t)n;
	}
	return 0;
}
