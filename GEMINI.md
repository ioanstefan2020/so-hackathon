## Gemini CLI specifics

(AGENTS.md is loaded too; it has the rules and the workflow.)

- **Skills** are shared with Claude Code: `.agents/skills/` is a link to `.claude/skills/`. Activate a skill when the task card's `skills:` field lists it. The `c-review` plugin is Claude-only; for C reviews, use the `static-analysis` and `c-ebpf-patterns` skills instead.
- **Root-only commands:** ask the human to run them in shell mode (`!` then the command, e.g. `sudo tools/test.sh --integration tests/integration/test_x.py`). You can't answer sudo prompts.
- **Git:** commit and push to `origin/main` without asking, only through `tools/agent-sync.sh save`. Never force-push.
- **Models:**
  - implementation of well-specified tasks: `gemini-4-hydrogen`, thinking `high`
  - hard kernel/design tasks or a stubborn bug: `gemini-4-neon`, thinking `high`; `xhigh` only when stuck
- **Long sessions:** follow the `handoff` skill, then `/clear` and "resume <ID>".
