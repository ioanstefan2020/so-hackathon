#!/bin/bash
# Collect every result file again with the current observer, in one go.
#
#   1. the 18 given runs (3 workloads x 3 IPCs x consumer/producer) via run.sh,
#      which launches the observed program under the observer, so even
#      market-data (done in tens of ms) is captured;
#   2. the 6 paced feed runs via tools/run-feed.sh (socket consumers with
#      per-message latency);
#   3. one recorded noisy-neighbor scenario: calm feed, then backup-job
#      (nice -20) on the consumer's CPU, Pitwall watching with --auto-fix.
#      Observer lines go to results/scenarios/noisy-neighbor-observer.json,
#      Pitwall's own output to results/scenarios/noisy-neighbor-pitwall.txt.
#
# Usage: sudo tools/collect-results.sh [--dry-run] [--only given|feed|scenario]
# Takes about 8 minutes. --dry-run prints the plan and needs no root.
set -euo pipefail

usage() {
	echo "Usage: sudo $0 [--dry-run] [--only given|feed|scenario]" >&2
	exit 1
}

dry=0
only=all
while [ $# -gt 0 ]; do
	case $1 in
	--dry-run) dry=1 ;;
	--only)
		[ $# -ge 2 ] || usage
		only=$2
		shift
		case $only in given | feed | scenario) ;; *) usage ;; esac
		;;
	*) usage ;;
	esac
	shift
done

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"

# Scenario timing: the baseline needs 30 one-second samples before Pitwall
# speaks, so the noise starts at 40 s; the fix and its 10 s check follow.
sc_duration=80
sc_noise_at=40
sc_obs_seconds=72
sc_out=results/scenarios/noisy-neighbor-observer.json
sc_pitwall=results/scenarios/noisy-neighbor-pitwall.txt

run() {
	echo "+ $*"
	[ "$dry" -eq 1 ] || "$@"
}

if [ "$dry" -eq 0 ] && [ "$(id -u)" -ne 0 ]; then
	echo "collect-results.sh needs root to load eBPF. Run: sudo $0" >&2
	exit 1
fi

as_user=()
[ "$(id -u)" -eq 0 ] && [ -n "${SUDO_USER:-}" ] && as_user=(sudo -u "$SUDO_USER")

if [ "$dry" -eq 0 ]; then
	echo "== build"
	if [ ${#as_user[@]} -gt 0 ]; then
		"${as_user[@]}" bash -lc "export PATH=\"\$HOME/.local/bin:\$PATH\"; cd '$root' && bazel build //..." >/dev/null
	else
		bazel build //... >/dev/null
	fi
fi

if [ "$only" = all ] || [ "$only" = given ]; then
	echo "== given workloads (run.sh, launch mode)"
	for workload in market-data cpu-intensive io-intensive; do
		for ipc in shm unix net; do
			for role in consumer producer; do
				run ./run.sh "$workload" "$ipc" "$role" || echo "   FAILED: $workload $ipc $role (continuing)"
			done
		done
	done
fi

if [ "$only" = all ] || [ "$only" = feed ]; then
	echo "== paced feed (1000 msg/s, 6 s)"
	for ipc in shm unix net; do
		for role in consumer producer; do
			run tools/run-feed.sh "$ipc" "$role" 6 1000 || echo "   FAILED: feed $ipc $role (continuing)"
		done
	done
fi

scenario() {
	local tmp sc_pid info consumer producer cpu other line npid tid
	tmp=$(mktemp -d)
	"${as_user[@]}" mkdir -p results/scenarios
	# A login shell as the calling user: scenario.sh runs bazel, which lives
	# in ~/.local/bin, outside sudo's PATH.
	"${as_user[@]}" bash -lc 'cd "$1" && shift && exec "$@"' scenario "$root" \
		tools/scenario.sh noisy-neighbor --duration "$sc_duration" \
		--noise-at "$sc_noise_at" --threads 1 --ipc net >"$tmp/sc.out" 2>"$tmp/sc.err" &
	sc_pid=$!

	for _ in $(seq 1 600); do
		[ -s "$tmp/sc.out" ] && break
		sleep 0.1
	done
	info=$(head -n 1 "$tmp/sc.out")
	[ -n "$info" ] || {
		echo "scenario.sh printed nothing; its errors:" >&2
		sed 's/^/     /' "$tmp/sc.err" >&2
		kill "$sc_pid" 2>/dev/null
		rm -rf "$tmp"
		return 1
	}
	read -r consumer producer cpu < <(python3 -c 'import json,sys; d=json.loads(sys.argv[1]); print(d["consumer"], d["producer"], d["cpu"])' "$info")
	# Kernel 7.0 (EEVDF): keep the producer off the contended CPU, so the
	# delay we measure is the consumer's (same setup as the live demo).
	other=0
	[ "$cpu" -eq 0 ] && other=1
	taskset -a -p -c "$other" "$producer" >/dev/null
	# Keep this script and everything it starts from now on (noise watcher,
	# observer, Pitwall) off the consumer's CPU, so only backup-job competes.
	taskset -p -c "$(seq 0 $(($(nproc) - 1)) | grep -vx "$cpu" | paste -sd,)" $$ >/dev/null
	echo "   consumer $consumer on CPU $cpu, producer moved to CPU $other, noise at ${sc_noise_at}s"

	# When backup-job starts, raise it to nice -20 (a plain hog barely hurts
	# a mostly-sleeping consumer on EEVDF; see COMPONENTS.md, observer limits).
	(
		for _ in $(seq 1 $((sc_noise_at * 10 + 100))); do
			line=$(sed -n 2p "$tmp/sc.out")
			[ -n "$line" ] && break
			sleep 0.1
		done
		npid=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1] or "{}").get("noise") or "")' "$line" 2>/dev/null || true)
		if [ -n "$npid" ]; then
			for tid in /proc/"$npid"/task/*; do
				renice -n -20 -p "${tid##*/}" >/dev/null 2>&1 || true
			done
			echo "   backup-job (pid $npid) started at nice -20"
		fi
	) &

	bazel-bin/observer/observer -i 1000 -d "$sc_obs_seconds" --msg-layout net "$consumer" |
		tee "$sc_out" |
		NO_COLOR=1 python3 -m pitwall watch --stdin --auto-fix --audience ops >"$sc_pitwall" 2>&1 || true
	wait 2>/dev/null || true
	rm -rf "$tmp"
	echo "   $sc_out: $(wc -l <"$sc_out") lines; Pitwall said:"
	grep -E "behind|Applying|Fixed|wait" "$sc_pitwall" | sed 's/^/     /' || true
}

if [ "$only" = all ] || [ "$only" = scenario ]; then
	echo "== noisy-neighbor scenario (${sc_duration} s, Pitwall --auto-fix)"
	echo "+ tools/scenario.sh noisy-neighbor --noise-at $sc_noise_at -> $sc_out, $sc_pitwall"
	[ "$dry" -eq 1 ] || scenario || echo "   FAILED: scenario (continuing)"
fi

if [ "$dry" -eq 0 ] && [ -n "${SUDO_USER:-}" ]; then
	chown -R "$SUDO_USER:$(id -gn "$SUDO_USER")" results 2>/dev/null || true
fi

echo
echo "== done. Next (no root):"
echo "   python3 tools/summarize_results.py results/*.json"
echo "   python3 tools/plot_results.py results/*.json results/scenarios/*.json -o docs/img/"
[ "$dry" -eq 1 ] || wc -l results/*.json results/scenarios/*.json | tail -n +1
