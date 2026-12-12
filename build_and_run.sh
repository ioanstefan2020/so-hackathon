#!/bin/bash
# Compile and run everything: the eBPF observer, the workloads, the tests,
# a fresh collection of results, and the Pitwall demo.
#
# Usage: ./build_and_run.sh [--no-root] [--integration]
#   --no-root      build, unit tests and the offline Pitwall demo only
#                  (no eBPF loaded, nothing collected)
#   --integration  also run the root integration tests (tests/integration)
#
# Output goes to results/ (as run.sh does): results/*.json, results/scenarios/,
# results/summary.md and results/img/*.svg. The results we submitted are in
# artifacts/ and are never written by this script.
set -euo pipefail

root=$(cd "$(dirname "$0")" && pwd)
cd "$root"

use_root=1
integration=0
for arg in "$@"; do
	case $arg in
	--no-root) use_root=0 ;;
	--integration) integration=1 ;;
	-h | --help)
		sed -n 2,12p "$0" | sed 's/^# \{0,1\}//'
		exit 0
		;;
	*)
		echo "Usage: $0 [--no-root] [--integration]" >&2
		exit 1
		;;
	esac
done

step() { printf '\n== %s\n' "$*"; }

step "1/6 check tools"
export PATH="$HOME/.local/bin:$PATH"
missing=()
for tool in bazel clang bpftool python3; do
	command -v "$tool" >/dev/null 2>&1 || missing+=("$tool")
done
[ -e /sys/kernel/btf/vmlinux ] || missing+=("kernel BTF (/sys/kernel/btf/vmlinux)")
if [ ${#missing[@]} -gt 0 ]; then
	echo "missing: ${missing[*]}" >&2
	echo "Install: sudo apt install -y build-essential clang llvm libbpf-dev bpftool;" >&2
	echo "Bazel: install Bazelisk as /usr/local/bin/bazel (it fetches the version in .bazelversion)." >&2
	exit 1
fi
echo "bazel, clang, bpftool, python3 and kernel BTF: ok ($(uname -r))"

step "2/6 build (bazel build //...)"
bazel build //...

if [ -x tools/test.sh ]; then
	step "3/6 unit tests (no root)"
	tools/test.sh
else
	step "3/6 unit tests: not in this package (they are in our git repository)"
fi

if [ "$use_root" -eq 1 ]; then
	echo
	echo "The next steps load eBPF programs and need sudo."
	sudo -v

	if [ "$integration" -eq 1 ] && [ -x tools/test.sh ]; then
		step "integration tests (root)"
		sudo tools/test.sh --integration
	fi

	step "4/6 collect results into results/ (about 8 minutes)"
	sudo tools/collect-results.sh

	step "5/6 summary table and plots"
	python3 tools/summarize_results.py results/*.json >results/summary.md
	mkdir -p results/img
	python3 tools/plot_results.py results/*.json results/scenarios/*.json -o results/img
	echo "results/summary.md, results/img/*.svg"
else
	step "4/6 and 5/6 skipped (--no-root): no eBPF, no new results"
fi

step "6/6 Pitwall demo, offline replay (no root)"
tools/demo.sh --fixtures --auto --no-web --no-push --pace 0.01

echo
echo "Done. Fresh output: results/. Submitted results: artifacts/ (unchanged)."
echo "Live demo with the real observer: sudo tools/demo.sh --auto --no-push"
