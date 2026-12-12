#!/bin/bash
# Compile and run the eBPF Market Data Observer + Pitwall without overwriting
# the preserved artefacts in results/ or submitted-results/.
#
# Usage:
#   ./compile-and-run.sh            # build + unit tests + fixture demo (or live observer if root)
#   sudo ./compile-and-run.sh       # build + unit tests + live observer run into run-output/
#   sudo ./compile-and-run.sh --demo  # build + live Pitwall noisy-neighbor auto demo

set -euo pipefail

root=$(cd "$(dirname "$0")" && pwd)
cd "$root"

mode="default"
for arg in "$@"; do
	case $arg in
	--demo) mode="demo" ;;
	-h | --help)
		cat <<'EOF'
Usage: ./compile-and-run.sh [--demo]
  Compiles all Bazel targets, runs unit tests, and executes the observer
  writing fresh output to run-output/ (leaving results/ and submitted-results/ intact).
  Run with sudo for live eBPF kernel attachment; --demo runs the full Pitwall auto demo.
EOF
		exit 0
		;;
	*)
		echo "Unknown option: $arg (use --help)" >&2
		exit 1
		;;
	esac
done

echo "== 1. Building all Bazel targets (observer, workloads, feed, syscall-gen)"
if [ "$(id -u)" -eq 0 ] && [ -n "${SUDO_USER:-}" ]; then
	sudo -u "$SUDO_USER" bash -lc "export PATH=\"\$HOME/.local/bin:\$PATH\"; cd '$root' && bazel build //..."
else
	bazel build //...
fi

if [ "$mode" = "demo" ]; then
	echo "== 2. Running live Pitwall demo (--auto)"
	exec "$root/tools/demo.sh" --auto
fi

echo "== 2. Running unit tests (C + Python, no root)"
if [ "$(id -u)" -eq 0 ] && [ -n "${SUDO_USER:-}" ]; then
	sudo -u "$SUDO_USER" bash -lc "export PATH=\"\$HOME/.local/bin:\$PATH\"; cd '$root' && tools/test.sh"
else
	"$root/tools/test.sh"
fi

echo "== 3. Running observer / Pitwall pipeline (writing to run-output/, preserving submitted-results/)"
out_dir="$root/run-output"
mkdir -p "$out_dir"

if [ "$(id -u)" -eq 0 ]; then
	out_file="$out_dir/feed-net-consumer-live.json"
	as_user=()
	[ -n "${SUDO_USER:-}" ] && as_user=(sudo -u "$SUDO_USER")

	echo "   Starting paced feed-net-producer (5s, 1000 msg/s) + unmodified md-net-consumer..."
	"${as_user[@]}" "$root/bazel-bin/feed/feed-net-producer" \
		--rate 1000 --duration 5 --file "$root/market-data/updates__10k.txt" --loop \
		>/dev/null 2>&1 &
	prod_pid=$!
	trap 'kill "$prod_pid" 2>/dev/null || true; wait "$prod_pid" 2>/dev/null || true' EXIT

	for _ in $(seq 1 60); do
		grep -qE ':2EFA .* 0A ' /proc/net/tcp 2>/dev/null && break
		sleep 0.05
	done

	"$root/bazel-bin/observer/observer" --msg-layout net -o "$out_file" -- \
		"$root/bazel-bin/market-data/md-net-consumer" >/dev/null
	wait "$prod_pid" || true
	trap - EXIT

	if [ -n "${SUDO_USER:-}" ]; then
		chown -R "$SUDO_USER:$(id -gn "$SUDO_USER")" "$out_dir" 2>/dev/null || true
	fi

	echo "   Live observer trace written to: $out_file ($(wc -l <"$out_file") lines)"
	echo "   Sample summary:"
	python3 "$root/tools/summarize_results.py" "$out_file"
	echo "   Pitwall offline diagnosis on live trace:"
	python3 -m pitwall diagnose "$out_file"
	echo
	echo "Tip: run 'sudo ./compile-and-run.sh --demo' for the full live noisy-neighbor + auto-fix demo."
else
	echo "   Not running as root; running offline Pitwall fixture demo (no eBPF load needed)."
	"$root/tools/demo.sh" --fixtures --auto --pace 0.01
	echo
	echo "Tip: run 'sudo ./compile-and-run.sh' to attach the live eBPF observer into run-output/."
fi
