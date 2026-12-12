// SPDX-License-Identifier: GPL-2.0
#include <errno.h>
#include <limits.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <linux/types.h>
#include <bpf/libbpf.h>

#include "observer.h"
#include "observer.skel.h"
#include "stats.h"

#define SAMPLE_INTERVAL_SEC 1

static volatile sig_atomic_t stopping;

static void on_signal(int sign)
{
	(void)sign;
	stopping = 1;
}

static int parse_pid(const char *str, pid_t *pid)
{
	char *end;
	long val;

	errno = 0;
	val = strtol(str, &end, 10);
	if (errno || end == str || *end || val <= 0 || val > INT_MAX)
		return -1;

	*pid = (pid_t)val;
	return 0;
}

static int read_totals(const struct bpf_map *map, struct syscall_stats *percpu,
		       int ncpus, struct syscall_stats *total)
{
	__u32 zero = 0;
	int err;

	/* PERCPU_ARRAY: one value per possible CPU, summed here. */
	err = bpf_map__lookup_elem(map, &zero, sizeof(zero), percpu,
				   sizeof(*percpu) * ncpus, 0);
	if (err)
		return err;
	stats_sum_percpu(percpu, ncpus, total);
	return 0;
}

static long long clock_ms(clockid_t clk)
{
	struct timespec ts;

	if (clock_gettime(clk, &ts))
		return 0;
	return (long long)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int print_sample(pid_t pid, long long interval_ms,
			const struct syscall_stats *s)
{
	struct sample_meta m = {
		.ts_ms = clock_ms(CLOCK_REALTIME),
		.pid = pid,
		.interval_ms = interval_ms,
	};
	char line[512];
	int n;

	n = format_sample(line, sizeof(line), &m, s);
	if (n < 0)
		return n;
	if (fwrite(line, 1, n, stdout) != (size_t)n || fflush(stdout))
		return -EIO;
	return 0;
}

int main(int argc, char **argv)
{
	struct syscall_stats prev = {0}, cur, delta;
	struct syscall_stats *percpu = NULL;
	long long last_ms, now_ms;
	struct observer_bpf *skel = NULL;
	int ret = 1;
	int ncpus;
	pid_t pid;
	int err;

	if (argc != 2 || parse_pid(argv[1], &pid)) {
		fprintf(stderr, "Usage: %s PID\n", argv[0]);
		return 1;
	}

	ncpus = libbpf_num_possible_cpus();
	if (ncpus <= 0) {
		fprintf(stderr, "Cannot determine CPU count: %s\n",
			strerror(-ncpus));
		return 1;
	}

	percpu = calloc(ncpus, sizeof(*percpu));
	if (!percpu) {
		perror("calloc");
		goto out;
	}

	skel = observer_bpf__open();
	if (!skel) {
		fprintf(stderr, "Failed to open BPF object\n");
		goto out;
	}
	skel->rodata->target_tgid = pid;

	err = observer_bpf__load(skel);
	if (!err)
		err = observer_bpf__attach(skel);
	if (err) {
		fprintf(stderr, "Failed to load/attach BPF programs: %s\n",
			strerror(-err));
		goto out;
	}

	signal(SIGINT, on_signal);
	signal(SIGTERM, on_signal);
	fprintf(stderr, "Watching PID %d; Ctrl-C to stop.\n", pid);
	last_ms = clock_ms(CLOCK_MONOTONIC);

	while (!stopping) {
		sleep(SAMPLE_INTERVAL_SEC);
		if (stopping)
			break; /* don't emit a partial interval */

		err = read_totals(skel->maps.stats, percpu, ncpus, &cur);
		if (err) {
			fprintf(stderr, "Failed to read stats: %s\n",
				strerror(-err));
			goto out;
		}
		now_ms = clock_ms(CLOCK_MONOTONIC);
		delta = cur;
		stats_sub(&delta, &prev);
		prev = cur;
		err = print_sample(pid, now_ms - last_ms, &delta);
		last_ms = now_ms;
		if (err) {
			fprintf(stderr, "Failed to write sample: %s\n",
				strerror(-err));
			goto out;
		}
	}
	ret = 0;

out:
	observer_bpf__destroy(skel);
	free(percpu);
	return ret;
}
