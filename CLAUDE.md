@AGENTS.md

## Claude Code specifics

- The team members are still learning OS internals. When you explain kernel behaviour to the human, use plain words and one concrete example.
- Root-only commands: tell the human to run them with the `!` prefix (for example `! sudo tools/test.sh --integration tests/integration/test_x.py`). You can't answer sudo prompts.
- Git: commit and push to `origin/main` without asking, through `tools/agent-sync.sh save`. Never force-push.
- When a task needs a subagent (only if the human agrees), give it the task id and tell it to follow the `task-workflow` skill. The card and COMPONENTS.md are its whole context.
