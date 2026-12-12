/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Syscall duration -> histogram bucket. Shared by observer.bpf.c and the
 * unit tests, so the kernel and the tests use the same code.
 *
 * The includer provides __u32/__u64 (vmlinux.h in BPF, <linux/types.h> in
 * user space).
 */
#ifndef OBSERVER_BUCKETS_H
#define OBSERVER_BUCKETS_H

#ifndef __bpf__
#include <sys/cdefs.h> /* __always_inline in user space */
#endif

/* Upper bounds (exclusive) of buckets 0..3; bucket 4 is everything above. */
#define BUCKET_10US_NS 10000ULL
#define BUCKET_100US_NS 100000ULL
#define BUCKET_1MS_NS 1000000ULL
#define BUCKET_10MS_NS 10000000ULL

/* <10us -> 0, <100us -> 1, <1ms -> 2, <10ms -> 3, >=10ms -> 4 */
static __always_inline __u32 duration_bucket(__u64 ns)
{
	if (ns < BUCKET_10US_NS)
		return 0;
	if (ns < BUCKET_100US_NS)
		return 1;
	if (ns < BUCKET_1MS_NS)
		return 2;
	if (ns < BUCKET_10MS_NS)
		return 3;
	return 4;
}

#endif /* OBSERVER_BUCKETS_H */
