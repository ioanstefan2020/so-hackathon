// SPDX-License-Identifier: GPL-2.0
/*
 * Paced POSIX shared-memory feed producer speaking market-data/shm wire format.
 */
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#include "common.h"
#include "wire.h"

static int shm_send_one(void *ctx, const struct feed_record *rec)
{
	struct feed_shm_info *info = ctx;
	struct feed_msg_packet pkt;

	memset(&pkt, 0, sizeof(pkt));
	memcpy(pkt.symbol, rec->symbol, sizeof(pkt.symbol));
	pkt.price = rec->price;
	if (clock_gettime(CLOCK_MONOTONIC, &pkt.timestamp) < 0)
		return -1;

	pthread_mutex_lock(&info->mutex);
	while (info->nr_produced - info->nr_consumed == FEED_SHM_BUFFER_LIMIT &&
	       !feed_stop) {
		struct timespec wt;

		clock_gettime(CLOCK_REALTIME, &wt);
		wt.tv_nsec += 50000000L;
		if (wt.tv_nsec >= 1000000000L) {
			wt.tv_nsec -= 1000000000L;
			wt.tv_sec += 1;
		}
		pthread_cond_timedwait(&info->cond, &info->mutex, &wt);
	}
	if (feed_stop) {
		pthread_mutex_unlock(&info->mutex);
		return 1;
	}
	info->packets[info->nr_produced % FEED_SHM_BUFFER_LIMIT] = pkt;
	info->nr_produced++;
	pthread_cond_signal(&info->cond);
	pthread_mutex_unlock(&info->mutex);
	return 0;
}

int main(int argc, char **argv)
{
	struct feed_cfg cfg;
	struct feed_record *recs = NULL;
	size_t nrecs = 0;
	int fd = -1;
	void *ptr = MAP_FAILED;
	struct feed_shm_info *info = NULL;
	pthread_mutexattr_t mattr;
	pthread_condattr_t cattr;
	int rc = 1;

	if (feed_parse_args(argc, argv, &cfg) < 0)
		return 1;
	if (feed_load_records(cfg.file_path, &recs, &nrecs) < 0)
		return 1;
	feed_install_signals();

	shm_unlink(FEED_SHM_NAME);
	fd = shm_open(FEED_SHM_NAME, O_CREAT | O_RDWR, 0666);
	if (fd < 0) {
		perror("shm_open");
		goto out;
	}
	if (ftruncate(fd, sizeof(struct feed_shm_info)) < 0) {
		perror("ftruncate");
		shm_unlink(FEED_SHM_NAME);
		goto out;
	}
	ptr = mmap(NULL, sizeof(struct feed_shm_info), PROT_READ | PROT_WRITE,
		   MAP_SHARED, fd, 0);
	if (ptr == MAP_FAILED) {
		perror("mmap");
		shm_unlink(FEED_SHM_NAME);
		goto out;
	}

	info = ptr;
	memset(info, 0, sizeof(*info));

	pthread_mutexattr_init(&mattr);
	pthread_mutexattr_setpshared(&mattr, PTHREAD_PROCESS_SHARED);
	pthread_mutex_init(&info->mutex, &mattr);
	pthread_mutexattr_destroy(&mattr);

	pthread_condattr_init(&cattr);
	pthread_condattr_setpshared(&cattr, PTHREAD_PROCESS_SHARED);
	pthread_cond_init(&info->cond, &cattr);
	pthread_condattr_destroy(&cattr);

	if (feed_run_loop(&cfg, recs, nrecs, shm_send_one, info) == 0)
		rc = 0;

	pthread_mutex_lock(&info->mutex);
	info->finished = true;
	pthread_cond_signal(&info->cond);
	pthread_mutex_unlock(&info->mutex);

out:
	if (ptr != MAP_FAILED)
		munmap(ptr, sizeof(struct feed_shm_info));
	if (fd >= 0)
		close(fd);
	free(recs);
	return rc;
}
