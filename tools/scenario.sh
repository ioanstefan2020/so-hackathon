#!/bin/bash
# Start a reproducible Pitwall scenario (feed + unmodified consumer + optional noise).
#
# Usage:
#   tools/scenario.sh <calm|noisy-neighbor|io-storm|mem-pressure>
#                     [--duration SEC] [--cpu N] [--ipc net|unix|shm]
#                     [--noise-at SEC] [--rate N]

set -uo pipefail

usage() {
	cat >&2 <<'EOF'
Usage: tools/scenario.sh <calm|noisy-neighbor|io-storm|mem-pressure>
                         [--duration SEC] [--cpu N] [--ipc net|unix|shm]
                         [--noise-at SEC] [--rate N]
EOF
	exit 1
}

is_uint() {
	[[ $1 =~ ^[0-9]+$ ]]
}

[ $# -ge 1 ] || usage
scenario=$1
shift

case $scenario in
calm | noisy-neighbor | io-storm | mem-pressure) ;;
*) usage ;;
esac

nproc_val=$(nproc)
cpu=$((nproc_val - 1))
duration=30
ipc=net
noise_at=15
rate=1000
threads=1

while [ $# -gt 0 ]; do
	case $1 in
	--duration)
		[ $# -ge 2 ] && is_uint "$2" && [ "$2" -ge 1 ] || usage
		duration=$2
		shift 2
		;;
	--cpu)
		[ $# -ge 2 ] && is_uint "$2" || usage
		cpu=$2
		shift 2
		;;
	--ipc)
		[ $# -ge 2 ] || usage
		case $2 in
		net | unix | shm) ipc=$2 ;;
		*) usage ;;
		esac
		shift 2
		;;
	--noise-at)
		[ $# -ge 2 ] && is_uint "$2" || usage
		noise_at=$2
		shift 2
		;;
	--rate)
		[ $# -ge 2 ] && is_uint "$2" && [ "$2" -ge 1 ] || usage
		rate=$2
		shift 2
		;;
	--threads)
		[ $# -ge 2 ] && is_uint "$2" && [ "$2" -ge 1 ] || usage
		threads=$2
		shift 2
		;;
	*)
		usage
		;;
	esac
done

if [ "$cpu" -ge "$nproc_val" ] || ! taskset -c "$cpu" true 2>/dev/null; then
	echo "error: invalid --cpu $cpu (available 0..$((nproc_val - 1)))" >&2
	exit 1
fi

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root" || exit 1

build_log=$(mktemp)
if ! bazel build //feed/... //tests/fixtures/gen:syscall-gen //market-data/... >"$build_log" 2>&1; then
	cat "$build_log" >&2
	rm -f "$build_log"
	echo "error: bazel build failed" >&2
	exit 1
fi
rm -f "$build_log"

bin=$root/bazel-bin
producer_bin=$bin/feed/feed-$ipc-producer
consumer_bin=$bin/market-data/md-$ipc-consumer
gen_bin=$bin/tests/fixtures/gen/syscall-gen
data_file=$root/market-data/updates__10k.txt

producer_pid=""
consumer_pid=""
noise_pid=""
sleep_pid=""
cleaned=0

cleanup() {
	[ "$cleaned" -eq 1 ] && return
	cleaned=1
	local p
	for p in "$sleep_pid" "$noise_pid" "$consumer_pid" "$producer_pid"; do
		[ -n "$p" ] && kill -TERM "$p" 2>/dev/null || true
	done
	sleep 0.1
	for p in "$sleep_pid" "$noise_pid" "$consumer_pid" "$producer_pid"; do
		[ -n "$p" ] && kill -KILL "$p" 2>/dev/null || true
	done
	wait 2>/dev/null || true
	[ "$ipc" = shm ] && rm -f /dev/shm/shm-object-name
	[ "$ipc" = unix ] && rm -f /tmp/producer_consumer.sock
}

on_int() {
	cleanup
	exit 130
}

on_term() {
	cleanup
	exit 143
}

trap cleanup EXIT
trap on_int INT
trap on_term TERM

[ "$ipc" = shm ] && rm -f /dev/shm/shm-object-name
[ "$ipc" = unix ] && rm -f /tmp/producer_consumer.sock

taskset -c "$cpu" "$producer_bin" --rate "$rate" --duration "$duration" --file "$data_file" --loop >/dev/null 2>&1 &
producer_pid=$!
taskset -pc "$cpu" "$producer_pid" >/dev/null 2>&1 || true

ready=0
if [ "$ipc" = unix ]; then
	for _ in $(seq 1 60); do
		if [ -S /tmp/producer_consumer.sock ]; then
			ready=1
			break
		fi
		sleep 0.05
	done
elif [ "$ipc" = shm ]; then
	for _ in $(seq 1 60); do
		if [ -e /dev/shm/shm-object-name ]; then
			ready=1
			break
		fi
		sleep 0.05
	done
else
	for _ in $(seq 1 60); do
		if grep -qE ':2EFA .* 0A ' /proc/net/tcp 2>/dev/null; then
			ready=1
			break
		fi
		sleep 0.05
	done
fi

if [ "$ready" -eq 0 ]; then
	echo "error: producer not ready within 3s ($ipc)" >&2
	exit 1
fi

if ! kill -0 "$producer_pid" 2>/dev/null; then
	echo "error: producer exited prematurely" >&2
	exit 1
fi

taskset -c "$cpu" "$consumer_bin" >/dev/null 2>&1 &
consumer_pid=$!
taskset -pc "$cpu" "$consumer_pid" >/dev/null 2>&1 || true

printf '{"scenario":"%s","consumer":%d,"producer":%d,"noise":null,"cpu":%d}\n' \
	"$scenario" "$consumer_pid" "$producer_pid" "$cpu"

if [ "$scenario" != calm ] && [ "$noise_at" -ge "$duration" ]; then
	echo "warning: --noise-at ($noise_at) >= --duration ($duration); running without noise" >&2
fi

if [ "$scenario" != calm ] && [ "$noise_at" -lt "$duration" ]; then
	if [ "$noise_at" -gt 0 ]; then
		sleep "$noise_at" &
		sleep_pid=$!
		wait "$sleep_pid" 2>/dev/null || true
		sleep_pid=""
	fi
	noise_dur=$((duration - noise_at))
	[ "$noise_dur" -lt 1 ] && noise_dur=1

	case $scenario in
	noisy-neighbor)
		comm="backup-job"
		"$gen_bin" --kind spin --comm "$comm" --pin "$cpu" --threads "$threads" --duration "$noise_dur" >/dev/null 2>&1 &
		;;
	io-storm)
		comm="log-shipper"
		"$gen_bin" --kind fsync --comm "$comm" --rate 500 --pin "$cpu" --duration "$noise_dur" >/dev/null 2>&1 &
		;;
	mem-pressure)
		comm="report-builder"
		"$gen_bin" --kind touch --comm "$comm" --rate 20000 --pin "$cpu" --duration "$noise_dur" >/dev/null 2>&1 &
		;;
	esac
	noise_pid=$!
	taskset -pc "$cpu" "$noise_pid" >/dev/null 2>&1 || true
	printf '{"event":"noise_started","noise":%d,"comm":"%s","cpu":%d}\n' \
		"$noise_pid" "$comm" "$cpu"
fi

rc=0
wait "$producer_pid" || rc=$?
wait "$consumer_pid" || rc=$?
if [ -n "$noise_pid" ]; then
	wait "$noise_pid" || true
fi
exit "$rc"
