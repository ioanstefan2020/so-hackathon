/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Per-message latency math and packet bounds (D2.5), shared by
 * observer.bpf.c and user space.
 *
 * The includer provides __u32/__u64/__s64 and MSG_HIST_BUCKETS.
 */
#ifndef OBSERVER_MSG_ACCOUNT_H
#define OBSERVER_MSG_ACCOUNT_H

#ifndef __bpf__
#include <linux/types.h>
#include <sys/cdefs.h> /* __always_inline in user space */
#endif
#include "observer.h"

#define MSG_MAX_PKTS_PER_READ 8

#define MSG_NET_PKT_SIZE 27
#define MSG_NET_TS_OFFSET 11

#define MSG_UNIX_PKT_SIZE 32
#define MSG_UNIX_TS_OFFSET 0

#define MSG_TS_SIZE 16

/* Reject bogus buffers (non-feed reads or uninitialized memory) > 60s old. */
#define MSG_MAX_VALID_LATENCY_NS (60ULL * 1000000000ULL)

struct msg_timespec {
	__s64 tv_sec;
	__s64 tv_nsec;
};

struct msg_read_args {
	__u64 buf;
	__u64 len;
};

/* Round nanoseconds to nearest microseconds without overflow. */
static __always_inline __u64 msg_ns_to_us(__u64 ns)
{
	return (ns / 1000ULL) + ((ns % 1000ULL) >= 500ULL);
}

/*
 * Log2 histogram bucket for latency in microseconds:
 * bucket 0: 0 us
 * bucket b (1..30): [2^(b-1), 2^b) us
 * bucket 31: >= 2^30 us
 */
static __always_inline __u32 msg_log2_bucket(__u64 us)
{
	__u32 b = 0;

	if (!us)
		return 0;
	if (us >= (1ULL << 30))
		return MSG_HIST_BUCKETS - 1;
	if (us >= (1ULL << 16)) {
		b += 16;
		us >>= 16;
	}
	if (us >= (1ULL << 8)) {
		b += 8;
		us >>= 8;
	}
	if (us >= (1ULL << 4)) {
		b += 4;
		us >>= 4;
	}
	if (us >= (1ULL << 2)) {
		b += 2;
		us >>= 2;
	}
	if (us >= (1ULL << 1)) {
		b += 1;
		us >>= 1;
	}
	return b + 1;
}

/* Number of complete packets in bytes, capped at MSG_MAX_PKTS_PER_READ. */
static __always_inline __u32 msg_packet_count(__u64 bytes, __u32 pkt_size,
					      __u32 ts_offset)
{
	__u64 need = 0;
	__u32 i;

	if (pkt_size == 0 || ts_offset > pkt_size ||
	    pkt_size - ts_offset < MSG_TS_SIZE)
		return 0;
	for (i = 0; i < MSG_MAX_PKTS_PER_READ; i++) {
		need += pkt_size;
		if (bytes < need)
			return i;
	}
	return MSG_MAX_PKTS_PER_READ;
}

/* Byte offset of the timestamp inside packet pkt_idx. */
static __always_inline __u64 msg_packet_ts_offset(__u32 pkt_idx, __u32 pkt_size,
						  __u32 ts_offset)
{
	return (__u64)pkt_idx * (__u64)pkt_size + (__u64)ts_offset;
}

/*
 * Validate a CLOCK_MONOTONIC timespec against now_ns and compute latency.
 * Returns 1 if valid and sets *lat_ns, 0 otherwise.
 */
static __always_inline int msg_timespec_latency(__u64 now_ns, __s64 tv_sec,
						__s64 tv_nsec, __u64 *lat_ns)
{
	__u64 ts_ns, diff;

	if (tv_sec < 0 || tv_nsec < 0 || tv_nsec >= 1000000000LL)
		return 0;
	if (tv_sec == 0 && tv_nsec == 0)
		return 0;
	if ((__u64)tv_sec > 18446744072ULL)
		return 0;
	ts_ns = (__u64)tv_sec * 1000000000ULL + (__u64)tv_nsec;
	if (ts_ns > now_ns)
		return 0;
	diff = now_ns - ts_ns;
	if (diff > MSG_MAX_VALID_LATENCY_NS)
		return 0;
	*lat_ns = diff;
	return 1;
}

#endif /* OBSERVER_MSG_ACCOUNT_H */
