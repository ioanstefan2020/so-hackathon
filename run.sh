#!/bin/bash
# Usage: ./run.sh <workload> <ipc> [role]
#   workload: market-data | cpu-intensive | io-intensive
#   ipc:      shm | unix | net
#   role:     consumer (default) | producer
# Output:     results/<workload>-<ipc>-<role>.json (one JSON object per line)

set -euo pipefail

usage() {
	echo "Usage: $0 <market-data|cpu-intensive|io-intensive> <shm|unix|net> [consumer|producer]" >&2
	exit 1
}

[ $# -ge 2 ] || usage
workload=$1
ipc=$2
role=${3:-consumer}

case $workload in
market-data) prefix=md ;;
cpu-intensive) prefix=cpuint ;;
io-intensive) prefix=io ;;
*) usage ;;
esac

case $ipc in
shm) dir=shm ;;
unix) dir=unix-sock ;;
net) dir=net-sock ;;
*) usage ;;
esac

case $role in
consumer | producer) ;;
*) usage ;;
esac

sudo=sudo
[ "$(id -u)" -eq 0 ] && sudo=

root=$(cd "$(dirname "$0")" && pwd)
cd "$root"
if [ "$(id -u)" -eq 0 ] && [ -n "${SUDO_USER:-}" ]; then
	sudo -u "$SUDO_USER" bash -lc "export PATH=\"\$HOME/.local/bin:\$PATH\"; cd '$root' && bazel build //..." >/dev/null
else
	bazel build //... >/dev/null
fi

bin=$root/bazel-bin
out=$root/results/$workload-$ipc-$role.json
mkdir -p "$root/results"

pids=()
cleanup() {
	kill "${pids[@]}" 2>/dev/null || true
	wait 2>/dev/null || true
}
trap cleanup EXIT

# Workloads open their input files relative to the variant directory.
cd "$root/$workload/$dir"

# Under sudo, run both peers as the calling user (the observer launches its
# target as that user too), so shm objects and sockets have one owner.
as_user=()
[ "$(id -u)" -eq 0 ] && [ -n "${SUDO_USER:-}" ] && as_user=(sudo -u "$SUDO_USER")
ipc_files=(/dev/shm/shm-object-name /dev/shm/shm-cpu-int /tmp/producer_consumer.sock)
rm -f "${ipc_files[@]}" 2>/dev/null || true

# Wait (up to 5 s) until the producer accepts consumers: the observer takes a
# moment to load before it lets a launched producer start.
wait_producer() {
	local i
	for i in $(seq 1 100); do
		case $ipc in
		shm) ls /dev/shm/shm-object-name /dev/shm/shm-cpu-int >/dev/null 2>&1 && break ;;
		unix) [ -S /tmp/producer_consumer.sock ] && break ;;
		net) ss -Hltn 'sport = :12026' 2>/dev/null | grep -q . && break ;;
		esac
		sleep 0.05
	done
	sleep 0.1
}

# The observed process is started by the observer itself (launch mode,
# "observer -- CMD"): it is attached before the program's first syscall.
# market-data finishes in tens of milliseconds, before an observer attached
# by PID would even be loaded. OBSERVER_ARGS adds options (e.g. -i 100).
observe() {
	# shellcheck disable=SC2086
	$sudo "$bin/observer/observer" ${OBSERVER_ARGS:-} -o "$out" -- "$@" >/dev/null &
	pids+=("$!")
}

if [ "$role" = producer ]; then
	observe "$bin/$workload/$prefix-$ipc-producer"
	producer=$!
	wait_producer
	"${as_user[@]}" "$bin/$workload/$prefix-$ipc-consumer" >/dev/null &
	consumer=$!
	pids+=("$consumer")
else
	"${as_user[@]}" "$bin/$workload/$prefix-$ipc-producer" >/dev/null &
	producer=$!
	pids+=("$producer")
	wait_producer
	observe "$bin/$workload/$prefix-$ipc-consumer"
	consumer=$!
fi

# The observer exits after its target does, once it has written the last
# (possibly short) interval and the target_exit line.
wait "$consumer" "$producer" || true
rm -f "${ipc_files[@]}" 2>/dev/null || true

if [ "$(id -u)" -eq 0 ] && [ -n "${SUDO_USER:-}" ]; then
	chown -R "$SUDO_USER:$(id -gn "$SUDO_USER")" "$root/results" 2>/dev/null || true
fi

echo "Observer output: $out ($(wc -l <"$out") samples)"
