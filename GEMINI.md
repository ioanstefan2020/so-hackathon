## Gemini CLI / Antigravity (`agy`) specifics

(AGENTS.md is loaded too; it has the rules and the workflow.)

- **Skills** are shared with Claude Code: `.agents/skills/` is a link to `.claude/skills/`. Activate a skill when the task card's `skills:` field lists it. The `c-review` plugin is Claude-only; for C reviews use the `static-analysis` and `c-ebpf-patterns` skills.
- **Session start:** a hook (`.agents/hooks.json` for Antigravity, `.gemini/settings.json` for Gemini CLI) pulls `main` and tells you the next task.
- **Root-only commands:** you can't answer sudo prompts. Ask the human to run them in another terminal, e.g. `sudo tools/test.sh --integration tests/integration/test_x.py`.
- **Git:** commit and push to `origin/main` without asking, only through `tools/agent-sync.sh save`. Never force-push.
- **Models** (in Antigravity the thinking level is part of the name):
  - well-specified implementation: `gemini-4-hydrogen-high`
  - hard kernel/design work or a stubborn bug: `gemini-4-neon-high`; `-xhigh` only when stuck
- **Long sessions:** follow the `handoff` skill, then start a new conversation and say "resume <ID>".
