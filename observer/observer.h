/* SPDX-License-Identifier: GPL-2.0 */
/* Types shared by observer.bpf.c and main.c. */
#ifndef OBSERVER_H
#define OBSERVER_H

/* <10us, <100us, <1ms, <10ms, >=10ms */
#define SYSCALL_HIST_BUCKETS 5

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

enum observer_event_type {
	/* A target forked a new process, which is now a target too. */
	EV_TARGET_NEW = 1,
	/* The last thread of a target exited. */
	EV_TARGET_EXIT = 2,
};

/* Ring buffer record, kernel -> user space. */
struct observer_event {
	__u32 type;	   /* enum observer_event_type */
	__u32 pid;	   /* tgid */
	__u32 ppid;	   /* EV_TARGET_NEW: parent tgid */
	__s32 exit_status; /* EV_TARGET_EXIT: raw task->exit_code */
	char comm[OBSERVER_COMM_LEN];
};

#endif /* OBSERVER_H */
