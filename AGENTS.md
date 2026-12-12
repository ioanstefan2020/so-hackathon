# AGENTS.md: how to work in this repo (for every AI agent and human)

We're 2 people (David, Ioan), each with their own coding agents, building **Pitwall** in about 24 hours:
an eBPF observer (graded assignment) plus a product that explains and fixes trading-system slowdowns in plain language.

- **What and why:** [docs/PLAN.md](docs/PLAN.md)
- **Formats between parts:** [docs/CONTRACTS.md](docs/CONTRACTS.md)
- **What each built part does, how to run it, inputs and outputs:** [docs/COMPONENTS.md](docs/COMPONENTS.md). Read this instead of other people's code.
- **Tasks:** [tasks/](tasks), one card each, with owner, dependencies, tests and status
- **Notes, ideas, questions between us:** [docs/NOTES.md](docs/NOTES.md)

## The loop (details in the `task-workflow` skill)

```bash
tools/agent-sync.sh next                 # what's ready for me
tools/agent-sync.sh start <ID>           # claim it (pulls, checks deps, pushes)
# write the tests from the card first (test-first skill)
tools/agent-sync.sh lock-tests <ID>      # tests committed before any implementation
# implement until: tools/test.sh <test files>
tools/agent-sync.sh save "wip(<ID>): …"  # checkpoint: commit + rebase + push to main
# update docs/COMPONENTS.md for what you built
tools/agent-sync.sh finish <ID>          # verifies everything, marks done, pushes
```

Everyone pushes straight to `main`, small and often. The scripts rebase and never force-push. A SessionStart hook pulls automatically when a session opens.

## Rules

1. **Tests before code.** Locked tests change only if they're wrong, with the reason written in the card.
2. **Stay in your files** (ownership in docs/PLAN.md §4). Contracts change only via docs/CONTRACTS.md plus a note.
3. **Never modify** `market-data/`, `cpu-intensive/` or `io-intensive/` (the given workloads). Add new ones in new folders.
4. **Observer:** C + eBPF + libbpf only; never read `/proc` for metrics eBPF can collect.
5. **Document as you go:** your component's section in COMPONENTS.md must let the other person use it without reading your code.
6. **Root:** agents can't type a sudo password. Ask the human: `! sudo tools/test.sh --integration …`.
7. **Context budget:** when a chat gets long, use the `handoff` skill and continue in a fresh session.
8. **Never commit secrets.** API keys come from the environment only.
9. **Keep it simple.** If a task grows, write the extra idea in NOTES.md "Ideas" and finish the card as specified.

## Skills (load only when the task needs them)

| skill | when |
|---|---|
| `task-workflow` | starting, resuming or finishing any task |
| `test-first` | writing tests (always, before implementing) |
| `handoff` | the context is getting large, or stopping or switching person |
| `observer-dev` | building, running or debugging the observer / BPF programs |
| `c-ebpf-patterns` | writing or reviewing any C |
| `pitwall-patterns` | writing or reviewing Python in pitwall/, tools/, tests/py |
| `pitwall-voice` | any text a user reads (messages, UI, demo) |
| `ebpf-skill` | eBPF hook/map choice, verifier errors |
| `kernel-internals` | scheduler, memory and page-cache questions |
| `bazel` | BUILD files, Bazel errors |
| `static-analysis`, `sanitizers`, `concurrency-debugging` | hunting C bugs |
| `strace-ltrace`, `linux-perf` | comparing with existing tools, overhead measurement |
| `c-review` (plugin) | deep C security/bug review before submitting |
| `claude-api` | the optional LLM narrator (I4.1) |
| `dataviz`, `frontend-design` | plots (I5.1), the status page (I4.3) |

## Commands

```bash
tools/setup.sh                 # first time on a machine; safe to re-run (checks everything)
bazel build //...              # build all
tools/test.sh                  # all unit tests (no root)
tools/lint.sh [--fix] [paths]  # kernel-style C check
tools/agent-sync.sh status     # task board
```
