# Pitwall: the pitch (3 minutes) and judge Q&A

Two people on stage. **Driver** runs the laptop and talks. **Trader** holds the phone or watch, and hands it to a judge if one wants to tap.
The live part follows [DEMO.md](DEMO.md) (checklist, Plan B). Every number below comes from our own runs: [REPORT.md](../REPORT.md), [COMPONENTS.md](COMPONENTS.md), or `tools/demo.sh --fixtures --auto`.

**The one sentence to remember:** *Pitwall watches your trading software from inside the Linux kernel, tells you in one sentence what slowed it down and who did it, fixes it with one tap, and proves the fix worked.*

---

## 1. The 3-minute story

**Trick that makes it fit:** the Driver starts `sudo tools/demo.sh` the moment we walk on. Pitwall needs about 15 s to learn "normal", and the backup job starts at 20 s. So the problem is told while the baseline learns, and the buzz lands right when the story says it will.

| Time | Section | Screen | What we say |
|---|---|---|---|
| 0:00–0:25 | **Problem** | Slide 1, then the status page: green, **All clear** | **Driver:** "A trading firm's feed handler passes prices to traders. If it falls a few milliseconds behind, traders act on prices that are already wrong. The cause is usually not the trading code. It's the operating system: another program takes the CPU, the disk makes it wait. Finding that today takes a kernel expert and hours, and by then it's over. Behind me is a real, unmodified feed handler. Pitwall is watching it from inside the kernel and learning what normal looks like. Now someone starts a backup job on the same machine." |
| 0:25–1:15 | **Live demo** | Status page turns amber (**Slowing down**), the line jumps; phone and watch buzz | **Trader** (holds up the watch): "My watch says: *Your price feed is behind. `backup-job` is sharing its CPU. Traders saw stale prices 21% of the time.* (the share is from the live rehearsals; read the real one) No graph to read. It tells me what, who and what it costs." *(offer the phone to a judge)* "Tap **Fix it**." Page turns blue (**Fixing…**). **Driver:** "Pitwall moves the feed handler to a quiet CPU core and now measures 10 seconds after against 10 seconds before." Page turns green: *"Fixed. CPU wait … → … (…× faster). Undo anytime."* (live rehearsals: about 230 ms → 0.8 ms, about 290× faster; read the real numbers off the page) "That's measured in the kernel, not guessed." |
| 1:15–1:55 | **How it works** | Slide 3 | **Driver:** "Three parts. One: a small C program with eBPF, code that runs inside the Linux kernel, records every system call, every time the program waits for a CPU, and, new, *who* held the CPU while it waited. Two: Pitwall learns each program's normal behaviour with robust statistics and compares every second to it. Three: eight detectors, each one a known kernel failure pattern with its evidence and its fix. No code changes to the trading app. Message latency is read from the bytes the app already receives." |
| 1:55–2:30 | **Why it's correct and safe** | Slide 4 | **Driver:** "Correct: every sentence comes from measurements; an AI can only rephrase it, never decide. It speaks only after three bad seconds in a row, and it won't name a culprit it isn't sure of. Safe: three actions only, all reversible; it never touches system processes or itself; if a fix makes things worse, it undoes it on its own. Cheap: on 20,000 messages a second, the observer cost 1.34× the app's CPU. strace, the classic tool, cost 5.24×." |
| 2:30–3:00 | **Who buys it** | Slide 5 | **Driver:** "Mid-size trading firms, market makers and crypto desks that run on Linux but don't have a kernel team. The on-call engineer gets a fix in ten seconds instead of a ticket. The desk head gets a cost in money. And an AI agent can ask Pitwall for a system's health in one call. Pitwall: from 'something is slow' to 'fixed, and here's the proof', in ten seconds." |

**If the live demo fails** (no buzz within 15 s of the noise): Driver says "the venue Wi-Fi is eating the push, same thing on the page", taps **Fix it** on the projector page. If the observer itself fails: `tools/demo.sh --fixtures --auto` replays a recorded run through the same engine (about 10 s). Say plainly that it's a recording.

---

## 2. Slides (5, plus 1 backup)

1. **"Your price feed is 3 ms behind. Why?"** One picture: a feed handler box, a backup-job box on the same CPU. Subtitle: *the cause is usually the operating system, not your code.*
2. **(No slide: the live status page full-screen.)** The demo *is* the slide.
3. **How it works.** One strip, left to right: *kernel (eBPF observer) → learn normal → 8 detectors → one sentence → one-tap fix → proof*. Under it: "no app changes · C + eBPF · Python stdlib only".
4. **Correct, safe, cheap.** Three columns:
   - *Correct:* rules from kernel knowledge + robust statistics; 3 bad seconds in a row; never guesses a culprit; the LLM only rephrases.
   - *Safe:* 3 reversible actions; refuses PID 1, kernel threads, itself; auto-undo if worse; undo journal.
   - *Cheap:* overhead bar chart: none 1.00×, **observer 1.34×**, bpftrace 2.07×, strace 5.24× (consumer + tracer CPU, 20k msg/s).
5. **Who buys it.** Three people (desk head: "what did it cost?", on-call: "fix it now", developer: full evidence) + an agent icon. Price line: *free observer · Pitwall per host per month* (see Q7).
6. **Backup (only for questions):** the REPORT plot `docs/img/feed-scenario-latency.svg` (latency and CPU wait, noise start and fix marked) and the culprit JSON line from REPORT.md.

---

## 3. Judge questions (20), with short answers

Answer in one or two sentences first, then stop. Details only if they ask again.

**1. What does it cost the machine (overhead)?**
On 20,000 messages a second, the app plus our observer used 1.34× the app's CPU alone (+88 ms of CPU over 3 s, about 3% of one core), with no lost messages. strace used 5.24×, bpftrace 2.07× including its startup. Why: we count inside the kernel in per-CPU maps and cross to user space once per interval, while strace stops the program twice on every system call. (One run on one host: REPORT.md "Observer overhead".)

**2. How do you avoid false alarms?**
Four filters: it learns each program's own normal (median and spread, which ignore outliers); a value must be at least 3 "normal wiggles" away; for 3 samples in a row; and each detector needs its own second piece of evidence (contention needs a named culprit; page faults need latency to also rise). Bad values are never learned, so a slowdown never becomes the new normal. Tested: the calm recording gives zero findings. Limit: if the load changes for good, it keeps alerting until you reset the baseline.

**3. Isn't automatic fixing on a trading box dangerous?**
That's why it's one tap by default, not automatic. Only three actions exist (move to a quiet core, lower the culprit's priority, cap the culprit's CPU), all reversible with a recorded undo. It refuses PID 1, kernel threads, itself and the observer, and any process that isn't the victim or the named culprit. After a fix it measures 10 s; if the main metric got 10% worse, it undoes the fix by itself.

**4. Why not machine learning?**
No honest training data in 24 hours, and a model that's right 80% of the time is a liability on a trading box. Kernel causes have known signatures: "ready to run but not running" means CPU contention. Rules from that are transparent and testable. The learning part is statistics: each program's baseline. An LLM is optional and only rewrites the sentence; a check rejects any number or process name it adds that isn't in the evidence.

**5. What about shared memory? You can't see those messages.**
Right. Shared-memory messages are plain memory reads, with no system call per message, so we don't report a message latency for them; it's left out, not faked as 0. The CPU evidence still works: waiting for a CPU, who held it, page faults, lock waits (`futex`). Reading shm timestamps would need a probe inside the app, which we chose not to require.

**6. How would a firm deploy it?**
One small observer binary plus Python with no extra packages, on each trading host. Week 1–2 in "advice only": it alerts, fixes run as dry-run, so the firm sees what it would have done. Then turn on one-tap fixes for the actions they approve. Push goes to their own ntfy server (or their pager); every action is in an undo journal for audit.

**7. Pricing?** *(our proposal, not validated)*
The observer and `pitwall diagnose` are free and open, so engineers adopt it bottom-up. The live product (watch, push, one-tap fix, proof) is per host per month, around $150. A 50-host desk is about $7,500 a month, less than what one bad hour of stale prices costs in our own estimate.

**8. Where does the "$/hour" number come from?**
A stated formula, not magic: stale time per second (measured share of late messages × 1000 ms) × 3600 × the firm's own value of one stale millisecond × number of symbols. The default ($0.10 per stale ms, 1 symbol) is a placeholder the firm sets in `pitwall.toml`, and every finding carries the formula in plain words. With no message data there is no cost shown, never $0.

**9. How do you know the culprit is really the one?**
For every CPU the kernel side keeps the last 16 time slices: who ran and from when to when. When our program finally runs after waiting, we overlap its waiting time with those slices and charge each process the exact time it held the CPU. If one process holds 80% or more, we name it; if no one holds at least half, we say "another job" instead of guessing. Tested in a root integration test with a real noisy neighbor.

**10. Your demo uses a backup at nice −20. Isn't that rigged?**
It's a real finding. On kernel 7.0 the new scheduler (EEVDF) gives a sleeping feed handler the CPU at almost every wakeup, so a normal-priority hog barely hurts it: we measured 0.7 ms/s of waiting, the same as calm. It takes a high-priority job (nice −20 gave 206 ms/s) to cause the damage. That's the real-world case: someone starts the backup "at top priority so it finishes faster".

**11. How fast does it notice?**
After the first ~15 s of learning, it needs 3 bad samples in a row: at the demo's 500 ms interval that's about 1.5 s. The kernel also sends an instant event for any single wait longer than a threshold, with the culprit attached.

**12. Doesn't moving the feed handler just move the problem?**
It picks a core the culprit isn't using, and then checks: the fix only counts as done if CPU wait drops by at least 30%. If every core is busy, it lowers the culprit's priority instead. In the live rehearsals: CPU wait about 230 ms → 0.8 ms per second (about 290× faster).

**13. Why not just isolate cores up front (isolcpus, pinning everything)?**
Big HFT shops do, and they should. But setups drift: a new job lands on the wrong core, a cloud box has no isolated cores, someone changes a priority. Pitwall catches the drift, names the job that broke it, and proves the fix, which a static setup can't do.

**14. How is this different from Datadog, perf, bpftrace?**
Those show data and someone has to read it. Pitwall gives a verdict: what, who, how much, plus the fix and the proof. And "who held my CPU while I waited" isn't something those tools give you out of the box; they show how long you waited, not who caused it.

**15. How do you measure message latency without changing the app?**
When the app's `recvfrom`/`read` returns, our kernel code reads the producer's send timestamp from the bytes it just received (we know the wire format) and subtracts it from the kernel clock. Limits: the producer and consumer must share a clock (same host today; across hosts you'd need PTP-synced clocks), and each wire format needs a layout entry (`--msg-layout net|unix`).

**16. Does it need root? Is that safe?**
Loading eBPF needs root (or `CAP_BPF` + `CAP_PERFMON`), and the fixes need the right to change priorities and CPU masks. In production you'd split it: a small privileged observer and fixer, and the brain running unprivileged on the JSON stream. Today, for the demo, we run with sudo.

**17. Who can press "Fix" on the public push server?**
Only someone who knows the topic: 144 random bits, generated per install. And a tap only works for a finding Pitwall itself raised, once, and only with the allowlisted, reversible actions. For a real firm: their own ntfy server with access tokens, or an approval step. Public ntfy.sh is fine for a demo, not for production.

**18. What if Pitwall crashes in the middle of a fix?**
Every applied action is written to a journal on disk first. `pitwall fix undo --all` puts back the exact previous state (CPU masks per thread, priorities, cgroup). The demo's Ctrl-C does this automatically.

**19. How do you know your own numbers are right?**
Tests were written and locked before the code. About 200 Python unit tests, C unit tests for all the kernel-side math, and 7 root integration test suites that run a test program doing an exact, known amount of kernel work (for example 5,000 page faults a second must read 5,000 ±10%). The assignment's results and explanations are in REPORT.md.

**20. What kernel does it need? Will it run at a real firm?**
A kernel with BTF (most distro kernels since about 2020) and at least 5.17 for the loop helper we use; we build with CO-RE, so one binary runs across kernel versions. Developed and tested on 7.0. Older enterprise kernels (RHEL 8 era) would need some features cut.

**Spare (if there's time):**
- *What was hardest?* Getting real contention at all on kernel 7.0 (Q10), and reading memory size without `/proc`: we seed it with a kernel iterator, so idle processes still report RSS.
- *Can AI agents use it?* Yes: `pitwall diagnose --json` gives `{"status", "findings", "messages"}` in one call, and a Claude skill tells an agent to dry-run fixes and ask a human first.
- *Multiple hosts?* One host today. The JSON output is a fixed contract, so a fleet collector is straightforward but not built.

---

## 4. Rehearsal log

Target: 3:00 total; each section within ±5 s of the plan (0:25 / 0:50 / 0:40 / 0:35 / 0:30).
"Done" for D5.2 = both of us rehearsed twice, with the timings written here.

| # | date / time | Driver | Trader | problem | demo | how | safe | who | total | what to change |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | | | | | | | | | | |
| 2 | | | | | | | | | | |
| 3 | | | | | | | | | | |
| 4 | | | | | | | | | | |

Q&A drill: one person reads 5 random questions from §3, the other answers in under 20 s each. Note any answer that ran long or felt shaky.
