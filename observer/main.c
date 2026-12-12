// SPDX-License-Identifier: GPL-2.0
/*
 * observer: per-process kernel cost, one JSON line per interval (contract C1).
 * Command line: contract C5 (parser in cli.c).
 */
#define _GNU_SOURCE /* pipe2 */
#include <errno.h>
#include <fcntl.h>
#include <grp.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/types.h>
#include <sys/utsname.h>
#include <sys/wait.h>
#include <linux/types.h>
#include <bpf/bpf.h>
#include <bpf/libbpf.h>

#include "cli.h"
#include "mem.h"
#include "msg_account.h"
#include "msg_latency.h"
#include "observer.h"
#include "observer.skel.h"
#include "sched_account.h"
#include "stats.h"

/* Exit codes, contract C5. */
#define EXIT_OK 0
#define EXIT_USAGE 1
#define EXIT_BPF 2
#define EXIT_NO_TARGET 3

#define NSEC_PER_MSEC 1000000LL
#define LINE_MAX_LEN 4096
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))

static const char *const USAGE[] = {
	"Usage: observer [-i MS] [-d SEC] [-o FILE] [-v|-q] [--slow-wait-us N]",
	"                [--msg-layout net|unix] [--stale-us N]",
	"                (PID [PID...] | -- CMD [ARGS...])",
	"exit codes: 0 ok, 1 usage, 2 BPF load/attach, 3 target not found",
};

static volatile sig_atomic_t stopping;
static int verbosity;

struct target {
	pid_t pid;
	struct syscall_stats prev; /* totals at the last sample */
	bool exited;
	int exit_code;		       /* -1 = unknown */
	int signal;		       /* > 0 if killed by a signal */
	struct sc_counts *sc_cur;      /* [SC_MAX_NR] per-syscall totals, now */
	struct sc_counts *sc_prev;     /* [SC_MAX_NR] at the last sample */
	struct sched_stats sched_cur;  /* scheduler counters, now */
	struct sched_stats sched_prev; /* at the last sample */
	__u64 inflight_ns;	   /* CPU time of slices running right now */
	__u64 cpu_prev_ns;	   /* total CPU time at the last sample */
	struct culprit_entry *cul; /* wait culprits, this interval */
	int ncul, culcap;
	struct msg_stats msg_cur;  /* per-message latency, now */
	struct msg_stats msg_prev; /* at the last sample */
	struct mem_stats mem_cur;  /* page faults, now */
	struct mem_stats mem_prev; /* at the last sample */
	struct rss_stats rss_cur;  /* latest RSS snapshot */
};

struct observer {
	struct observer_bpf *skel;
	struct ring_buffer *rb;
	struct target *t;
	int nt, cap;
	struct syscall_stats *percpu;
	struct syscall_nr_stats *nr_percpu;
	struct sched_stats *sched_percpu;
	struct culprit_stats *cul_percpu;
	struct msg_stats *msg_percpu;
	struct mem_stats *mem_percpu;
	bool msg_enabled;
	int ncpus;
	FILE *out;
	pid_t child;	    /* launch mode: the command we started, else 0 */
	long long start_ns; /* CLOCK_MONOTONIC when counting began */
	int err;	    /* first fatal error from a callback */
};

static void on_signal(int sig)
{
	(void)sig;
	stopping = 1;
}

static void info(const char *fmt, ...)
{
	va_list ap;

	if (verbosity < 0)
		return;
	va_start(ap, fmt);
	vfprintf(stderr, fmt, ap);
	va_end(ap);
}

static int libbpf_print(enum libbpf_print_level level, const char *fmt,
			va_list ap)
{
	if (verbosity < 0 || (level == LIBBPF_DEBUG && verbosity < 1))
		return 0;
	return vfprintf(stderr, fmt, ap);
}

static long long now_ns(clockid_t clk)
{
	struct timespec ts;

	if (clock_gettime(clk, &ts))
		return 0;
	return (long long)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

/* --- targets ------------------------------------------------------------ */

static struct target *find_target(struct observer *obs, pid_t pid)
{
	int i;

	for (i = 0; i < obs->nt; i++)
		if (obs->t[i].pid == pid)
			return &obs->t[i];
	return NULL;
}

static int add_target(struct observer *obs, pid_t pid)
{
	struct target *t;

	if (find_target(obs, pid))
		return 0;
	if (obs->nt == obs->cap) {
		int cap = obs->cap ? obs->cap * 2 : 16;

		t = realloc(obs->t, cap * sizeof(*t));
		if (!t)
			return -ENOMEM;
		obs->t = t;
		obs->cap = cap;
	}
	t = &obs->t[obs->nt];
	memset(t, 0, sizeof(*t));
	t->sc_cur = calloc(SC_MAX_NR, sizeof(*t->sc_cur));
	t->sc_prev = calloc(SC_MAX_NR, sizeof(*t->sc_prev));
	if (!t->sc_cur || !t->sc_prev) {
		free(t->sc_cur);
		free(t->sc_prev);
		return -ENOMEM;
	}
	t->pid = pid;
	t->exit_code = -1;
	obs->nt++;
	return 0;
}

static void free_target(struct target *t)
{
	free(t->sc_cur);
	free(t->sc_prev);
	free(t->cul);
	t->sc_cur = t->sc_prev = NULL;
	t->cul = NULL;
	t->ncul = t->culcap = 0;
}

/* Decode a wait status (also the format of task->exit_code). */
static void set_exited(struct target *t, int status, bool known)
{
	t->exited = true;
	if (!known)
		return;
	if (WIFSIGNALED(status)) {
		t->signal = WTERMSIG(status);
		t->exit_code = 128 + t->signal;
	} else {
		t->signal = 0;
		t->exit_code = WEXITSTATUS(status);
	}
}

static bool all_exited(const struct observer *obs)
{
	int i;

	for (i = 0; i < obs->nt; i++)
		if (!obs->t[i].exited)
			return false;
	return true;
}

static int write_line(struct observer *obs, const char *line, int n);
static void seed_rss(struct observer *obs);

static int on_event(void *ctx, void *data, size_t size)
{
	const struct observer_event *e = data;
	struct observer *obs = ctx;
	struct target *t;
	int status;

	if (size < sizeof(*e))
		return 0;

	switch (e->type) {
	case EV_TARGET_NEW:
		obs->err = add_target(obs, e->pid);
		if (!obs->err)
			seed_rss(obs);
		if (verbosity > 0)
			fprintf(stderr, "following child %u (%.16s) of %u\n",
				e->pid, e->comm, e->ppid);
		return obs->err;
	case EV_SLOW_WAIT: {
		struct slow_wait w = {
			.pid = e->pid,
			.tid = e->tid,
			.cpu = e->cpu,
			.wait_ns = e->wait_ns,
			.culprit = e->culprit,
		};
		char line[LINE_MAX_LEN];

		memcpy(w.comm, e->comm, sizeof(w.comm));
		obs->err = write_line(
			obs, line,
			format_slow_wait(line, sizeof(line),
					 now_ns(CLOCK_REALTIME) / NSEC_PER_MSEC,
					 &w));
		return obs->err;
	}
	case EV_TARGET_EXIT:
		t = find_target(obs, e->pid);
		if (!t || t->exited)
			return 0;
		/* Our own child: waitpid gives the exact status and reaps it. */
		if (obs->child == (pid_t)e->pid &&
		    waitpid(obs->child, &status, 0) == obs->child) {
			obs->child = 0;
			set_exited(t, status, true);
		} else {
			set_exited(t, e->exit_status, true);
		}
		return 0;
	}
	return 0;
}

/* Fallback for exits the ring buffer can't report (gone before attach). */
static void check_gone(struct observer *obs)
{
	int i;

	for (i = 0; i < obs->nt; i++) {
		struct target *t = &obs->t[i];

		if (t->exited)
			continue;
		if (t->pid == obs->child) {
			int status;

			/* kill() succeeds on our zombie child: ask waitpid. */
			if (waitpid(t->pid, &status, WNOHANG) == t->pid) {
				obs->child = 0;
				set_exited(t, status, true);
			}
			continue;
		}
		if (kill(t->pid, 0) && errno == ESRCH)
			set_exited(t, 0, false);
	}
}

/* --- output ------------------------------------------------------------- */

static int write_line(struct observer *obs, const char *line, int n)
{
	if (n < 0)
		return n;
	if (fwrite(line, 1, n, obs->out) != (size_t)n || fflush(obs->out))
		return -EIO;
	return 0;
}

static int read_totals(struct observer *obs, pid_t pid,
		       struct syscall_stats *total)
{
	__u32 key = pid;
	int err;

	err = bpf_map__lookup_elem(obs->skel->maps.stats, &key, sizeof(key),
				   obs->percpu,
				   sizeof(*obs->percpu) * obs->ncpus, 0);
	if (err == -ENOENT) { /* no syscall yet */
		memset(total, 0, sizeof(*total));
		return 0;
	}
	if (err)
		return err;
	stats_sum_percpu(obs->percpu, obs->ncpus, total);
	return 0;
}

/* Each target's scheduler counters into sched_cur (zero if none yet). */
static int read_sched(struct observer *obs)
{
	int i, err;

	for (i = 0; i < obs->nt; i++) {
		struct target *t = &obs->t[i];
		__u32 key = t->pid;

		err = bpf_map__lookup_elem(
			obs->skel->maps.sched, &key, sizeof(key),
			obs->sched_percpu,
			sizeof(*obs->sched_percpu) * obs->ncpus, 0);
		if (err == -ENOENT) {
			memset(&t->sched_cur, 0, sizeof(t->sched_cur));
			continue;
		}
		if (err)
			return err;
		sched_sum_percpu(obs->sched_percpu, obs->ncpus, &t->sched_cur);
	}
	return 0;
}

/*
 * CPU time of the slices running right now, per target. A thread that
 * never leaves its CPU has no completed slice to count, so without this a
 * busy spinner would show 0%. Read after read_sched(): a slice that ends in
 * between is missed this round and counted whole the next.
 */
static void read_inflight(struct observer *obs)
{
	const struct bpf_map *map = obs->skel->maps.sched_threads;
	__u64 now = now_ns(CLOCK_MONOTONIC); /* = bpf_ktime_get_ns() */
	struct sched_thread v;
	__u32 key, next;
	bool first = true;
	int i;

	for (i = 0; i < obs->nt; i++)
		obs->t[i].inflight_ns = 0;
	while (!bpf_map__get_next_key(map, first ? NULL : &key, &next,
				      sizeof(next))) {
		struct target *t;

		first = false;
		key = next;
		if (bpf_map__lookup_elem(map, &key, sizeof(key), &v, sizeof(v),
					 0))
			continue; /* deleted meanwhile */
		t = find_target(obs, v.tgid);
		if (t)
			t->inflight_ns += sched_inflight_ns(&v, now);
	}
}

/*
 * Move the culprits map into each target's culprit table: every key is read
 * and deleted, so the map holds only the interval being measured. Keys of
 * processes we no longer watch are just deleted. A charge the kernel adds
 * between the read and the delete of its key is lost (rare, tiny).
 */
static int read_culprits(struct observer *obs)
{
	const struct bpf_map *map = obs->skel->maps.culprits;
	size_t vsize = sizeof(*obs->cul_percpu) * obs->ncpus;
	struct culprit_key key, next, *keys = NULL;
	int nkeys = 0, cap = 0, i, err;
	bool first = true;

	while (!(err = bpf_map__get_next_key(map, first ? NULL : &key, &next,
					     sizeof(next)))) {
		first = false;
		key = next;
		if (nkeys == cap) {
			struct culprit_key *k;

			cap = cap ? cap * 2 : 64;
			k = realloc(keys, cap * sizeof(*k));
			if (!k) {
				free(keys);
				return -ENOMEM;
			}
			keys = k;
		}
		keys[nkeys++] = key;
	}
	if (err != -ENOENT) {
		free(keys);
		return err;
	}
	for (i = 0, err = 0; i < nkeys && !err; i++) {
		struct target *t = find_target(obs, keys[i].tgid);
		int n;

		if (bpf_map__lookup_and_delete_elem(map, &keys[i],
						    sizeof(keys[i]),
						    obs->cul_percpu, vsize, 0))
			continue; /* gone meanwhile */
		if (!t)
			continue;
		if (t->ncul + obs->ncpus > t->culcap) {
			int cap2 = t->culcap * 2 + obs->ncpus + 16;
			struct culprit_entry *c;

			c = realloc(t->cul, cap2 * sizeof(*c));
			if (!c) {
				err = -ENOMEM;
				break;
			}
			t->cul = c;
			t->culcap = cap2;
		}
		n = culprit_add_percpu(t->cul, t->ncul, t->culcap,
				       keys[i].culprit, obs->cul_percpu,
				       obs->ncpus);
		if (n >= 0)
			t->ncul = n;
	}
	free(keys);
	return err;
}

static int read_msg_stats(struct observer *obs, __u64 epoch)
{
	int i, err;

	for (i = 0; i < obs->nt; i++) {
		struct target *t = &obs->t[i];
		__u32 key = t->pid;

		err = bpf_map__lookup_elem(
			obs->skel->maps.msg_stats_map, &key, sizeof(key),
			obs->msg_percpu, sizeof(*obs->msg_percpu) * obs->ncpus,
			0);
		if (err == -ENOENT) {
			memset(&t->msg_cur, 0, sizeof(t->msg_cur));
			continue;
		}
		if (err)
			return err;
		msg_sum_percpu(obs->msg_percpu, obs->ncpus, epoch, &t->msg_cur);
	}
	return 0;
}

static void seed_rss(struct observer *obs)
{
	struct bpf_link *link;
	char buf[64];
	int fd;

	link = bpf_program__attach_iter(obs->skel->progs.seed_rss, NULL);
	if (!link)
		return;
	fd = bpf_iter_create(bpf_link__fd(link));
	if (fd >= 0) {
		while (read(fd, buf, sizeof(buf)) > 0)
			;
		close(fd);
	}
	bpf_link__destroy(link);
}

static int read_mem(struct observer *obs)
{
	int i, err;

	for (i = 0; i < obs->nt; i++) {
		struct target *t = &obs->t[i];
		__u32 key = t->pid;

		err = bpf_map__lookup_elem(
			obs->skel->maps.mem_faults, &key, sizeof(key),
			obs->mem_percpu, sizeof(*obs->mem_percpu) * obs->ncpus,
			0);
		if (err == -ENOENT) {
			memset(&t->mem_cur, 0, sizeof(t->mem_cur));
		} else {
			if (err)
				return err;
			mem_sum_percpu(obs->mem_percpu, obs->ncpus,
				       &t->mem_cur);
		}

		err = bpf_map__lookup_elem(obs->skel->maps.rss_map, &key,
					   sizeof(key), &t->rss_cur,
					   sizeof(t->rss_cur), 0);
		if (err == -ENOENT)
			memset(&t->rss_cur, 0, sizeof(t->rss_cur));
		else if (err)
			return err;
	}
	return 0;
}

/*
 * Read the whole syscall_nrs map into each target's sc_cur. Keys of
 * processes we no longer watch are deleted. epoch is the interval that just
 * ended.
 */
static int read_syscall_nrs(struct observer *obs, __u64 epoch)
{
	const struct bpf_map *map = obs->skel->maps.syscall_nrs;
	struct syscall_nr_key key, next, *stale = NULL;
	size_t vsize = sizeof(*obs->nr_percpu) * obs->ncpus;
	int nstale = 0, cap = 0;
	bool first = true;
	int i, err;

	for (i = 0; i < obs->nt; i++)
		memset(obs->t[i].sc_cur, 0,
		       SC_MAX_NR * sizeof(*obs->t[i].sc_cur));

	while (!(err = bpf_map__get_next_key(map, first ? NULL : &key, &next,
					     sizeof(next)))) {
		struct target *t = find_target(obs, next.tgid);

		first = false;
		key = next;
		if (!t) {
			if (nstale == cap) {
				struct syscall_nr_key *s;

				cap = cap ? cap * 2 : 64;
				s = realloc(stale, cap * sizeof(*s));
				if (!s) {
					free(stale);
					return -ENOMEM;
				}
				stale = s;
			}
			stale[nstale++] = key;
			continue;
		}
		if (key.nr >= SC_MAX_NR)
			continue;
		if (bpf_map__lookup_elem(map, &key, sizeof(key), obs->nr_percpu,
					 vsize, 0))
			continue; /* deleted meanwhile */
		sc_sum_percpu(obs->nr_percpu, obs->ncpus, epoch,
			      &t->sc_cur[key.nr]);
	}
	for (i = 0; i < nstale; i++)
		bpf_map__delete_elem(map, &stale[i], sizeof(stale[i]), 0);
	free(stale);
	return err == -ENOENT ? 0 : err;
}

/*
 * One sample per target, then target_exit for the ones that ended (their
 * last, possibly short, interval is still reported first).
 */
static int emit_round(struct observer *obs, long long interval_ms)
{
	struct sample_meta m = {
		.ts_ms = now_ns(CLOCK_REALTIME) / NSEC_PER_MSEC,
		.interval_ms = interval_ms,
	};
	struct sc_top_entry top[SC_MAX_NR];
	char line[LINE_MAX_LEN];
	__u64 epoch;
	int i, j, err, ntop;

	/* New interval starts now; read the max_ns of the one that ended. */
	epoch = obs->skel->bss->epoch;
	obs->skel->bss->epoch = epoch + 1;
	err = read_syscall_nrs(obs, epoch);
	if (err)
		return err;
	/* Read culprits before sched: kernel writes sched before culprits, so
	 * reading in reverse order prevents culprit totals exceeding delay_ns.
	 */
	err = read_culprits(obs);
	if (err)
		return err;
	err = read_sched(obs);
	if (err)
		return err;
	read_inflight(obs);
	if (obs->msg_enabled) {
		err = read_msg_stats(obs, epoch);
		if (err)
			return err;
	}
	err = read_mem(obs);
	if (err)
		return err;

	for (i = 0; i < obs->nt; i++) {
		struct target *t = &obs->t[i];
		struct syscall_stats cur, delta;
		struct sc_counts *swap;
		struct sched_report sr;
		struct msg_report mr;
		struct mem_report memr;
		__u64 cpu_now;
		int ncul;

		err = read_totals(obs, t->pid, &cur);
		if (err)
			return err;
		delta = cur;
		stats_sub(&delta, &t->prev);
		t->prev = cur;
		m.pid = t->pid;

		ntop = sc_interval(t->sc_cur, t->sc_prev, top, SC_MAX_NR);
		ntop = sc_top(top, ntop, SC_TOP_N);
		swap = t->sc_prev;
		t->sc_prev = t->sc_cur;
		t->sc_cur = swap;

		cpu_now = t->sched_cur.cpu_ns + t->inflight_ns;
		sched_interval(&t->sched_cur, &t->sched_prev, cpu_now,
			       t->cpu_prev_ns,
			       (__u64)interval_ms * NSEC_PER_MSEC, &sr);
		t->sched_prev = t->sched_cur;
		t->cpu_prev_ns = cpu_now;

		ncul = culprit_top(t->cul, t->ncul, CULPRIT_TOP_N);
		t->ncul = 0;
		if (obs->msg_enabled) {
			msg_interval(&t->msg_cur, &t->msg_prev, &mr);
			t->msg_prev = t->msg_cur;
		}
		mem_interval(&t->mem_cur, &t->mem_prev, &t->rss_cur, &memr);
		t->mem_prev = t->mem_cur;
		err = write_line(obs, line,
				 format_sample_mem(
					 line, sizeof(line), &m, &delta, top,
					 ntop, &sr, t->cul, ncul,
					 obs->msg_enabled ? &mr : NULL, &memr));
		if (err)
			return err;
	}

	for (i = 0, j = 0; i < obs->nt; i++) {
		struct target *t = &obs->t[i];
		__u32 key = t->pid;

		if (!t->exited) {
			obs->t[j++] = *t;
			continue;
		}
		err = write_line(obs, line,
				 format_target_exit(line, sizeof(line), m.ts_ms,
						    t->pid, t->exit_code,
						    t->signal));
		if (err)
			return err;
		bpf_map__delete_elem(obs->skel->maps.stats, &key, sizeof(key),
				     0);
		bpf_map__delete_elem(obs->skel->maps.sched, &key, sizeof(key),
				     0);
		bpf_map__delete_elem(obs->skel->maps.mem_faults, &key,
				     sizeof(key), 0);
		bpf_map__delete_elem(obs->skel->maps.rss_map, &key, sizeof(key),
				     0);
		if (obs->msg_enabled)
			bpf_map__delete_elem(obs->skel->maps.msg_stats_map,
					     &key, sizeof(key), 0);
		bpf_map__delete_elem(obs->skel->maps.targets, &key, sizeof(key),
				     0);
		free_target(t);
	}
	obs->nt = j;
	return 0;
}

static int emit_start(struct observer *obs, unsigned int interval_ms)
{
	char line[LINE_MAX_LEN];
	struct utsname u;
	int pids[OBSERVER_MAX_PIDS];
	int i, n = 0;

	if (uname(&u))
		snprintf(u.release, sizeof(u.release), "unknown");
	for (i = 0; i < obs->nt && n < OBSERVER_MAX_PIDS; i++)
		pids[n++] = obs->t[i].pid;
	return write_line(
		obs, line,
		format_observer_start(line, sizeof(line),
				      now_ns(CLOCK_REALTIME) / NSEC_PER_MSEC,
				      pids, n, interval_ms, u.release));
}

/* --- launch mode ---------------------------------------------------------- */

/* Run as the user who called sudo, not as root. Returns 0 or -errno. */
static int drop_privileges(void)
{
	const char *uid_s = getenv("SUDO_UID");
	const char *gid_s = getenv("SUDO_GID");
	const char *user = getenv("SUDO_USER");
	unsigned long uid, gid;
	gid_t groups[1];
	char *end;

	if (getuid() != 0 || !uid_s || !gid_s)
		return 0;
	errno = 0;
	uid = strtoul(uid_s, &end, 10);
	if (errno || *end || uid > UINT_MAX)
		return -EINVAL;
	gid = strtoul(gid_s, &end, 10);
	if (errno || *end || gid > UINT_MAX)
		return -EINVAL;

	groups[0] = (gid_t)gid;
	if (user ? initgroups(user, groups[0]) : setgroups(1, groups))
		return -errno;
	if (setgid(gid) || setuid(uid))
		return -errno;
	return 0;
}

/*
 * Fork CMD stopped before exec: it waits for one byte on *go_fd. If exec
 * fails, the child writes errno to *err_fd (close-on-exec, so a successful
 * exec closes it with nothing written).
 */
static int launch(char **argv, bool stdout_to_stderr, pid_t *pid, int *go_fd,
		  int *err_fd)
{
	int go[2], ep[2];
	pid_t p;

	if (pipe2(go, O_CLOEXEC))
		return -errno;
	if (pipe2(ep, O_CLOEXEC)) {
		close(go[0]);
		close(go[1]);
		return -errno;
	}

	p = fork();
	if (p < 0) {
		int err = -errno;

		close(go[0]);
		close(go[1]);
		close(ep[0]);
		close(ep[1]);
		return err;
	}
	if (p == 0) {
		char c;
		int e;

		close(go[1]);
		close(ep[0]);
		if (read(go[0], &c, 1) != 1)
			_exit(1); /* observer gave up */
		if (stdout_to_stderr && dup2(STDERR_FILENO, STDOUT_FILENO) < 0)
			_exit(127);
		e = -drop_privileges();
		if (!e) {
			execvp(argv[0], argv);
			e = errno;
		}
		if (write(ep[1], &e, sizeof(e)) < 0)
			_exit(127);
		_exit(127);
	}

	close(go[0]);
	close(ep[1]);
	*pid = p;
	*go_fd = go[1];
	*err_fd = ep[0];
	return 0;
}

/* Let the child exec. Returns 0, or the child's exec errno as -errno. */
static int release(int go_fd, int err_fd)
{
	ssize_t n;
	int e = 0;

	n = write(go_fd, "x", 1);
	close(go_fd);
	if (n != 1) {
		close(err_fd);
		return -EPIPE;
	}
	n = read(err_fd, &e, sizeof(e));
	close(err_fd);
	return n == sizeof(e) ? -e : 0;
}

/* --- main ----------------------------------------------------------------- */

static int open_output(const char *path, FILE **out)
{
	const char *uid_s = getenv("SUDO_UID");
	const char *gid_s = getenv("SUDO_GID");
	FILE *f;

	if (!path) {
		*out = stdout;
		return 0;
	}
	f = fopen(path, "w");
	if (!f)
		return -errno;
	/* Under sudo, hand the file to the user, not root. */
	if (getuid() == 0 && uid_s && gid_s &&
	    fchown(fileno(f), (uid_t)strtoul(uid_s, NULL, 10),
		   (gid_t)strtoul(gid_s, NULL, 10)))
		info("warning: cannot chown %s: %s\n", path, strerror(errno));
	*out = f;
	return 0;
}

/* Wait until the deadline, handling events. Returns 0 or -errno. */
static int wait_until(struct observer *obs, long long deadline)
{
	for (;;) {
		long long now = now_ns(CLOCK_MONOTONIC);
		int timeout, err;

		if (now >= deadline || stopping || all_exited(obs))
			return 0;
		timeout = (int)((deadline - now + NSEC_PER_MSEC - 1) /
				NSEC_PER_MSEC);
		err = ring_buffer__poll(obs->rb, timeout);
		if (obs->err)
			return obs->err;
		if (err < 0 && err != -EINTR)
			return err;
		check_gone(obs);
	}
}

static int run_loop(struct observer *obs, const struct observer_opts *o)
{
	long long interval = (long long)o->interval_ms * NSEC_PER_MSEC;
	long long last, next, now;
	unsigned long long rounds = 0, max_rounds = 0;
	int err;

	if (o->duration_s) {
		max_rounds = (unsigned long long)o->duration_s * 1000 /
			     o->interval_ms;
		if (!max_rounds)
			max_rounds = 1;
	}

	last = next = obs->start_ns ? obs->start_ns : now_ns(CLOCK_MONOTONIC);
	while (!stopping) {
		next += interval;
		err = wait_until(obs, next);
		if (err)
			return err;
		if (stopping)
			break; /* Ctrl-C: don't emit a partial interval */

		now = now_ns(CLOCK_MONOTONIC);
		err = emit_round(obs, (now - last + NSEC_PER_MSEC / 2) /
					      NSEC_PER_MSEC);
		if (err)
			return err;
		last = now;

		if (!obs->nt) {
			info("All targets exited.\n");
			break;
		}
		if (max_rounds && ++rounds >= max_rounds)
			break;
	}
	return 0;
}

int main(int argc, char **argv)
{
	struct observer obs = {.out = stdout};
	struct observer_opts o;
	struct sigaction sa;
	int go_fd = -1, err_fd = -1;
	int ret = EXIT_USAGE;
	char msg[256];
	__u8 one = 1;
	int i, err;

	if (observer_parse_args(argc, argv, &o, msg, sizeof(msg))) {
		fprintf(stderr, "observer: %s\n", msg);
		for (i = 0; i < (int)ARRAY_SIZE(USAGE); i++)
			fprintf(stderr, "%s\n", USAGE[i]);
		return EXIT_USAGE;
	}
	verbosity = o.verbosity;
	libbpf_set_print(libbpf_print);

	/* Check the targets before loading anything. */
	for (i = 0; i < o.npids; i++) {
		if (kill(o.pids[i], 0) && errno == ESRCH) {
			fprintf(stderr, "observer: no process with pid %d\n",
				o.pids[i]);
			return EXIT_NO_TARGET;
		}
	}

	err = open_output(o.out_path, &obs.out);
	if (err) {
		fprintf(stderr, "observer: cannot open %s: %s\n", o.out_path,
			strerror(-err));
		return EXIT_USAGE;
	}

	obs.ncpus = libbpf_num_possible_cpus();
	if (obs.ncpus <= 0) {
		fprintf(stderr, "observer: cannot count CPUs: %s\n",
			strerror(-obs.ncpus));
		goto out;
	}
	obs.percpu = calloc(obs.ncpus, sizeof(*obs.percpu));
	obs.nr_percpu = calloc(obs.ncpus, sizeof(*obs.nr_percpu));
	obs.sched_percpu = calloc(obs.ncpus, sizeof(*obs.sched_percpu));
	obs.cul_percpu = calloc(obs.ncpus, sizeof(*obs.cul_percpu));
	obs.msg_percpu = calloc(obs.ncpus, sizeof(*obs.msg_percpu));
	obs.mem_percpu = calloc(obs.ncpus, sizeof(*obs.mem_percpu));
	if (!obs.percpu || !obs.nr_percpu || !obs.sched_percpu ||
	    !obs.cul_percpu || !obs.msg_percpu || !obs.mem_percpu) {
		perror("observer: calloc");
		goto out;
	}

	if (o.cmd_argv) {
		pid_t pid;

		/* Keep the JSON stream clean: CMD's stdout goes to stderr. */
		err = launch(o.cmd_argv, !o.out_path, &pid, &go_fd, &err_fd);
		if (err) {
			fprintf(stderr, "observer: cannot start %s: %s\n",
				o.cmd_argv[0], strerror(-err));
			goto out;
		}
		obs.child = pid;
		err = add_target(&obs, pid);
	} else {
		for (i = 0, err = 0; i < o.npids && !err; i++)
			err = add_target(&obs, o.pids[i]);
	}
	if (err) {
		fprintf(stderr, "observer: %s\n", strerror(-err));
		goto out;
	}

	ret = EXIT_BPF;
	obs.skel = observer_bpf__open();
	if (!obs.skel) {
		fprintf(stderr, "observer: cannot open BPF programs: %s\n",
			strerror(errno));
		goto out;
	}
	obs.msg_enabled = o.msg_layout != MSG_LAYOUT_NONE;
	if (o.msg_layout == MSG_LAYOUT_NET) {
		obs.skel->rodata->msg_pkt_size = MSG_NET_PKT_SIZE;
		obs.skel->rodata->msg_ts_offset = MSG_NET_TS_OFFSET;
	} else if (o.msg_layout == MSG_LAYOUT_UNIX) {
		obs.skel->rodata->msg_pkt_size = MSG_UNIX_PKT_SIZE;
		obs.skel->rodata->msg_ts_offset = MSG_UNIX_TS_OFFSET;
	} else {
		bpf_program__set_autoload(obs.skel->progs.on_enter_recvfrom,
					  false);
		bpf_program__set_autoload(obs.skel->progs.on_exit_recvfrom,
					  false);
		bpf_program__set_autoload(obs.skel->progs.on_enter_read, false);
		bpf_program__set_autoload(obs.skel->progs.on_exit_read, false);
	}
	obs.skel->rodata->msg_stale_ns = (__u64)o.stale_us * 1000ULL;
	{
		long pgsz = sysconf(_SC_PAGESIZE);

		obs.skel->rodata->obs_page_size =
			pgsz > 0 ? (__u64)pgsz : 4096ULL;
	}
	bpf_program__set_autoattach(obs.skel->progs.seed_rss, false);
	err = observer_bpf__load(obs.skel);
	if (err) {
		fprintf(stderr, "observer: cannot load BPF programs: %s\n",
			strerror(-err));
		goto out;
	}
	obs.skel->bss->slow_wait_ns = (__u64)o.slow_wait_us * 1000;
	for (i = 0; i < obs.nt; i++) {
		__u32 key = obs.t[i].pid;

		err = bpf_map__update_elem(obs.skel->maps.targets, &key,
					   sizeof(key), &one, sizeof(one), 0);
		if (err) {
			fprintf(stderr, "observer: cannot add target: %s\n",
				strerror(-err));
			goto out;
		}
	}
	err = observer_bpf__attach(obs.skel);
	if (err) {
		fprintf(stderr, "observer: cannot attach BPF programs: %s\n",
			strerror(-err));
		goto out;
	}
	obs.rb = ring_buffer__new(bpf_map__fd(obs.skel->maps.events), on_event,
				  &obs, NULL);
	if (!obs.rb) {
		fprintf(stderr, "observer: cannot open ring buffer: %s\n",
			strerror(errno));
		goto out;
	}

	ret = EXIT_USAGE;
	memset(&sa, 0, sizeof(sa));
	sa.sa_handler = on_signal; /* no SA_RESTART: wake up the poll */
	sigaction(SIGINT, &sa, NULL);
	sigaction(SIGTERM, &sa, NULL);
	signal(SIGPIPE, SIG_IGN);

	/*
	 * The first interval starts now, before a launched command is released:
	 * seeding RSS below walks every task and can take longer than a short
	 * command's whole run (market-data), which must still be timed.
	 */
	obs.start_ns = now_ns(CLOCK_MONOTONIC);
	if (go_fd >= 0) {
		err = release(go_fd, err_fd);
		go_fd = err_fd = -1;
		if (err) {
			fprintf(stderr, "observer: cannot run %s: %s\n",
				o.cmd_argv[0], strerror(-err));
			waitpid(obs.child, NULL, 0);
			obs.child = 0;
			ret = EXIT_NO_TARGET;
			goto out;
		}
	}
	seed_rss(&obs);

	err = emit_start(&obs, o.interval_ms);
	if (!err) {
		if (o.cmd_argv)
			info("Running %s (pid %d); Ctrl-C to stop.\n",
			     o.cmd_argv[0], obs.child);
		else
			info("Watching %d process(es); Ctrl-C to stop.\n",
			     obs.nt);
		err = run_loop(&obs, &o);
	}
	if (err) {
		fprintf(stderr, "observer: %s\n", strerror(-err));
		goto out;
	}
	ret = EXIT_OK;

out:
	if (go_fd >= 0) {
		close(go_fd); /* never released: child sees EOF and exits */
		waitpid(obs.child, NULL, 0);
	}
	if (err_fd >= 0)
		close(err_fd);
	ring_buffer__free(obs.rb);
	observer_bpf__destroy(obs.skel);
	if (obs.out && obs.out != stdout)
		fclose(obs.out);
	free(obs.percpu);
	free(obs.nr_percpu);
	free(obs.sched_percpu);
	free(obs.cul_percpu);
	free(obs.msg_percpu);
	free(obs.mem_percpu);
	for (i = 0; i < obs.nt; i++)
		free_target(&obs.t[i]);
	free(obs.t);
	return ret;
}
