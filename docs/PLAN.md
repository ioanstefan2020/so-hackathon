# Pitwall: the plan

> **Pitwall is a race engineer for your trading system.**
> It watches your trading software from inside the Linux kernel. When something slows it down, it tells you in one plain sentence what happened, who caused it and what it cost. Then it fixes it with one tap and shows you it worked.
> No dashboard. No logs to read.

This file is the single source of truth for *what* we build and *why*. Work is split into task cards in [`tasks/`](../tasks). How we work is in [`AGENTS.md`](../AGENTS.md).

---

## 1. The problem (in plain words)

A trading firm runs a *feed handler*: a program that receives price updates and passes them on. When it falls behind by even a few milliseconds, traders see prices that are already wrong.

The cause is usually not the trading code. It's the operating system:
- another program (a backup, a log shipper, a compile job) takes the CPU;
- the disk makes the program wait;
- memory gets reshuffled;
- the program is moved between CPU cores.

Today, finding the cause needs a kernel expert, perf/strace/bpftrace, and hours. By then the slowdown is over and nobody knows what happened.

## 2. What everyone else will build (and why we won't)

Every team gets the same assignment and asks an AI the same question. The obvious answers are:
1. a dashboard with graphs of syscalls, CPU and latency;
2. an alert when latency is high;
3. "send the JSON to an LLM and let it explain".

All three move the work: someone still has to read graphs, alerts or paragraphs and decide what to do. They don't remove the work.

## 3. Our answer: close the loop

Pitwall does the whole job a kernel expert would do, end to end:

| Step | What Pitwall does | Why it matters to a non-expert |
|---|---|---|
| **Learn** | Learns what *normal* looks like for your app in its first 30 s | It only speaks up when something is really wrong: no alert fatigue |
| **Notice** | Spots the moment your feed starts lagging | You don't watch anything |
| **Explain** | One sentence: what, who, how much. For example: "Your AAPL feed is 3 ms behind because `backup-job` is sharing its CPU; traders saw stale prices 4% of the time." | Anyone can read it: a trader, a manager, an on-call engineer |
| **Fix** | Proposes one safe, reversible action, such as moving the feed to a quiet core, and applies it on one tap from your phone, watch or terminal | The fix takes seconds, not a ticket |
| **Prove** | Measures before vs. after and reports it: "Fixed: 3.1 ms → 0.04 ms" | Trust: every claim is backed by kernel measurements |

**The wow moment in the demo:**
1. The feed runs calm on the projector.
2. We start a "backup job".
3. Seconds later a judge's phone or watch buzzes: *"Your price feed is 3 ms behind: `backup-job` is stealing its CPU. Fix it?"*
4. They tap **Fix**.
5. The latency line on screen drops back to normal, and the phone buzzes again: *"Fixed. 78× faster. Undo anytime."*

The whole loop takes about 10 seconds, and the judge did it themselves. (Our last hackathon win was a smartwatch app, so we can reuse that for the watch buzz.)

### Why not "an ML model that reads everything"? (the decision, explained)

We agree with the goal behind that idea: it should give advice and do the work, not show data. We don't use a trained ML model as the *brain*, for four reasons:

1. **No training data.** We'd have nothing honest to train or validate on in 24 h. Judges at an OS course *will* ask "how do you know the advice is right?".
2. **Correctness.** Kernel causes have known signatures: runnable-but-not-running means CPU contention; many tiny `write`s means batch them. Rules built from OS knowledge are transparent, testable and right. A model that's right 80% of the time is a liability when it touches a trading box.
3. **"AI explains the logs" is the obvious answer.** In 2026 most teams will do it.
4. **Cost and latency.** An LLM on the hot path adds seconds and money to every alert.

So we use the best tool for each job:
- **Statistics (the "learning" part):** Pitwall learns each app's normal behaviour (robust baseline: median and MAD, plus EWMA) and flags deviations. That's real, honest learning, and it's what makes alerts trustworthy.
- **Expert rules (the brain):** each detector encodes one kernel failure pattern, with its evidence and its fix.
- **An LLM (optional, the voice):** Claude rewrites a finding for a specific reader (trader, ops or dev) and answers "why?". It can only phrase what the evidence says. It never decides, and Pitwall works without it.

### Why this is still simple

- **One** new kernel capability beyond the assignment: *who took my CPU* (culprit attribution).
- **One** Python program (stdlib only) with small, independent detectors.
- **Three** reversible actions: pin to a quiet core, lower the culprit's priority, cap the culprit's CPU.
- **One** notification channel (ntfy push with action buttons; no account and no server needed).
- **One** tiny status page for the projector: one sentence and one button. Not a dashboard.

### Who it's for

- **Traders and desk heads:** "Is my data fresh? What did the slowdown cost?"
- **Ops / on-call:** "What broke, who did it, fix it now, prove it."
- **Developers:** the same finding with full evidence (`--audience dev`).
- **AI agents:** `pitwall diagnose --json` plus a Claude skill, so an agent can check a system's health in one call.

---

## 4. Architecture

```
 ┌───────────────┐   JSON lines   ┌────────────────────────── pitwall (Python, stdlib) ───────────────────────────┐
 │ observer (C)  │ ─────────────► │ reader → baseline → detectors → impact → narrator → channels (term/push/web)  │
 │ eBPF in kernel│  docs/         │                                         ▲                    │ tap "Fix"      │
 └──────▲────────┘  CONTRACTS.md  │                         verifier ◄── fixer (pin/renice/cap) ◄┘                │
        │ attaches to             └───────────────────────────────────────────────────────────────────────────────┘
 ┌──────┴──────────────┐
 │ feed producer +     │  scenarios/ start noise (cpu-hog, io-storm, mem-pressure) on purpose
 │ given consumer      │
 └─────────────────────┘
```

Every arrow is a JSON contract in [`docs/CONTRACTS.md`](CONTRACTS.md). That's what lets both of us work in parallel: Pitwall is developed against fixture files long before the observer is finished.

### Where the code lives

| Path | What | Owner |
|---|---|---|
| `observer/` | eBPF observer: kernel side `*.bpf.c`, user side `main.c`, `stats.c`, `cli.c` | David (Ioan owns `cli.c`) |
| `feed/` | paced feed producers that speak the given consumers' wire format (new workload) | Ioan |
| `scenarios/` | noise makers (cpu-hog, io-storm, mem-pressure) and the scenario runner | Ioan |
| `pitwall/` | the product: engine, detectors, impact, narrator, channels, fixer, web | split by module |
| `tests/` | `c/` unit tests (Bazel), `py/` unit tests (unittest), `integration/` (root), `fixtures/` | whoever owns the task |
| `docs/` | plan, contracts, components registry, notes, demo, pitch | everyone |
| `tasks/` | one card per task: spec, tests, status, progress | the task owner |

---

## 5. Stages

Every task follows **tests first**: write the tests from the card's acceptance list, commit and lock them, then implement until they pass (see the `test-first` skill). Stages unlock in order, but tasks inside a stage run in parallel.

| Stage | Goal | David (harder, design-heavy) | Ioan (well-specified, lighter) |
|---|---|---|---|
| **1 · Foundation** | Assignment core works on real data | D1.1 observer TODOs + testable stats · D1.2 observer runtime (launch mode, multi-PID, exit, interval) | I1.1 fixture syscall generator · I1.2 observer CLI parser · I1.3 paced feed producers · I1.4 contract fixtures + validator |
| **2 · Evidence** | The kernel facts Pitwall needs | D2.1 per-syscall breakdown · D2.2 scheduler metrics · D2.3 culprit attribution · D2.4 page faults + RSS · D2.5 message latency + stale ratio | I2.1 scenario kit (noise makers + runner) · I2.2 run all workloads, commit results, REPORT skeleton |
| **3 · Brain** | Findings a human can act on | D3.1 baseline learner · D3.2 core detectors (contention, faults, latency) · D3.3 impact model | I3.1 pitwall engine skeleton + CLI · I3.2 simple detectors (syscall storm, fsync) |
| **4 · Voice & hands** | One tap fixes, then proof | D4.1 fixer (safe, reversible actions) · D4.2 verify loop (before/after, auto-undo) | I4.1 narrator (templates + Claude) · I4.2 channels (terminal + ntfy push) · I4.3 projector status page |
| **5 · Ship** | Grades + demo + pitch | D5.1 REPORT analysis + overhead · D5.2 pitch & judge Q&A | I5.1 plots · I5.2 `pitwall` agent skill · I5.3 one-command demo |

How to see what's ready: `tools/agent-sync.sh status` (or `next`).

**Critical path:** D1.1 → D2.2 → D2.3 → D3.2 → D4.1 → I5.3 (the demo). Everything else hangs off it.

**Minimum winning product (if time runs out):** observer TODOs, culprit attribution, one detector (CPU contention), terminal + push message, the pin fix, before/after. Cut D2.4, D2.5, I4.3, the LLM narrator and the extra detectors first.

---

## 6. Known risks and how we handle them

| Risk | Mitigation |
|---|---|
| Loading BPF needs root, and agents can't type a sudo password | Unit tests never need root. Integration tests are separate (`tools/test.sh --integration`); the human runs them with `! sudo …`. Pure logic is kept out of BPF code so it's unit-testable. |
| `market-data` finishes in milliseconds, so there's nothing to observe | I1.3 adds paced producers (`feed/`) that speak the same wire format, so the *unmodified* consumers can be observed for as long as we want. D1.2 launch mode means nothing is missed at startup. |
| The noisy-neighbor effect is invisible on a 24-core machine | Scenarios pin the consumer and the noise to the **same** CPU, so contention is deterministic. The fix (move to a quiet core) is then real. |
| Message latency only works for socket variants (shm has no syscalls per message) | We say so honestly. The shm demo uses the scheduler evidence instead. |
| Both agents editing the same file causes merge pain | Ownership by file (table in §4). Contracts are fixed early. `docs/NOTES.md` uses git's union merge. Task cards are per-person. |
| Tests weakened to make code pass | Tests are locked by `tools/agent-sync.sh lock-tests`. `finish` refuses if a locked test changed without a written reason. |
| Context windows fill up and waste tokens | The `handoff` skill writes state to `handoffs/` and asks for a fresh session. Each task card is self-contained. |
| The LLM is down or there's no key at the demo | The narrator always has template output. The LLM only polishes it. |
| A fix action hurts the system | Allowlist of actions, never touches PID 1, kernel threads or itself, dry-run by default in tests, always reversible, auto-undo if things got worse. |
| Wi-Fi at the venue blocks push notifications | The terminal card and the projector page work offline. Push is a bonus channel. |

---

## 7. Grading map (don't lose easy points)

| Graded part | Points | Where |
|---|---|---|
| Syscall observer TODO 1–6 | 50 | D1.1 |
| REPORT.md analysis | 30 | I2.2 skeleton + data, D5.1 explanations |
| Code quality | 10 | `tools/lint.sh`, tests, c-review before submit |
| Bonus (up to 30) | 30 | D1.2, D2.x metrics, culprit + latency alerts, ring buffer, overhead, plots, new scenarios, tool comparison. Each one documented in REPORT.md. |
