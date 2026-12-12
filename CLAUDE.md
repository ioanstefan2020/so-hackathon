# so-hackathon: eBPF Market Data Observer

A two-person, roughly 24-hour competition with a hackathon part.

1. **Assignment (graded, 100 + 30 bonus):** finish the eBPF observer in `observer/`, run it on every workload, and write `REPORT.md`. The statement is in `README.md`; the metric definitions are in `observer/README.md`.
2. **Hackathon:** build a simple, genuinely useful add-on on top of the observer, something a trading firm would use, with a strong live demo.

The team members are still learning OS internals. Explain kernel concepts in plain words when it helps.

## Layout

- `observer/`: our main work. `observer.bpf.c` is the kernel side, `main.c` the user side, `observer.h` the shared types.
- `example/`: a minimal syscall counter. It's the reference pattern.
- `market-data/`, `cpu-intensive/`, `io-intensive/`: the given producer/consumer workloads, each with `shm`, `unix-sock` and `net-sock` variants. **Read-only: never modify them.** Add new workloads in new folders.
- `run.sh`: runs one workload with the observer attached and writes `results/<workload>-<ipc>-<role>.json`.
- `tools/run-all.sh`: runs every combination.
- `tools/lint.sh`: clang-format (kernel style) plus `checkpatch.pl`.
- `.claude/skills/`: project skills. `observer-dev` covers this repo's build, run and debug workflow. There are also third-party skills for eBPF, Bazel, static analysis, perf, strace, kernel internals, concurrency and sanitizers.

## Rules

- The observer is C + eBPF + libbpf. The dashboard and plotting scripts may use any language.
- Don't read `/proc` for metrics eBPF can collect.
- Commit `results/*.json`. Document every bonus feature in `REPORT.md`: what it does, how it was measured, example output, what it shows.
- Code style: Linux kernel style (tabs, 80 columns). Run `tools/lint.sh` before committing, and build with no warnings.

## Commands

```bash
bazel build //...                       # Bazelisk is in ~/.local/bin
./run.sh market-data shm consumer       # needs sudo (loads BPF)
tools/run-all.sh                        # all combinations -> results/
tools/lint.sh [--fix] [paths]           # style check
```

Root is needed to load BPF. Claude can't answer a sudo prompt, so ask the user to run privileged commands with `! <cmd>`.

## Git

Commit and push to `origin/main` without asking: the user authorized it. Fetch first, never force-push, and merge or rebase on top of the teammate's work.
