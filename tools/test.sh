#!/bin/bash
# Run tests.
#
#   tools/test.sh                      all unit tests (C via Bazel + Python), no root
#   tools/test.sh FILE...              only these test files (tests/c/*.c, tests/py/*.py)
#   tools/test.sh --integration [FILE...]
#                                      root-only tests in tests/integration/ (load BPF).
#                                      Run as: sudo tools/test.sh --integration ...
#
# Exit code: 0 if everything that ran passed.

set -uo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"

integration=0
if [ "${1:-}" = "--integration" ]; then
	integration=1
	shift
fi

status=0
c_targets=()
py_files=()
int_files=()

classify() {
	case $1 in
	tests/c/*.c)
		local name
		name=$(basename "$1" .c)
		c_targets+=("//tests/c:$name")
		;;
	tests/integration/*.py) int_files+=("$1") ;;
	tests/py/*.py | tests/*.py) py_files+=("$1") ;;
	*)
		echo "test.sh: don't know how to run '$1'" >&2
		status=1
		;;
	esac
}

for f in "$@"; do
	if [ ! -e "$f" ]; then
		echo "test.sh: no such file: $f" >&2
		status=1
		continue
	fi
	classify "$f"
done

run_c() {
	local targets=("$@")
	if [ ${#targets[@]} -eq 0 ]; then
		mapfile -t targets < <(bazel query 'tests(//tests/...)' 2>/dev/null)
	fi
	[ ${#targets[@]} -eq 0 ] && return 0
	echo "== C unit tests (${#targets[@]})"
	bazel test --test_output=errors "${targets[@]}" || status=1
}

run_py() {
	echo "== Python unit tests"
	if [ $# -eq 0 ]; then
		python3 -m unittest discover -s tests/py -t . -p 'test_*.py' || status=1
	else
		python3 -m unittest "$@" || status=1
	fi
}

if [ $integration -eq 1 ]; then
	if [ "$(id -u)" -ne 0 ]; then
		echo "Integration tests load BPF and need root. Run:" >&2
		echo "  sudo tools/test.sh --integration ${*}" >&2
		exit 1
	fi
	if [ ${#int_files[@]} -eq 0 ]; then
		mapfile -t int_files < <(ls tests/integration/test_*.py 2>/dev/null)
	fi
	if [ ${#int_files[@]} -eq 0 ]; then
		echo "no integration tests yet"
		exit 0
	fi
	# Build as the invoking user so bazel-out isn't owned by root.
	if [ -n "${SUDO_USER:-}" ]; then
		# sudo resets PATH (secure_path), so use the user's login shell
		# to find bazel (often in ~/.local/bin).
		sudo -u "$SUDO_USER" bash -lc "cd '$root' && bazel build //..." >/dev/null || exit 1
	fi
	echo "== Integration tests (${#int_files[@]})"
	python3 -m unittest "${int_files[@]}" || status=1
	exit $status
fi

if [ $# -eq 0 ]; then
	run_c
	run_py
else
	[ ${#c_targets[@]} -gt 0 ] && run_c "${c_targets[@]}"
	[ ${#py_files[@]} -gt 0 ] && run_py "${py_files[@]}"
	if [ ${#int_files[@]} -gt 0 ]; then
		echo "== skipped (need root): ${int_files[*]}"
		echo "   run: sudo tools/test.sh --integration ${int_files[*]}"
	fi
fi

[ $status -eq 0 ] && echo "test.sh: OK" || echo "test.sh: FAILED"
exit $status
