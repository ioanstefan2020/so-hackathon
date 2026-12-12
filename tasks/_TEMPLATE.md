---
id: X0.0
title: Short imperative title
owner: david | ioan
stage: 0
priority: 50            # lower = picked first by `next` within a stage
status: todo            # todo | in-progress | done | blocked
depends: []             # task ids that must be done first
skills: [test-first]    # skills the agent should load for this task (only these)
tests: []               # test files this task writes FIRST; locked by `tools/agent-sync.sh lock-tests`
tests_locked: ""        # set by lock-tests (commit sha) - do not edit by hand
---

## Goal
What exists when this is done, in 2-4 sentences.

## Why it matters
Who uses it / which grade or demo moment depends on it.

## Tests to write first
Each bullet becomes at least one test. Cover the normal case, the edges and the failure modes.

## Implementation notes
Hints, pitfalls, file ownership. Contracts: docs/CONTRACTS.md.

## Done when
- [ ] all tests listed above pass (`tools/test.sh <files>`)
- [ ] `tools/lint.sh` clean for touched C files
- [ ] docs/COMPONENTS.md section updated (inputs, outputs, how to run)

## Test changes
(Only if a locked test had to change: which test, why it was wrong. `finish` refuses otherwise.)

## Progress
(Agents append one line per session: date, what was done, what is next.)
