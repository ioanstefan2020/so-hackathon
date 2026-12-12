// SPDX-License-Identifier: GPL-2.0
/*
 * Paced TCP feed producer speaking market-data/net-sock wire format.
 */
#define _POSIX_C_SOURCE 200809L
#include <arpa/inet.h>
#include <netinet/in.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#include "common.h"
#include "wire.h"

static int net_send_one(void *ctx, const struct feed_record *rec)
{
	int client_fd = *(int *)ctx;
	struct feed_net_packet pkt;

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
	int opt = 1;
	struct sockaddr_in addr;
	int rc = 1;

	if (feed_parse_args(argc, argv, &cfg) < 0)
		return 1;
	if (feed_load_records(cfg.file_path, &recs, &nrecs) < 0)
		return 1;
	feed_install_signals();

	server_fd = socket(AF_INET, SOCK_STREAM, 0);
	if (server_fd < 0) {
		perror("socket");
		goto out;
	}
	setsockopt(server_fd, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));

	memset(&addr, 0, sizeof(addr));
	addr.sin_family = AF_INET;
	if (inet_pton(AF_INET, FEED_NET_IP, &addr.sin_addr) != 1) {
		fprintf(stderr, "invalid bind address\n");
		goto out;
	}
	addr.sin_port = htons(FEED_NET_PORT);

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

	if (feed_run_loop(&cfg, recs, nrecs, net_send_one, &client_fd) == 0)
		rc = 0;
	shutdown(client_fd, SHUT_WR);

out:
	if (client_fd >= 0)
		close(client_fd);
	if (server_fd >= 0)
		close(server_fd);
	free(recs);
	return rc;
}
