/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Who held the CPU while a target thread waited for it (D2.3). Shared by
 * observer.bpf.c and the unit tests, so the kernel and the tests run the
 * same code.
 *
 * Each CPU keeps a short history of who held it: one slice per
 * sched_switch, {process, comm, start, end}. When a target thread that was
 * runnable since ws gets the CPU at we, its wait [ws, we] is split over the
 * slices it overlaps: each slice's process is charged its overlap. So if
 * backup-job ran 3 ms, the feed producer 10 us, then backup-job 3 ms more,
 * backup-job is charged 6 ms and the producer 10 us, even though the
 * producer ran last.
 *
 * Not charged: the idle task (tgid 0) and any part of a wait older than the
 * history. A thread of the waiting process itself is charged like anyone
 * else: its tgid is the waiter's own (self-contention).
 *
 * The includer provides __u32/__u64, OBSERVER_COMM_LEN and __always_inline.
 */
#ifndef OBSERVER_CULPRIT_ACCOUNT_H
#define OBSERVER_CULPRIT_ACCOUNT_H

#ifndef __bpf__
#include <sys/cdefs.h> /* __always_inline in user space */
#endif

/* Slices remembered per CPU (a power of two). */
#define CULPRIT_HIST 16

struct cpu_slice {
	__u64 start; /* 0: began before we attached */
	__u64 end;   /* 0: empty slot */
	__u32 tgid;  /* who held the CPU; 0: idle */
	__u32 pad;
	char comm[OBSERVER_COMM_LEN]; /* always NUL-terminated */
};

struct cpu_slices {
	__u64 cur_since; /* current occupant has the CPU since (0: unknown) */
	__u32 next;	 /* slot written next */
	__u32 pad;
	struct cpu_slice s[CULPRIT_HIST];
};

/* One slice's share of a wait. */
struct culprit_charge {
	__u32 tgid;
	__u32 slot; /* index in cpu_slices.s, for the comm */
	__u64 ns;
};

/*
 * Copy a comm: at most OBSERVER_COMM_LEN - 1 bytes, stopping at a NUL,
 * then NUL-padded. src need not be NUL-terminated.
 */
static __always_inline void culprit_copy_comm(char *dst, const char *src)
{
	int i, end = 0;

	for (i = 0; i < OBSERVER_COMM_LEN - 1; i++) {
		if (!end && !src[i])
			end = 1;
		dst[i] = end ? 0 : src[i];
	}
	dst[OBSERVER_COMM_LEN - 1] = 0;
}

/*
 * A switch on this CPU at now: the outgoing task (process tgid, comm) held
 * the CPU since h->cur_since. Remember that slice; the incoming task holds
 * the CPU from now.
 */
static __always_inline void culprit_record(struct cpu_slices *h, __u32 tgid,
					   const char *comm, __u64 now)
{
	struct cpu_slice *s = &h->s[h->next & (CULPRIT_HIST - 1)];

	s->start = h->cur_since;
	s->end = now;
	s->tgid = tgid;
	s->pad = 0;
	culprit_copy_comm(s->comm, comm);
	h->cur_since = now;
	h->next = (h->next + 1) & (CULPRIT_HIST - 1);
}

/* How much of the wait [ws, we] slice s covers, in ns. */
static __always_inline __u64 culprit_overlap(const struct cpu_slice *s,
					     __u64 ws, __u64 we)
{
	__u64 a = s->start > ws ? s->start : ws;
	__u64 b = s->end < we ? s->end : we;

	if (!s->end || b <= a)
		return 0;
	return b - a;
}

/* What slice s is charged for the wait [ws, we]: 0 if idle or no overlap. */
static __always_inline __u64 culprit_slot_charge(const struct cpu_slice *s,
						 __u64 ws, __u64 we)
{
	if (!s->tgid)
		return 0;
	return culprit_overlap(s, ws, we);
}

/*
 * Does a charge of ns to tgid beat the best one so far (best_ns 0: none
 * yet)? Bigger wins; ties go to the lower tgid.
 */
static __always_inline int culprit_beats(__u64 ns, __u32 tgid, __u64 best_ns,
					 __u32 best_tgid)
{
	return ns > best_ns || (ns == best_ns && tgid < best_tgid);
}

/*
 * The BPF program can't run this loop as is (the verifier would explore
 * too many paths): it runs culprit_slot_charge() per slot in a bpf_loop()
 * callback instead. Same per-slot code, so these tests cover it.
 *
 * Split the wait [ws, we] over the CPU's slices: one charge per slice that
 * overlaps it, idle skipped. A process with several slices gets several
 * charges (the caller adds them up). out has room for CULPRIT_HIST.
 * Returns the number of charges.
 */
static __always_inline int culprit_split(const struct cpu_slices *h, __u64 ws,
					 __u64 we, struct culprit_charge *out)
{
	int i, n = 0;

	for (i = 0; i < CULPRIT_HIST; i++) {
		const struct cpu_slice *s = &h->s[i];
		__u64 ns = culprit_slot_charge(s, ws, we);

		if (!ns || n >= CULPRIT_HIST)
			continue;
		out[n].tgid = s->tgid;
		out[n].slot = i;
		out[n].ns = ns;
		n++;
	}
	return n;
}

/*
 * The charge to name in a slow_wait event: the biggest single one (ties:
 * the lower tgid). -1 if n is 0.
 */
static __always_inline int culprit_biggest(const struct culprit_charge *c,
					   int n)
{
	int i, best = -1;

	for (i = 0; i < n && i < CULPRIT_HIST; i++) {
		if (best < 0 ||
		    culprit_beats(c[i].ns, c[i].tgid, c[best].ns, c[best].tgid))
			best = i;
	}
	return best;
}

#endif /* OBSERVER_CULPRIT_ACCOUNT_H */
