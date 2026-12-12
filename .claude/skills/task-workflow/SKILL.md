---
name: task-workflow
description: The step-by-step loop for picking up, starting, testing, implementing, finishing or resuming a task card from tasks/ in this repo (sync with git, lock tests, update docs). Use when starting or resuming work on a task id like D1.1 or I2.1, when asked "what should I work on", or when finishing a task.
---

# Task workflow

One task at a time. All state lives in git: the task card (`tasks/<ID>.md`), `docs/COMPONENTS.md`, `docs/NOTES.md` and `handoffs/`.
Never rely on chat memory.

## 0. Orient (about 2 minutes, cheap)

```bash
tools/agent-sync.sh pull            # latest main (the SessionStart hook already did this)
tools/agent-sync.sh status          # board
tools/agent-sync.sh next            # your next ready task
```

Read **only**:
- `tasks/<ID>.md`
- the parts of `docs/CONTRACTS.md` it names
- the `docs/COMPONENTS.md` sections of the components it uses

Don't read other people's source code to learn an interface: COMPONENTS.md and CONTRACTS.md are the interface. If they're missing something you need, add a line to `docs/NOTES.md` under "Questions" and ask.

If `handoffs/` has a file for this task, read the newest one first: it says exactly where to continue.

Load the skills listed in the card's `skills:` field, and no others unless you hit a problem they cover.

## 1. Start

```bash
tools/agent-sync.sh start <ID>      # checks dependencies, marks in-progress, pushes
```

If it says a dependency is missing but you only need its *contract* (e.g. a CLI that's documented but not built yet), `--force` is OK. Note it in Progress.

## 2. Tests first (load the `test-first` skill)

1. Write every test file listed in `tests:`, covering every bullet of "Tests to write first", plus the edge cases from the skill's checklist.
2. Make sure the tests *run* and *fail* for the right reason (missing function or wrong value, not a syntax error).
3. Lock them:

```bash
tools/agent-sync.sh lock-tests <ID>  # commits the tests, records the sha, pushes
```

After this, a locked test may only change if it is **wrong**. Write the reason under `## Test changes` in the card, or `finish` will refuse.

## 3. Implement

- Small steps. Run the task's tests often: `tools/test.sh <test files>`.
- C code: load `c-ebpf-patterns`. Python code: `pitwall-patterns`. User-facing text: `pitwall-voice`.
- Stay inside the files your card owns. If you must touch someone else's file, keep it minimal and say so in `docs/NOTES.md`.
- Save progress at natural checkpoints (it pushes, so your teammate sees it):

```bash
tools/agent-sync.sh save "wip(<ID>): <what works now>"
```

## 4. Document (before finishing)

Update **your component's section** in `docs/COMPONENTS.md`:
- what it does
- how to run it
- inputs
- outputs (with a real example)
- limits
- the test command

Write it so the other person never needs to open your code. Ideas you didn't do go to `docs/NOTES.md` under "Ideas".

## 5. Finish

```bash
tools/agent-sync.sh finish <ID>
```

It checks:
- the locked tests are unchanged, or the change is explained
- the task's tests pass
- the full unit suite passes
- lint passes on changed C files
- the given workloads are untouched

Then it marks the task done and pushes.

Root-only tests: ask the human to run `! sudo tools/test.sh --integration <files>`, then `finish <ID> --integration-passed`.

Add a final line to the card's `## Progress`: what was done and anything surprising.

## 6. Context budget

If the conversation has become long (many big file reads, a lot of output, or an auto-compaction happened), use the `handoff` skill **before** quality drops: write the handoff, push, and tell the user to start a fresh session.

## Rules that are never broken

- Don't modify `market-data/`, `cpu-intensive/` or `io-intensive/`.
- The observer is C + libbpf and never reads `/proc` for metrics.
- Never force-push. Never commit secrets (`.env`, API keys).
- Don't weaken a locked test to make code pass.
