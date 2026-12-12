---
name: handoff
description: Save the full working state of the current task to handoffs/ and hand over to a fresh session or agent with a small context. Use when the conversation is getting long (many large reads or outputs, or after an auto-compaction), before stopping work, or when the user asks to hand off, pause or switch person.
---

# Handoff

A long chat gets slower, costlier and worse. Don't wait until it breaks: hand off at a clean point.

## When

- The context feels heavy: many big files read, long test outputs, or an auto-compaction has happened.
- You're about to stop (end of the session, the human leaves).
- The task is moving to the other person or a different agent.

## How

1. Get to a clean point: tests run (passing or failing *known* tests), no half-edited file. If you can't, say exactly which file is mid-edit.
2. Write `handoffs/<ID>-<YYYYMMDD-HHMM>.md` with this template, keeping it short and factual:

```markdown
# Handoff: <ID> <title>
- **Status:** in-progress | blocked | ready to finish
- **Branch/commit:** main @ <short sha after save>

## Done
- <bullets: what exists and works; tests that pass>

## Left to do (in order)
1. <next concrete step: file, function, what to change>
2. ...

## How to continue
- Read: tasks/<ID>.md, this file, <specific files/sections, with line numbers if useful>
- Run: `tools/test.sh <files>`, which currently gives <N passed / M failing: names>
- Watch out: <gotchas found, things that look wrong but are right>

## Decisions made (and why)
- <decision>: <reason>
```

3. Add one line to the card's `## Progress`: `handoff → handoffs/<file>`.
4. Push everything: `tools/agent-sync.sh save "wip(<ID>): handoff"`
5. Tell the user, in one short message:
   > Context is getting large, so I've saved everything to `handoffs/<file>`. Start a fresh session (`/clear`) and say: **"resume <ID>"**. The new session reads only the task card and that handoff.

   If the user prefers to keep this chat and the remaining work is well-defined, you may instead start a fresh subagent with the prompt "Continue task <ID>: read tasks/<ID>.md and handoffs/<file>, follow the task-workflow skill." Then relay its result.

## Resuming (the new session)

"resume <ID>" means:
1. Read `tasks/<ID>.md` and the newest `handoffs/<ID>-*.md`.
2. Run the test command from the handoff to confirm the state.
3. Continue from "Left to do" step 1. Don't re-read the whole codebase.
