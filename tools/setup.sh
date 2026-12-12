#!/bin/bash
# One-time (and re-runnable) setup for a team member's machine.
#
#   tools/setup.sh [david|ioan]     set your name, install user-level tools,
#                                   check everything, build and run the tests
#
# Never uses sudo itself: if system packages are missing it prints the one
# command to run.

set -uo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"

ok() { printf '  \033[32m✓\033[0m %s\n' "$*"; }
bad() {
	printf '  \033[31m✗\033[0m %s\n' "$*"
	problems=$((problems + 1))
}
info() { printf '  · %s\n' "$*"; }
problems=0
missing_pkgs=()

echo "== Who are you?"
name=${1:-$(cat .team-member 2>/dev/null || true)}
while [ "$name" != david ] && [ "$name" != ioan ]; do
	read -r -p "  Your name (david/ioan): " name
	name=$(echo "$name" | tr '[:upper:]' '[:lower:]')
done
echo "$name" >.team-member
ok "you are $name (saved in .team-member, not committed)"

echo "== Git"
git config pull.rebase true
git config rebase.autoStash true
ok "pull.rebase + autoStash enabled for this repo"
if git remote get-url origin >/dev/null 2>&1; then
	ok "origin: $(git remote get-url origin)"
else
	bad "no 'origin' remote"
fi
git config user.name >/dev/null || bad "git user.name not set: git config --global user.name 'Your Name'"

echo "== System packages"
need() { # need <command> <apt-package> [path-hint]
	if command -v "$1" >/dev/null 2>&1 || [ -x "${3:-/nonexistent}" ]; then
		ok "$1"
	else
		bad "$1 missing"
		missing_pkgs+=("$2")
	fi
}
need clang clang
need llvm-strip llvm
need bpftool bpftool /usr/sbin/bpftool
need gcc build-essential
need make build-essential
need strace strace
need jq jq
need taskset util-linux
need clang-format clang-format
need perl perl
need python3 python3
if [ -f /usr/include/bpf/libbpf.h ]; then ok "libbpf-dev"; else
	bad "libbpf-dev missing (the observer can't compile)"
	missing_pkgs+=(libbpf-dev)
fi
if python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
	ok "python $(python3 -V | cut -d' ' -f2)"
else
	bad "python ≥ 3.10 needed"
fi
if [ -r /sys/kernel/btf/vmlinux ]; then ok "kernel BTF ($(uname -r))"; else bad "kernel has no BTF (/sys/kernel/btf/vmlinux)"; fi

echo "== Bazel (user-level, no sudo)"
mkdir -p "$HOME/.local/bin"
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *)
	export PATH="$HOME/.local/bin:$PATH"
	info "add to your shell rc: export PATH=\"\$HOME/.local/bin:\$PATH\""
	;;
esac
if ! command -v bazel >/dev/null 2>&1; then
	arch=$(dpkg --print-architecture 2>/dev/null || echo amd64)
	info "installing Bazelisk to ~/.local/bin/bazel"
	if curl -fsSL -o "$HOME/.local/bin/bazel" \
		"https://github.com/bazelbuild/bazelisk/releases/latest/download/bazelisk-linux-$arch"; then
		chmod +x "$HOME/.local/bin/bazel"
	else
		bad "could not download Bazelisk"
	fi
fi
if bazel version >/dev/null 2>&1; then ok "bazel $(cat .bazelversion)"; else bad "bazel doesn't run"; fi

echo "== Claude Code"
if command -v claude >/dev/null 2>&1; then
	ok "claude $(claude --version 2>/dev/null | head -1)"
	if claude plugin install c-review@trailofbits --scope project >/dev/null 2>&1; then
		ok "c-review plugin (Trail of Bits)"
	else
		info "c-review plugin: accept the Trail of Bits marketplace when Claude Code asks"
	fi
	[ -d .claude/skills ] && info "project skills: $(ls .claude/skills | tr '\n' ' ')"
else
	info "claude not found: install Claude Code, or use any agent that reads AGENTS.md"
fi

echo "== Build"
if [ -f /usr/include/bpf/libbpf.h ]; then
	if bazel build //... >/tmp/setup-build.log 2>&1; then ok "bazel build //..."; else
		bad "build failed: see /tmp/setup-build.log"
	fi
else
	if bazel build -- //... -//observer/... -//example/... >/tmp/setup-build.log 2>&1; then
		ok "built everything except observer/example (needs libbpf-dev)"
	else
		bad "build failed: see /tmp/setup-build.log"
	fi
fi

echo "== Tests"
if tools/test.sh >/tmp/setup-test.log 2>&1; then ok "unit tests pass"; else
	bad "unit tests fail: see /tmp/setup-test.log"
fi

echo
if [ ${#missing_pkgs[@]} -gt 0 ]; then
	pkgs=$(printf '%s\n' "${missing_pkgs[@]}" | sort -u | tr '\n' ' ')
	echo "Install the missing system packages (in Claude Code: prefix with !):"
	echo "  sudo apt update && sudo apt install -y $pkgs"
	echo
fi
if [ $problems -eq 0 ]; then
	echo "All set, $name. Next: tools/agent-sync.sh next"
else
	echo "$problems problem(s) above. Fix them and re-run tools/setup.sh"
fi
exit $((problems > 0))
