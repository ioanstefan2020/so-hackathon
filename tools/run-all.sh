#!/bin/bash
# Run every workload x IPC combination through run.sh and collect
# results/<workload>-<ipc>-<role>.json.
#
# Usage: tools/run-all.sh [consumer|producer|both]   (default: both)
# Needs sudo (the observer loads eBPF programs); you are asked once.

set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"

roles=(consumer producer)
case ${1:-both} in
consumer | producer) roles=("$1") ;;
both) ;;
*)
	echo "Usage: $0 [consumer|producer|both]" >&2
	exit 1
	;;
esac

sudo -v
if [ "$(id -u)" -eq 0 ] && [ -n "${SUDO_USER:-}" ]; then
	sudo -u "$SUDO_USER" bash -lc "export PATH=\"\$HOME/.local/bin:\$PATH\"; cd '$root' && bazel build //..." >/dev/null
else
	bazel build //... >/dev/null
fi

for workload in market-data cpu-intensive io-intensive; do
	for ipc in shm unix net; do
		for role in "${roles[@]}"; do
			echo "== $workload $ipc $role"
			./run.sh "$workload" "$ipc" "$role" || echo "   FAILED (continuing)"
		done
	done
done

echo
wc -l results/*.json
