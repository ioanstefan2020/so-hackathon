/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Exact wire-format definitions matching market-data/{net-sock,unix-sock,shm}/include/utils.h.
 * Static assertions guard against ABI drift without modifying market-data/.
 */
#ifndef FEED_WIRE_H
#define FEED_WIRE_H

#include <pthread.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <time.h>

#define FEED_NET_IP "127.0.0.1"
#define FEED_NET_PORT 12026
#define FEED_UNIX_PATH "/tmp/producer_consumer.sock"
#define FEED_SHM_NAME "shm-object-name"
#define FEED_SHM_BUFFER_LIMIT 100

#pragma pack(push, 1)
struct feed_net_packet {
	char symbol[7];
	unsigned int price;
	struct timespec timestamp;
};
#pragma pack(pop)

_Static_assert(sizeof(struct feed_net_packet) == 27, "net packet size");
_Static_assert(offsetof(struct feed_net_packet, timestamp) == 11,
	       "net packet timestamp offset");

struct feed_msg_packet {
	struct timespec timestamp;
	unsigned int price;
	char symbol[7];
};

_Static_assert(sizeof(struct feed_msg_packet) == 32, "unix/shm packet size");
_Static_assert(offsetof(struct feed_msg_packet, timestamp) == 0,
	       "unix/shm timestamp offset");
_Static_assert(offsetof(struct feed_msg_packet, price) == 16,
	       "unix/shm price offset");
_Static_assert(offsetof(struct feed_msg_packet, symbol) == 20,
	       "unix/shm symbol offset");

struct feed_shm_info {
	pthread_mutex_t mutex;
	pthread_cond_t cond;
	uint64_t nr_produced;
	uint64_t nr_consumed;
	struct feed_msg_packet packets[FEED_SHM_BUFFER_LIMIT];
	bool finished;
};

#endif /* FEED_WIRE_H */
