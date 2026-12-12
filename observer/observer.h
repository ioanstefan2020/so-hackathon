/* SPDX-License-Identifier: GPL-2.0 */
/* Types shared by observer.bpf.c and main.c. */
#ifndef OBSERVER_H
#define OBSERVER_H

/* <10us, <100us, <1ms, <10ms, >=10ms */
#define SYSCALL_HIST_BUCKETS 5

/* Log2 latency buckets for per-message latency (D2.5): 0us, [1,2), ..., >=2^30us. */
#define MSG_HIST_BUCKETS 32

/* Processes watched at once, including followed children. */
#define OBSERVER_MAX_TARGETS 1024

#define OBSERVER_COMM_LEN 16

struct syscall_stats {
	/* Completed syscalls, bucketed by duration. */
	__u64 duration_hist[SYSCALL_HIST_BUCKETS];
	/* Negative return values. */
	__u64 errors;
	/* Exits without a recorded entry. */
	__u64 unmatched_exits;
	/* Entry timestamps that could not be stored. */
	__u64 start_failures;
};

/* Per-syscall counters: key of the syscall_nr_stats map. */
struct syscall_nr_key {
	__u32 tgid;
	__u32 nr;
};

struct syscall_nr_stats {
	__u64 count;
	__u64 errors;
	__u64 total_ns;
	/* Longest call in interval max_epoch (user space bumps the epoch). */
	__u64 max_ns;
	__u64 max_epoch;
};

/*
 * Scheduler counters of one process (D2.2), per CPU, keyed by tgid. Filled
 * from sched_account() deltas. threads is a snapshot (signal->nr_threads):
 * when summing CPUs, the copy with the newest threads_ts wins.
 */
struct sched_stats {
	__u64 cpu_ns; /* completed on-CPU slices */
	__u64 voluntary;
	__u64 involuntary;
	__u64 delay_ns; /* runnable delay */
	__u64 delay_hist[SYSCALL_HIST_BUCKETS];
	__u64 off_blocked_ns;
	__u64 off_runnable_ns;
	__u64 migrations;
	__u64 threads;
	__u64 threads_ts; /* 0: threads never seen */
};

/* Wait culprits (D2.3): key of the culprits map (per CPU). */
struct culprit_key {
	__u32 tgid;    /* the waiting target */
	__u32 culprit; /* process that held the CPU; == tgid: self-contention */
};

struct culprit_stats {
	__u64 wait_ns; /* target wait charged to the culprit on this CPU */
	__u64 waits;   /* waits it took part in */
	char comm[OBSERVER_COMM_LEN]; /* NUL-terminated */
};

/* Per-message latency counters (D2.5), per CPU, keyed by tgid. */
struct msg_stats {
	__u64 count;
	__u64 stale;
	__u64 hist[MSG_HIST_BUCKETS];
	__u64 max_ns;
	__u64 max_epoch;
};

/* Memory / page-fault counters (D2.4). */
#define RSS_MEMBERS \
	4 /* MM_FILEPAGES, MM_ANONPAGES, MM_SWAPENTS, MM_SHMEMPAGES */

/* Per-CPU hash keyed by tgid: cumulative fault counters. */
struct mem_stats {
	__u64 minor_faults;
	__u64 major_faults;
};

/* Process-wide hash keyed by tgid: latest RSS member snapshots (bytes). */
struct rss_stats {
	__u64 members[RSS_MEMBERS];
	__u8 seen; /* 1 once seeded or updated by rss_stat */
	__u8 pad[7];
};

enum observer_event_type {
	/* A target forked a new process, which is now a target too. */
	EV_TARGET_NEW = 1,
	/* The last thread of a target exited. */
	EV_TARGET_EXIT = 2,
	/* A target thread waited for a CPU longer than slow_wait_ns. */
	EV_SLOW_WAIT = 3,
};

/* Ring buffer record, kernel -> user space. */
struct observer_event {
	__u32 type;		      /* enum observer_event_type */
	__u32 pid;		      /* tgid */
	__u32 ppid;		      /* EV_TARGET_NEW: parent tgid */
	__s32 exit_status;	      /* EV_TARGET_EXIT: raw task->exit_code */
	char comm[OBSERVER_COMM_LEN]; /* EV_SLOW_WAIT: the culprit's */
	/* EV_SLOW_WAIT only: */
	__u32 tid;
	__u32 cpu;
	__u64 wait_ns;
	__u32 culprit; /* tgid; 0: none found */
	__u32 pad;
};

#endif /* OBSERVER_H */
