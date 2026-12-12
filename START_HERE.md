# Start here (Ioan, or anyone joining)

About 15 minutes from a fresh clone to your agent working on its first task.

## 1. Clone and set up (once)

```bash
git clone git@github.com:ioanstefan2020/so-hackathon.git
cd so-hackathon
tools/setup.sh ioan
```

`setup.sh`:
- remembers your name (for the task board)
- sets git to rebase on pull
- installs Bazel for your user
- checks every tool
- builds the project
- runs the tests

If it prints a `sudo apt install …` line, run that line, then run `tools/setup.sh` again until it says **All set**. (The observer needs `libbpf-dev`; everything else works without it.)

## 2. Open your agent

```bash
claude            # Claude Code, from the repo folder
```

- When it asks to trust the folder: yes. When it offers the **Trail of Bits** marketplace / `c-review` plugin: accept.
- A hook pulls the latest `main` automatically at every session start and tells the agent your next task.
- The agent reads `CLAUDE.md` → `AGENTS.md` automatically. Other agents (Codex, Cursor…) read `AGENTS.md`.

Your first message to the agent can be just:

> **work on my next task**

It will:
1. run `tools/agent-sync.sh next` (for you that's **I1.2**, then I1.4, I1.1, I1.3)
2. `start` the task
3. write the tests from the card, then `lock-tests`
4. implement until the tests pass, documenting in `docs/COMPONENTS.md`
5. `finish`, which verifies, marks done and pushes to `main`

Then say "next task" again. That's the whole loop.

### Using Antigravity (`agy`) or Gemini CLI instead

```bash
agy --model gemini-4-hydrogen-high      # Antigravity in the terminal, from the repo folder
gemini -m gemini-4-hydrogen             # or Gemini CLI
```

- Both read `AGENTS.md` + `GEMINI.md`, use the same skills (`.agents/skills` → `.claude/skills`), and a session-start hook pulls `main` and names your next task. This was tested live with `agy`.
- Say the same thing: **work on my next task**.
- Model: `gemini-4-hydrogen-high` for normal tasks; `gemini-4-neon-high` for a hard bug (`agy models` lists them all).
- The agent can't type sudo passwords: run root commands yourself in a second terminal.
- Claude and Gemini/Antigravity sessions can take turns on the same task: the state is in the task card, `handoffs/` and git, not in the chat.

## 3. Things you'll be asked to do (the agent can't)

| when | you run (Claude Code: prefix with `!`; agy: a second terminal) |
|---|---|
| a task has root-only tests | `! sudo tools/test.sh --integration tests/integration/<file>.py` |
| collecting results (I2.2) | `! sudo tools/run-all.sh` |
| the chat got long and the agent wrote a handoff | `/clear`, then type `resume <TASK-ID>` |

## 4. Where things are

| need | file |
|---|---|
| what we're building and why | [docs/PLAN.md](docs/PLAN.md) |
| data formats between parts | [docs/CONTRACTS.md](docs/CONTRACTS.md) |
| how to use what the other person built | [docs/COMPONENTS.md](docs/COMPONENTS.md) |
| your tasks | `tools/agent-sync.sh status`, [tasks/](tasks) |
| questions/ideas for the other person | [docs/NOTES.md](docs/NOTES.md), or `tools/agent-sync.sh note "…"` |
| rules for agents | [AGENTS.md](AGENTS.md) |

## 5. Golden rules

- Tests first, and locked tests don't change unless they're wrong (write the reason in the card).
- Push small and often (`tools/agent-sync.sh save "…"`). Never force-push.
- Never edit `market-data/`, `cpu-intensive/` or `io-intensive/`.
- Stuck for more than 15 minutes? Write the question in `docs/NOTES.md` → Questions, and pick another ready task.
