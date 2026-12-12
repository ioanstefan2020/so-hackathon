#!/bin/bash
# Build the submission archive from the committed tree (git archive) with
# exactly what was asked for:
#   1. the code (and what it needs to build and run),
#   2. the report (REPORT.md + its images),
#   3. the results (artifacts/results/, kept apart from run.sh's results/),
#   4. the script that compiles and runs it (build_and_run.sh).
# Tests, dev tooling and team notes stay in git only.
#
# Usage: tools/package.sh [OUT]   (default: dist/25_Ioan_David.zip)
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"
out=${1:-dist/25_Ioan_David.zip}

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
	echo "package.sh: uncommitted changes; commit them first (the archive is built from HEAD):" >&2
	git status --short --untracked-files=no >&2
	exit 1
fi

for need in REPORT.md build_and_run.sh run.sh artifacts/results; do
	if ! git ls-files --error-unmatch "$need" >/dev/null 2>&1 &&
		[ -z "$(git ls-files "$need")" ]; then
		echo "package.sh: $need is not committed" >&2
		exit 1
	fi
done

mkdir -p "$(dirname "$out")"
case $out in
*.zip) fmt=zip ;;
*.tar.gz | *.tgz) fmt=tar.gz ;;
*)
	echo "package.sh: OUT must end in .zip or .tar.gz" >&2
	exit 1
	;;
esac
include=(
	# 1. code
	README.md MODULE.bazel MODULE.bazel.lock .bazelversion run.sh example
	observer feed pitwall market-data cpu-intensive io-intensive
	tests/fixtures/gen                         # syscall-gen: the scenario's CPU hog
	tests/fixtures/samples/noisy-neighbor.jsonl # recording for the offline demo
	tools/collect-results.sh tools/run-feed.sh tools/scenario.sh
	tools/summarize_results.py tools/plot_results.py tools/demo.sh
	tools/measure_overhead.py
	# 2. report
	REPORT.md docs/img
	# 3. results
	artifacts
	# 4. compile-and-run script
	build_and_run.sh
)
git archive --format="$fmt" --prefix=25_Ioan_David/ -o "$out" HEAD -- "${include[@]}"
if [ "$fmt" = zip ]; then
	n=$(unzip -Z1 "$out" | grep -vc '/$')
else
	n=$(tar -tzf "$out" | grep -vc '/$')
fi
echo "$out: $(du -h "$out" | cut -f1), $n files, commit $(git rev-parse --short HEAD)"
