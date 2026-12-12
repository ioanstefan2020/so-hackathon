// SPDX-License-Identifier: GPL-2.0
/*
 * Paced UNIX domain socket feed producer speaking market-data/unix-sock wire format.
 */
#define _POSIX_C_SOURCE 200809L
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#include "common.h"
#include "wire.h"

static int unix_send_one(void *ctx, const struct feed_record *rec)
{
	int client_fd = *(int *)ctx;
	struct feed_msg_packet pkt;

	memset(&pkt, 0, sizeof(pkt));
	memcpy(pkt.symbol, rec->symbol, sizeof(pkt.symbol));
	pkt.price = rec->price;
	if (clock_gettime(CLOCK_MONOTONIC, &pkt.timestamp) < 0)
		return -1;
	return feed_send_all(client_fd, &pkt, sizeof(pkt));
}

int main(int argc, char **argv)
{
	struct feed_cfg cfg;
	struct feed_record *recs = NULL;
	size_t nrecs = 0;
	int server_fd = -1;
	int client_fd = -1;
	struct sockaddr_un addr;
	int rc = 1;

	if (feed_parse_args(argc, argv, &cfg) < 0)
		return 1;
	if (feed_load_records(cfg.file_path, &recs, &nrecs) < 0)
		return 1;
	feed_install_signals();

	server_fd = socket(AF_UNIX, SOCK_STREAM, 0);
	if (server_fd < 0) {
		perror("socket");
		goto out;
	}

	memset(&addr, 0, sizeof(addr));
	addr.sun_family = AF_UNIX;
	snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", FEED_UNIX_PATH);
	unlink(FEED_UNIX_PATH);

	if (bind(server_fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
		perror("bind");
		goto out;
	}
	if (listen(server_fd, 1) < 0) {
		perror("listen");
		goto out;
	}

	client_fd = accept(server_fd, NULL, NULL);
	if (client_fd < 0) {
		perror("accept");
		goto out;
	}

	if (feed_run_loop(&cfg, recs, nrecs, unix_send_one, &client_fd) == 0)
		rc = 0;
	shutdown(client_fd, SHUT_WR);

out:
	if (client_fd >= 0)
		close(client_fd);
	if (server_fd >= 0) {
		close(server_fd);
		unlink(FEED_UNIX_PATH);
	}
	free(recs);
	return rc;
}
