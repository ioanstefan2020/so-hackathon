#!/bin/bash
# One-command Pitwall demo runner (task I5.3).
#
# Usage:
#   sudo tools/demo.sh [--auto] [--push [TOPIC]] [--web PORT]
#   tools/demo.sh --dry-run
#   tools/demo.sh --fixtures [--auto]

set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"

need_build=1
for arg in "$@"; do
	case $arg in
	--dry-run | --fixtures | -h | --help)
		need_build=0
		;;
	esac
done

if [ "$need_build" -eq 1 ]; then
	# Validate CLI flags before invoking Bazel so bad flags fail fast.
	python3 -m pitwall demo --dry-run "$@" >/dev/null
	build_cmd="cd '$root' && bazel build //observer //feed/... //market-data/... //tests/fixtures/gen:syscall-gen"
	if [ "$(id -u)" -eq 0 ] && [ -n "${SUDO_USER:-}" ]; then
		sudo -u "$SUDO_USER" bash -lc "$build_cmd" >/dev/null
	else
		bazel build //observer //feed/... //market-data/... //tests/fixtures/gen:syscall-gen >/dev/null
	fi
fi

exec python3 -m pitwall demo "$@"
