#!/bin/bash
# Style checks for our C code: Linux kernel style via checkpatch.pl and
# the repo's .clang-format.
#
# Usage: tools/lint.sh [--fix] [FILE_OR_DIR...]
#   default targets: observer/
#   --fix: rewrite files with clang-format before checking

set -uo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"

fix=0
if [ "${1:-}" = "--fix" ]; then
	fix=1
	shift
fi

targets=("$@")
[ ${#targets[@]} -eq 0 ] && targets=(observer)

mapfile -t files < <(find "${targets[@]}" -type f \( -name '*.c' -o -name '*.h' \) \
	! -name vmlinux.h ! -name '*.skel.h' | sort)
if [ ${#files[@]} -eq 0 ]; then
	echo "lint: no C files under: ${targets[*]}" >&2
	exit 1
fi

status=0

if [ $fix -eq 1 ]; then
	clang-format -i --style=file "${files[@]}"
fi

echo "== clang-format"
if ! clang-format --dry-run --Werror --style=file "${files[@]}"; then
	echo "clang-format: run 'tools/lint.sh --fix ${targets[*]}' to fix" >&2
	status=1
fi

checkpatch_bin=${CHECKPATCH:-}
if [ -z "$checkpatch_bin" ] && [ -x tools/checkpatch/checkpatch.pl ]; then
	checkpatch_bin=tools/checkpatch/checkpatch.pl
elif [ -z "$checkpatch_bin" ] && command -v checkpatch.pl >/dev/null 2>&1; then
	checkpatch_bin=$(command -v checkpatch.pl)
fi

if [ -z "$checkpatch_bin" ]; then
	echo "== checkpatch (skipped: checkpatch.pl not installed; set CHECKPATCH=... to enable)"
else
	# VOLATILE: libbpf requires 'const volatile' globals and signal handlers
	# need 'volatile sig_atomic_t', so this warning is always a false positive.
	# SPLIT_STRING in tests/: expected JSON is split across lines on purpose,
	# to keep it readable.
	echo "== checkpatch"
	code=() tests=()
	for f in "${files[@]}"; do
		case $f in tests/*) tests+=("$f") ;; *) code+=("$f") ;; esac
	done
	checkpatch() {
		"$checkpatch_bin" --no-tree --terse --show-types "$@"
	}
	if [ ${#code[@]} -gt 0 ] &&
		! checkpatch --ignore VOLATILE,FILE_PATH_CHANGES -f "${code[@]}"; then
		status=1
	fi
	if [ ${#tests[@]} -gt 0 ] &&
		! checkpatch --ignore VOLATILE,FILE_PATH_CHANGES,SPLIT_STRING -f "${tests[@]}"; then
		status=1
	fi
fi

[ $status -eq 0 ] && echo "lint: OK (${#files[@]} files)"
exit $status
