#!/bin/bash
# Team workflow: keep main in sync and move tasks through their life cycle.
# Both humans and agents use this; agents call it at the start and end of
# every task (see the task-workflow skill).
#
#   tools/agent-sync.sh pull [--session-start]   get the latest main (autostash)
#   tools/agent-sync.sh save "message"            commit everything, rebase, push
#   tools/agent-sync.sh status                    task board
#   tools/agent-sync.sh next                      your next ready task
#   tools/agent-sync.sh start ID [--force]        claim a task (checks dependencies)
#   tools/agent-sync.sh lock-tests ID             commit the task's tests before coding
#   tools/agent-sync.sh finish ID [--integration-passed]
#                                                 verify and mark done
#   tools/agent-sync.sh note "text"               add a line to docs/NOTES.md
#   tools/agent-sync.sh whoami
#
# Never force-pushes. On a rebase conflict it stops, restores the previous
# state and tells you what to resolve.

set -uo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"
tasks="python3 tools/tasks.py"

say() { printf '%s\n' "$*" >&2; }
die() {
	say "agent-sync: $*"
	exit 1
}

me() { $tasks whoami 2>/dev/null || echo "unknown"; }

# Rebase local commits on origin/main. Returns 2 on conflict (state restored).
do_pull() {
	git fetch -q origin 2>/dev/null || {
		say "agent-sync: cannot reach origin (offline?) - working locally"
		return 0
	}
	if ! git rebase -q --autostash origin/main 2>/dev/null; then
		local conflicted
		conflicted=$(git diff --name-only --diff-filter=U 2>/dev/null)
		git rebase --abort 2>/dev/null
		say "agent-sync: rebase conflict with origin/main in:"
		say "${conflicted:-  (unknown files)}"
		say "Nothing was lost; your work is as it was. Resolve by hand:"
		say "  git pull --rebase   # fix the files, then: git add <files>; git rebase --continue"
		return 2
	fi
	return 0
}

do_push() {
	local try
	for try in 1 2 3; do
		if git push -q origin HEAD:main 2>/dev/null; then
			return 0
		fi
		say "agent-sync: push rejected (someone pushed first) - rebasing, try $try/3"
		do_pull || return $?
	done
	die "push failed 3 times; run 'git status' and 'git push' by hand"
}

do_save() {
	local msg=$1
	git add -A
	if ! git diff --cached --quiet; then
		git commit -q -m "$msg" || die "commit failed"
	fi
	do_pull || exit $?
	do_push
	say "agent-sync: saved and pushed ($(git rev-parse --short HEAD)): $msg"
}

session_start() {
	# Called by the SessionStart hook: never fail, keep output short (it is
	# added to the agent's context). --format gemini|antigravity wraps it
	# in the JSON those tools' hooks expect.
	if [ "${1:-}" = gemini ]; then
		session_start_text | python3 -c 'import json,sys; print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": sys.stdin.read()}}))'
		exit 0
	fi
	if [ "${1:-}" = antigravity ]; then
		session_start_text | python3 -c 'import json,sys; print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": sys.stdin.read()}}]}))'
		exit 0
	fi
	session_start_text
	exit 0
}

session_start_text() {
	do_pull >/dev/null 2>&1 || true
	local who mine next handoff
	who=$(me)
	echo "[agent-sync] main synced at $(git rev-parse --short HEAD). You are: $who."
	if [ "$who" != unknown ]; then
		mine=$($tasks list --owner "$who" 2>/dev/null | grep '^ ▶ ' | sed 's/^ *//' | tr '\n' ';')
		next=$($tasks next --owner "$who" 2>/dev/null)
		[ -n "$mine" ] && echo "[agent-sync] in progress: $mine"
		[ -n "$next" ] && echo "[agent-sync] next ready task: $next (tasks/$next.md)"
		handoff=$(ls -t handoffs/*.md 2>/dev/null | grep -v README | head -1)
		[ -n "$handoff" ] && echo "[agent-sync] latest handoff: $handoff"
	else
		echo "[agent-sync] run tools/setup.sh first (sets your name)."
	fi
}

cmd_start() {
	local id=$1 force=${2:-}
	$tasks get "$id" id >/dev/null || exit 1
	do_pull || exit $?
	local owner status
	owner=$($tasks get "$id" owner)
	status=$($tasks get "$id" status)
	[ "$status" = done ] && die "$id is already done"
	if [ "$owner" != "$(me)" ]; then
		say "agent-sync: warning: $id belongs to $owner, you are $(me)"
	fi
	if ! $tasks check-deps "$id" >/dev/null; then
		say "agent-sync: $id waits for:"
		$tasks check-deps "$id" >&2
		[ "$force" = --force ] || die "finish those first, or use --force if you only need their contracts"
	fi
	$tasks set "$id" status in-progress
	$tasks progress "$id" "started"
	do_save "chore($id): start"
	echo "Started $id. Next: write the tests listed in tasks/$id.md, then: tools/agent-sync.sh lock-tests $id"
}

cmd_lock_tests() {
	local id=$1
	mapfile -t files < <($tasks tests "$id")
	if [ ${#files[@]} -eq 0 ]; then
		$tasks set "$id" tests_locked '"none"'
		do_save "chore($id): no tests for this task"
		return 0
	fi
	local f missing=0 unit=()
	for f in "${files[@]}"; do
		if [ ! -e "$f" ]; then
			say "missing test file: $f"
			missing=1
		fi
		case $f in tests/integration/*) ;; *) unit+=("$f") ;; esac
	done
	[ $missing -eq 0 ] || die "write every test listed in tasks/$id.md first"

	if [ ${#unit[@]} -gt 0 ]; then
		say "agent-sync: running the new tests - they should FAIL now (nothing implemented yet)"
		if tools/test.sh "${unit[@]}" >/dev/null 2>&1; then
			say "agent-sync: WARNING: all new unit tests already pass. Make sure they test the"
			say "  new behaviour (a test that can't fail proves nothing). Locking anyway."
		else
			say "agent-sync: good - tests fail before implementation (red)."
		fi
	fi
	git add "${files[@]}" tests/c/BUILD.bazel tests/helpers.py 2>/dev/null
	git add tests/fixtures 2>/dev/null
	git commit -q -m "test($id): lock tests before implementation" || die "nothing to commit - are the tests already committed?"
	local sha
	sha=$(git rev-parse --short HEAD)
	$tasks set "$id" tests_locked "$sha"
	$tasks progress "$id" "tests locked at $sha"
	do_save "chore($id): tests locked at $sha"
	echo "Locked. Now implement until 'tools/test.sh ${files[*]}' passes, then: tools/agent-sync.sh finish $id"
}

cmd_finish() {
	local id=$1 flag=${2:-}
	local locked status=0
	locked=$($tasks get "$id" tests_locked)
	mapfile -t files < <($tasks tests "$id")

	if [ ${#files[@]} -gt 0 ]; then
		[ -n "$locked" ] && [ "$locked" != '""' ] || die "tests not locked: run lock-tests $id first"
		# 1. locked tests unchanged, or the change is explained
		local changed
		changed=$(git diff --name-only "$locked" -- "${files[@]}" 2>/dev/null)
		if [ -n "$changed" ] && ! $tasks test-note "$id"; then
			say "agent-sync: locked tests changed since $locked:"
			say "$changed"
			die "explain why under '## Test changes' in tasks/$id.md (tests may only change if they were wrong)"
		fi
		# 2. the task's tests pass
		local unit=() integ=() f
		for f in "${files[@]}"; do
			case $f in tests/integration/*) integ+=("$f") ;; *) unit+=("$f") ;; esac
		done
		if [ ${#unit[@]} -gt 0 ]; then
			tools/test.sh "${unit[@]}" || die "task tests fail"
		fi
		if [ ${#integ[@]} -gt 0 ]; then
			if sudo -n true 2>/dev/null; then
				sudo -n tools/test.sh --integration "${integ[@]}" || die "integration tests fail"
			elif [ "$flag" != --integration-passed ]; then
				say "agent-sync: this task has root-only tests. Ask the human to run:"
				say "  ! sudo tools/test.sh --integration ${integ[*]}"
				die "then re-run: tools/agent-sync.sh finish $id --integration-passed"
			fi
		fi
	fi
	# 3. nothing else broke (the full unit suite, minus the tests of other
	# in-progress tasks: those may be locked and red on purpose)
	local skip all=()
	skip=$($tasks wip-tests "$id")
	while read -r f; do
		grep -qxF "$f" <<<"$skip" || all+=("$f")
	done < <(ls tests/c/test_*.c tests/py/test_*.py 2>/dev/null)
	[ -n "$skip" ] && say "agent-sync: full suite skips other in-progress tasks' tests: $(echo $skip)"
	# Run it as if this task were already done: the board check
	# (test_task_cards) must see that finishing it unblocks its dependants.
	if [ ${#all[@]} -gt 0 ]; then
		local prev_status
		prev_status=$($tasks get "$id" status)
		$tasks set "$id" status done
		tools/test.sh "${all[@]}" >/dev/null 2>&1 || {
			tools/test.sh "${all[@]}" 2>&1 | tail -20 >&2
			$tasks set "$id" status "$prev_status"
			die "the full unit suite fails - fix before finishing"
		}
		$tasks set "$id" status "$prev_status"
	fi
	# 4. style on changed C files
	local base cfiles
	base=$( [ -n "$locked" ] && [ "$locked" != none ] && [ "$locked" != '""' ] && echo "$locked" || echo HEAD~1)
	mapfile -t cfiles < <({ git diff --name-only "$base" -- '*.c' '*.h'; git ls-files --others --exclude-standard -- '*.c' '*.h'; } | sort -u | grep -v -E '^(market-data|cpu-intensive|io-intensive)/' | while read -r f; do [ -e "$f" ] && echo "$f"; done)
	if [ ${#cfiles[@]} -gt 0 ]; then
		tools/lint.sh "${cfiles[@]}" || die "lint fails - run tools/lint.sh --fix ${cfiles[*]}"
	fi
	# 5. the given workloads stay untouched
	if git diff --name-only "$base" -- market-data cpu-intensive io-intensive | grep -q .; then
		die "the given workloads were modified - that breaks the assignment rules"
	fi
	# 6. documentation reminder
	if git diff --quiet "$base" -- docs/COMPONENTS.md; then
		say "agent-sync: reminder: docs/COMPONENTS.md was not updated for $id"
	fi
	$tasks set "$id" status done
	$tasks progress "$id" "done"
	do_save "feat($id): done - $($tasks get "$id" title)"
	echo "Finished $id. Next ready: $($tasks next 2>/dev/null || echo 'nothing - check tools/agent-sync.sh status')"
	return $status
}

cmd_note() {
	local text=$1
	printf -- '- %s (%s): %s\n' "$(date '+%Y-%m-%d %H:%M')" "$(me)" "$text" >>docs/NOTES.md
	do_save "docs: note from $(me)"
}

cmd=${1:-}
shift || true
case $cmd in
pull)
	if [ "${1:-}" = --session-start ]; then
		[ "${2:-}" = --format ] && session_start "${3:-}"
		session_start
	fi
	do_pull
	;;
save) do_save "${1:?message required}" ;;
status) $tasks list ;;
next) $tasks next ;;
whoami) me ;;
start) cmd_start "${1:?task id required}" "${2:-}" ;;
lock-tests) cmd_lock_tests "${1:?task id required}" ;;
finish) cmd_finish "${1:?task id required}" "${2:-}" ;;
note) cmd_note "${1:?text required}" ;;
*)
	sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'
	exit 1
	;;
esac
