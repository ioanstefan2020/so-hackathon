// SPDX-License-Identifier: GPL-2.0
/*
 * syscall-gen: produce an exact, known amount of one kind of kernel activity.
 * Used by observer integration tests and scenario noise makers (task I1.1).
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

enum gen_kind {
	KIND_NONE = 0,
	KIND_GETPID,
	KIND_FAIL,
	KIND_SLEEP,
	KIND_SPIN,
	KIND_HOP,
	KIND_TOUCH,
	KIND_WRITE_SMALL,
	KIND_FSYNC,
};

struct gen_cfg {
	enum gen_kind kind;
	const char *kind_str;
	unsigned long rate;
	unsigned long duration_s;
	int pin_cpu;
	const char *comm;
	unsigned long sleep_us;
	int cpu_a;
	int cpu_b;
	int threads;
};

struct worker_arg {
	const struct gen_cfg *cfg;
	unsigned long long ops;
	int err;
};

static volatile sig_atomic_t stop_flag;

static void handle_sig(int sig)
{
	(void)sig;
	stop_flag = 1;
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

static double timespec_diff_s(const struct timespec *start,
			      const struct timespec *end)
{
	return (double)(end->tv_sec - start->tv_sec) +
	       (double)(end->tv_nsec - start->tv_nsec) / 1e9;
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

static int parse_cpus(const char *s, int *a, int *b)
{
	const char *comma;
	char buf[32];
	unsigned long va, vb;
	size_t len;

	if (!s)
		return -1;
	comma = strchr(s, ',');
	if (!comma)
		return -1;
	len = (size_t)(comma - s);
	if (len == 0 || len >= sizeof(buf))
		return -1;
	memcpy(buf, s, len);
	buf[len] = '\0';
	if (parse_ulong(buf, 0, CPU_SETSIZE - 1, &va) < 0)
		return -1;
	if (parse_ulong(comma + 1, 0, CPU_SETSIZE - 1, &vb) < 0)
		return -1;
	*a = (int)va;
	*b = (int)vb;
	return 0;
}

static enum gen_kind parse_kind(const char *s)
{
	if (strcmp(s, "getpid") == 0)
		return KIND_GETPID;
	if (strcmp(s, "fail") == 0)
		return KIND_FAIL;
	if (strcmp(s, "sleep") == 0)
		return KIND_SLEEP;
	if (strcmp(s, "spin") == 0)
		return KIND_SPIN;
	if (strcmp(s, "hop") == 0)
		return KIND_HOP;
	if (strcmp(s, "touch") == 0)
		return KIND_TOUCH;
	if (strcmp(s, "write-small") == 0)
		return KIND_WRITE_SMALL;
	if (strcmp(s, "fsync") == 0)
		return KIND_FSYNC;
	return KIND_NONE;
}

static void print_help(const char *prog)
{
	fprintf(stderr,
		"Arg error in %s: --kind K [--rate N] [--duration SEC]\n",
		prog);
}

static int parse_args(int argc, char **argv, struct gen_cfg *cfg)
{
	int i;
	unsigned long tmp;

	memset(cfg, 0, sizeof(*cfg));
	cfg->rate = 1000;
	cfg->duration_s = 5;
	cfg->pin_cpu = -1;
	cfg->sleep_us = 1000;
	cfg->cpu_a = 0;
	cfg->cpu_b = 1;
	cfg->threads = 1;

	for (i = 1; i < argc; i++) {
		const char *a = argv[i];

		if (i + 1 >= argc) {
			print_help(argv[0]);
			return -1;
		}
		if (strcmp(a, "--kind") == 0) {
			cfg->kind_str = argv[++i];
			cfg->kind = parse_kind(cfg->kind_str);
			if (cfg->kind == KIND_NONE) {
				print_help(argv[0]);
				return -1;
			}
		} else if (strcmp(a, "--rate") == 0) {
			if (parse_ulong(argv[++i], 1, 10000000, &cfg->rate) <
			    0) {
				print_help(argv[0]);
				return -1;
			}
		} else if (strcmp(a, "--duration") == 0) {
			if (parse_ulong(argv[++i], 0, 86400, &cfg->duration_s) <
			    0) {
				print_help(argv[0]);
				return -1;
			}
		} else if (strcmp(a, "--pin") == 0) {
			if (parse_ulong(argv[++i], 0, CPU_SETSIZE - 1, &tmp) <
			    0) {
				print_help(argv[0]);
				return -1;
			}
			cfg->pin_cpu = (int)tmp;
		} else if (strcmp(a, "--comm") == 0) {
			cfg->comm = argv[++i];
		} else if (strcmp(a, "--sleep-us") == 0) {
			if (parse_ulong(argv[++i], 0, 60000000,
					&cfg->sleep_us) < 0) {
				print_help(argv[0]);
				return -1;
			}
		} else if (strcmp(a, "--cpus") == 0) {
			if (parse_cpus(argv[++i], &cfg->cpu_a, &cfg->cpu_b) <
			    0) {
				print_help(argv[0]);
				return -1;
			}
		} else if (strcmp(a, "--threads") == 0) {
			if (parse_ulong(argv[++i], 1, 64, &tmp) < 0) {
				print_help(argv[0]);
				return -1;
			}
			cfg->threads = (int)tmp;
		} else {
			print_help(argv[0]);
			return -1;
		}
	}
	if (cfg->kind == KIND_NONE) {
		print_help(argv[0]);
		return -1;
	}
	return 0;
}

static void run_spin(const struct gen_cfg *cfg, const struct timespec *end,
		     unsigned long long *ops_out)
{
	volatile unsigned long sink = 0;
	unsigned long long ops = 0;
	struct timespec now;

	while (!stop_flag) {
		int j;

		for (j = 0; j < 4096; j++)
			sink++;
		ops++;
		if (cfg->duration_s > 0) {
			clock_gettime(CLOCK_MONOTONIC, &now);
			if (timespec_ge(&now, end))
				break;
		}
	}
	(void)sink;
	*ops_out = ops;
}

struct op_ctx {
	int devnull_fd;
	int fsync_fd;
	char *touch_map;
	size_t touch_bytes;
	size_t touch_off;
	size_t page_sz;
	char buf[64];
};

static int alloc_touch_map(struct op_ctx *ctx)
{
	if (ctx->touch_map)
		munmap(ctx->touch_map, ctx->touch_bytes);
	ctx->touch_map = mmap(NULL, ctx->touch_bytes, PROT_READ | PROT_WRITE,
			      MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	if (ctx->touch_map == MAP_FAILED) {
		ctx->touch_map = NULL;
		return -1;
	}
	/* Disable THP so each 4 KiB page write triggers a minor page fault. */
	madvise(ctx->touch_map, ctx->touch_bytes, MADV_NOHUGEPAGE);
	ctx->touch_off = 0;
	return 0;
}

static int op_ctx_init(struct op_ctx *ctx, enum gen_kind kind)
{
	memset(ctx, 0, sizeof(*ctx));
	ctx->devnull_fd = -1;
	ctx->fsync_fd = -1;
	ctx->page_sz = (size_t)sysconf(_SC_PAGESIZE);
	if (ctx->page_sz == 0)
		ctx->page_sz = 4096;

	if (kind == KIND_WRITE_SMALL) {
		ctx->devnull_fd = open("/dev/null", O_WRONLY);
		if (ctx->devnull_fd < 0)
			return -1;
	} else if (kind == KIND_FSYNC) {
		char tmpl[] = "/tmp/syscall-gen-XXXXXX";

		ctx->fsync_fd = mkstemp(tmpl);
		if (ctx->fsync_fd < 0)
			return -1;
		unlink(tmpl);
	} else if (kind == KIND_TOUCH) {
		ctx->touch_bytes = 256 * ctx->page_sz;
		if (alloc_touch_map(ctx) < 0)
			return -1;
	}
	return 0;
}

static void op_ctx_destroy(struct op_ctx *ctx)
{
	if (ctx->devnull_fd >= 0)
		close(ctx->devnull_fd);
	if (ctx->fsync_fd >= 0)
		close(ctx->fsync_fd);
	if (ctx->touch_map)
		munmap(ctx->touch_map, ctx->touch_bytes);
}

static int do_one_op(const struct gen_cfg *cfg, struct op_ctx *ctx,
		     unsigned long long seq)
{
	if (cfg->kind == KIND_GETPID) {
		syscall(SYS_getpid);
	} else if (cfg->kind == KIND_FAIL) {
		syscall(SYS_close, -1);
	} else if (cfg->kind == KIND_SLEEP) {
		struct timespec req;

		req.tv_sec = (time_t)(cfg->sleep_us / 1000000UL);
		req.tv_nsec = (long)((cfg->sleep_us % 1000000UL) * 1000UL);
		nanosleep(&req, NULL);
	} else if (cfg->kind == KIND_HOP) {
		cpu_set_t set;
		int cpu = (seq & 1ULL) ? cfg->cpu_b : cfg->cpu_a;

		CPU_ZERO(&set);
		CPU_SET(cpu, &set);
		if (sched_setaffinity(0, sizeof(set), &set) < 0)
			return -1;
	} else if (cfg->kind == KIND_TOUCH) {
		volatile char *p;

		if (ctx->touch_off >= ctx->touch_bytes &&
		    alloc_touch_map(ctx) < 0)
			return -1;
		p = (volatile char *)(ctx->touch_map + ctx->touch_off);
		*p = (char)(seq & 0xff);
		ctx->touch_off += ctx->page_sz;
	} else if (cfg->kind == KIND_WRITE_SMALL) {
		if (syscall(SYS_write, ctx->devnull_fd, ctx->buf, 8) < 0)
			return -1;
	} else if (cfg->kind == KIND_FSYNC) {
		if ((seq & 0x3ffULL) == 0 &&
		    lseek(ctx->fsync_fd, 0, SEEK_SET) < 0)
			return -1;
		if (write(ctx->fsync_fd, ctx->buf, sizeof(ctx->buf)) < 0)
			return -1;
		if (fsync(ctx->fsync_fd) < 0)
			return -1;
	}
	return 0;
}

static void *worker_main(void *arg)
{
	struct worker_arg *wa = arg;
	const struct gen_cfg *cfg = wa->cfg;
	struct timespec start, next, now, end;
	long long period_ns;
	struct op_ctx ctx;
	unsigned long long ops = 0;

	if (cfg->comm)
		prctl(PR_SET_NAME, cfg->comm, 0, 0, 0);

	clock_gettime(CLOCK_MONOTONIC, &start);
	end = start;
	timespec_add_ns(&end, (long long)cfg->duration_s * 1000000000LL);

	if (cfg->kind == KIND_SPIN) {
		run_spin(cfg, &end, &wa->ops);
		return NULL;
	}

	if (op_ctx_init(&ctx, cfg->kind) < 0) {
		wa->err = 1;
		return NULL;
	}

	period_ns = 1000000000LL / (long long)cfg->rate;
	if (period_ns < 1)
		period_ns = 1;
	next = start;

	while (!stop_flag) {
		int rc;

		if (cfg->duration_s > 0) {
			clock_gettime(CLOCK_MONOTONIC, &now);
			if (timespec_ge(&now, &end))
				break;
		}
		if (do_one_op(cfg, &ctx, ops) == 0)
			ops++;
		if (stop_flag)
			break;
		timespec_add_ns(&next, period_ns);
		do {
			rc = clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME,
					     &next, NULL);
		} while (rc == EINTR && !stop_flag);
	}

	op_ctx_destroy(&ctx);
	wa->ops = ops;
	return NULL;
}

static int self_pid_no_getpid(void)
{
	char buf[32];
	ssize_t n;
	unsigned long v;

	n = readlink("/proc/self", buf, sizeof(buf) - 1);
	if (n > 0) {
		buf[n] = '\0';
		if (parse_ulong(buf, 1, INT_MAX, &v) == 0)
			return (int)v;
	}
	return (int)getpid();
}

int main(int argc, char **argv)
{
	struct gen_cfg cfg;
	struct sigaction sa;
	struct timespec t0, t1;
	struct worker_arg args[64];
	pthread_t tids[64];
	unsigned long long total_ops = 0;
	int i;

	if (parse_args(argc, argv, &cfg) < 0)
		return 1;

	if (cfg.pin_cpu >= 0) {
		cpu_set_t set;

		CPU_ZERO(&set);
		CPU_SET(cfg.pin_cpu, &set);
		if (sched_setaffinity(0, sizeof(set), &set) < 0) {
			perror("sched_setaffinity");
			return 1;
		}
	}
	if (cfg.comm)
		prctl(PR_SET_NAME, cfg.comm, 0, 0, 0);

	memset(&sa, 0, sizeof(sa));
	sa.sa_handler = handle_sig;
	sigaction(SIGINT, &sa, NULL);
	sigaction(SIGTERM, &sa, NULL);

	clock_gettime(CLOCK_MONOTONIC, &t0);

	for (i = 0; i < cfg.threads; i++) {
		args[i].cfg = &cfg;
		args[i].ops = 0;
		args[i].err = 0;
		if (i == 0 && cfg.threads == 1) {
			worker_main(&args[0]);
		} else {
			if (pthread_create(&tids[i], NULL, worker_main,
					   &args[i]) != 0) {
				perror("pthread_create");
				stop_flag = 1;
				while (--i >= 0)
					pthread_join(tids[i], NULL);
				return 1;
			}
		}
	}
	if (cfg.threads > 1) {
		for (i = 0; i < cfg.threads; i++)
			pthread_join(tids[i], NULL);
	}

	clock_gettime(CLOCK_MONOTONIC, &t1);
	for (i = 0; i < cfg.threads; i++) {
		if (args[i].err)
			return 1;
		total_ops += args[i].ops;
	}

	printf("{\"kind\":\"%s\",\"ops\":%llu,\"seconds\":%.3f,\"pid\":%d}\n",
	       cfg.kind_str, total_ops, timespec_diff_s(&t0, &t1),
	       self_pid_no_getpid());
	fflush(stdout);
	return 0;
}
