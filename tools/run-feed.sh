#!/bin/bash
# Run a paced feed producer + unmodified market-data consumer under the observer
# and write results/feed-<ipc>-<role>.json.
#
# Usage: sudo tools/run-feed.sh <shm|unix|net> [consumer|producer] [duration_s] [rate]

set -euo pipefail

usage() {
	echo "Usage: $0 <shm|unix|net> [consumer|producer] [duration_s] [rate]" >&2
	exit 1
}

[ $# -ge 1 ] || usage
ipc=$1
role=${2:-consumer}
duration=${3:-6}
rate=${4:-1000}

case $ipc in
shm | unix | net) ;;
*) usage ;;
esac

case $role in
consumer | producer) ;;
*) usage ;;
esac

case $duration in
'' | *[!0-9]* | 0)
	echo "error: duration must be a positive integer: $duration" >&2
	exit 1
	;;
esac

case $rate in
'' | *[!0-9]* | 0)
	echo "error: rate must be a positive integer: $rate" >&2
	exit 1
	;;
esac

if [ "$(id -u)" -ne 0 ]; then
	echo "run-feed.sh needs root to load eBPF. Run: sudo $0 $*" >&2
	exit 1
fi

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"

if [ -n "${SUDO_USER:-}" ]; then
	sudo -u "$SUDO_USER" bash -lc "export PATH=\"\$HOME/.local/bin:\$PATH\"; cd '$root' && bazel build //observer //feed/... //market-data/..." >/dev/null
else
	bazel build //observer //feed/... //market-data/... >/dev/null
fi

bin=$root/bazel-bin
out=$root/results/feed-$ipc-$role.json
mkdir -p "$root/results"

producer_bin=$bin/feed/feed-$ipc-producer
consumer_bin=$bin/market-data/md-$ipc-consumer
observer_bin=$bin/observer/observer
data_file=$root/market-data/updates__10k.txt

producer_pid=""
obs_pid=""
cleanup() {
	[ -n "$producer_pid" ] && kill "$producer_pid" 2>/dev/null || true
	[ -n "$obs_pid" ] && kill "$obs_pid" 2>/dev/null || true
	wait 2>/dev/null || true
	[ "$ipc" = shm ] && rm -f /dev/shm/shm-object-name
	[ "$ipc" = unix ] && rm -f /tmp/producer_consumer.sock
	return 0 # the test above is false for shm/net; don't make it the exit status
}
trap cleanup EXIT INT TERM

[ "$ipc" = shm ] && rm -f /dev/shm/shm-object-name
[ "$ipc" = unix ] && rm -f /tmp/producer_consumer.sock

as_user=()
if [ -n "${SUDO_USER:-}" ]; then
	as_user=(sudo -u "$SUDO_USER")
fi

if [ "$role" = consumer ]; then
	"${as_user[@]}" "$producer_bin" --rate "$rate" --duration "$duration" --file "$data_file" --loop >/dev/null 2>&1 &
	producer_pid=$!

	if [ "$ipc" = unix ]; then
		for _ in $(seq 1 60); do
			[ -S /tmp/producer_consumer.sock ] && break
			sleep 0.05
		done
	elif [ "$ipc" = shm ]; then
		for _ in $(seq 1 60); do
			[ -e /dev/shm/shm-object-name ] && break
			sleep 0.05
		done
	else
		for _ in $(seq 1 60); do
			grep -qE ':2EFA .* 0A ' /proc/net/tcp 2>/dev/null && break
			sleep 0.05
		done
	fi

	# Socket consumers: also measure per-message latency (D2.5). shm has no
	# per-message syscall, so no msg there.
	msg_args=()
	[ "$ipc" != shm ] && msg_args=(--msg-layout "$ipc")
	"$observer_bin" "${msg_args[@]}" -o "$out" -- "$consumer_bin" >/dev/null
	wait "$producer_pid" || true
else
	"$observer_bin" -o "$out" -- "$producer_bin" --rate "$rate" --duration "$duration" --file "$data_file" --loop >/dev/null &
	obs_pid=$!
	if [ "$ipc" = unix ]; then
		for _ in $(seq 1 60); do
			[ -S /tmp/producer_consumer.sock ] && break
			sleep 0.05
		done
	elif [ "$ipc" = shm ]; then
		for _ in $(seq 1 60); do
			[ -e /dev/shm/shm-object-name ] && break
			sleep 0.05
		done
	else
		for _ in $(seq 1 60); do
			grep -qE ':2EFA .* 0A ' /proc/net/tcp 2>/dev/null && break
			sleep 0.05
		done
	fi
	"${as_user[@]}" "$consumer_bin" >/dev/null
	wait "$obs_pid" || true
fi

if [ -n "${SUDO_USER:-}" ]; then
	chown "$SUDO_USER:$(id -gn "$SUDO_USER")" "$root/results" "$out" 2>/dev/null || true
fi

echo "Observer output: $out ($(wc -l <"$out") lines)"
