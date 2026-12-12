---
name: pitwall-voice
description: How Pitwall talks to people - wording rules, structure and examples for every user-facing message (push notifications, terminal cards, status page, "why?" answers, fix confirmations) for traders, ops and developers. Use when writing templates, UI text, demo text or any string a user will read.
---

# Pitwall's voice

Pitwall sounds like a calm race engineer on the radio: short, specific, and always with the next move.

## Every message has this shape

1. **Title (≤ 60 chars): the outcome, not the mechanism.** "Your price feed is 3 ms behind"
2. **Body (≤ 240 chars): cause + culprit + cost, in one or two sentences.** "backup-job is sharing its CPU. Traders saw stale prices 4% of the time (≈ $1,260/hour)."
3. **One recommended action as a button:** "Fix it" (plus "Why?" and "Snooze 1h").
4. After a fix, **proof**: "Fixed. Delay back to 0.04 ms (78× faster). Undo anytime."

## Rules

- **Numbers from the finding only.** Never round so far that the number becomes false; use the impact helpers (`0.04 ms`, `$1,263`, `4%`).
- **Name the culprit** by its process name in backticks or bold. People act on names.
- **Say what it costs in the reader's units:**
  - trader: stale prices, money
  - ops: delay, which process, what the fix does
  - dev: the metrics, baseline vs. now
- **No jargon for traders and ops.** Banned words: syscall, futex, runnable, tgid, eBPF, histogram, sched, page fault. Say "waiting for the CPU", "the disk", "memory". Devs get the precise terms in "Why?".
- **Confidence is honest:** if confidence < 0.7, say "probably" and offer "Why?" instead of "Fix it".
- **Calm tone:** no exclamation marks, no ALL CAPS, no blame. Severity is shown with colour and the title, not shouting.
- **Every claim is checkable:** "Why?" lists the evidence: metric, now vs. normal, and since when.

## Examples

| | ✗ Don't | ✓ Do |
|---|---|---|
| trader | "High runnable delay detected on pid 4242 (z=14.2)" | "Your price feed is 3 ms behind: **backup-job** is using its CPU. Prices were stale 4% of the time." |
| ops | "Context switch storm!!!" | "md-consumer waits for the CPU 31% of the time because **backup-job** runs on CPU 3. Fix: move md-consumer to idle CPU 7 (reversible)." |
| dev | "Something is wrong with latency" | "runnable_delay 310 ms/s vs. 0.5 baseline; 92% of the wait behind backup-job (pid 4411) on CPU 3; msg p99 3.1 ms vs. 40 µs. Fix: pin_cpu → 7." |
| fixed | "Action applied successfully." | "Fixed. Feed delay 3.1 ms → 0.04 ms (78× faster). Undo anytime." |
| no fix possible | "Error: EPERM" | "I couldn't move md-consumer: Pitwall needs admin rights for fixes. Start it with sudo, or apply the fix by hand: `taskset -cp 7 4242`." |
