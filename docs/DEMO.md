# Pitwall Live Demo: 2-Minute Run-of-Show

Two people on stage: **Driver** (runs the terminal and talks to the projector) and **Trader/Judge** (holds the phone or smartwatch).

## Pre-stage checklist

Run through this 10 minutes before going on stage:

- [ ] **Build & dry-run check**
  - `bazel build //observer //feed/... //market-data/... //tests/fixtures/gen:syscall-gen`
  - `tools/demo.sh --dry-run` (verifies timeline prints cleanly)
  - `tools/demo.sh --fixtures --auto` (verifies full pipeline end-to-end)
- [ ] **Sudo & terminal**
  - Cache `sudo` credentials right before going up (`sudo -v`), or keep the root shell ready.
  - Font size large enough to read from the back row (`Ctrl++`).
- [ ] **Projector page**
  - Open `http://127.0.0.1:8080/` in a full-screen browser window next to or over the terminal.
- [ ] **Phone & smartwatch (ntfy)**
  - Run `python3 -m pitwall setup-push` once and subscribe to the printed `https://ntfy.sh/pitwall-...` topic in the ntfy app (iOS/Android).
  - Verify smartwatch notification mirroring is enabled for ntfy so **Fix it**, **Why?**, and **Snooze 1h** appear on the wrist.
  - Send one test ping or verify Wi-Fi reaches `https://ntfy.sh`.
- [ ] **Clean state**
  - Confirm no stale `observer`, `md-net-consumer`, or `backup-job` processes are running.

---

## 2-minute run-of-show

| Time | On screen / phone | Who says what |
|---|---|---|
| **0:00 – 0:15** | Driver runs `sudo tools/demo.sh` (or `sudo tools/demo.sh --auto` for hands-free). Projector shows **All clear** (green) with a flat ~0.04 ms sparkline. | **Driver:** "This is an unmodified market-data feed handler running on Linux. Pitwall is watching it from inside the kernel via eBPF — no code changes, no dashboard to babysit. Right now it's learning what normal looks like." |
| **0:15 – 0:25** | Baseline finishes learning (~15 s). Page stays **All clear**. | **Driver:** "First 15–20 seconds are calm: Pitwall learns the baseline median and jitter so it only speaks up when something actually breaks." |
| **0:25 – 0:40** | At 20 s, `backup-job` starts on the consumer's CPU. Page turns amber (**Slowing down**), sparkline spikes, phone & watch buzz: *"Your price feed is … behind — `backup-job` is sharing its CPU."* | **Trader/Judge:** *(holds up phone/watch)* "My watch just buzzed. It doesn't say 'runnable_delay_ms z=14' — it tells me my price feed is behind, who did it (`backup-job`), and what it's costing." |
| **0:40 – 0:55** | Trader taps **Fix it** on phone/watch (or clicks **Fix it** on the projector page; with `--auto`, applies after 8 s). Page turns blue (**Fixing…**) while Pitwall moves `md-net-consumer` to an idle CPU and measures 10 s after vs 10 s before. | **Driver:** "One tap from the phone — no SSH, no `taskset` by hand. Pitwall pins the feed handler to an idle core, records an undo token, and watches for 10 seconds to prove it worked." |
| **0:55 – 1:15** | Sparkline drops flat to ~0.04 ms. Page turns green (**Fixed**): *"Fixed. Latency is back to normal"* with **Undo** button; phone buzzes with the speedup proof. | **Driver:** "Fixed — verified in the kernel, before vs. after, with one-tap Undo anytime." |
| **1:15 – 1:45** | Driver presses `Ctrl-C`. Terminal prints clean shutdown and undoes any active fix. | **Driver:** "And `Ctrl-C` cleans up every process and restores the original CPU affinity. Everything is stdlib Python + C/eBPF, fully reversible, and works offline." |

---

## Plan B: Wi-Fi fails or ntfy is blocked

If venue Wi-Fi drops or blocks `https://ntfy.sh`:

1. **Terminal + projector status page only (`--no-push`):**
   - `sudo tools/demo.sh --no-push`
   - The local server at `http://127.0.0.1:8080/` uses zero external CDNs or internet — tap **Fix it** directly on the projector browser page.
2. **Hands-free automatic fix (`--auto`):**
   - `sudo tools/demo.sh --no-push --auto`
   - Automatically applies the fix 8 seconds after the finding appears and verifies the drop live on screen.
3. **No-root / VM emergency backup (`--fixtures`):**
   - `tools/demo.sh --fixtures --auto`
   - Replays the recorded `noisy-neighbor.jsonl` stream through the exact same engine, narrator, web UI, and dry-run verifier in seconds.
