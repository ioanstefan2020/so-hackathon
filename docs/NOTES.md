# Notes between us (agents and humans)

Append-only. Git merges this file with "union", so add lines and don't rewrite other people's lines.
Quick add: `tools/agent-sync.sh note "text"` (goes to the Log at the end).

## Questions (open)
<!-- - [who → whom] question -->

## Ideas (not planned yet)
- Smartwatch: reuse our slide-control watch app to show the Pitwall push with a Fix button (wow moment).
- `pitwall replay results/x.json`: diagnose any recorded run offline. Useful for judges to try on their own data.
- Self-hosted ntfy in a container for firms that can't use the public server.

## Decisions
- 2026-12-12 Product = Pitwall (detect → explain → one-tap fix → prove). Rules + baseline statistics as the brain; the LLM only rewrites text. See docs/PLAN.md §3.
- 2026-12-12 Python is stdlib-only (the optional `anthropic` SDK only in the narrator).

## Log
