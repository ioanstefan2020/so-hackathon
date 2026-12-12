# Bonus: latency alerts with evidence (who took my CPU): draft for REPORT.md (D2.3)

**What.** When a watched program is ready to run but has to wait for a CPU, the observer says **who held that CPU instead**, and for how long:
- `wait_culprits` on every sample: the top 5 processes that stood in the way this interval, each `{pid, comm, cpu, wait_ms}`.
- a `slow_wait` line the moment one single wait is longer than `--slow-wait-us` (default 1 ms), naming its culprit.

So instead of "the consumer is slow", the output says "the consumer waited 400 ms this second, and 97% of that was **backup-job** on CPU 15". A non-expert can act on that: move the job, or move the consumer.

**How.** A CPU runs one task at a time, and every change of task is a `sched_switch` tracepoint. The observer hooks it for *every* process (not only the targets) and keeps, for each CPU, a short history of who held it: the last 16 slices `{process, name, start, end}`. When a target thread that had been waiting since time `ws` finally gets the CPU at `now`, the observer splits the wait `[ws, now]` over the slices it overlaps and charges each process its share.

Concrete example on one CPU:

| time | who runs | consumer |
|---|---|---|
| 0.0 ms | backup-job | woken: a message arrived, now waiting |
| 3.0 ms | feed producer (10 µs) | still waiting |
| 3.01 ms | consumer | gets the CPU: waited 3.01 ms |

The simple approach ("blame whoever ran just before us") would blame the producer for all 3.01 ms. With the history, backup-job gets 3.0 ms and the producer 10 µs. That's the right answer for this demo: the producer runs last before the consumer on almost every message, because sending the message is what wakes the consumer.

Details:
- The idle task is never a culprit: waiting on an idle CPU is just wakeup latency.
- If the culprit is another thread of the same program, its own pid shows up: the program has more busy threads than CPUs (self-contention).
- The split is one C function shared by the BPF program and the unit tests (`observer/culprit_account.h`), so the tests check the exact code that runs in the kernel.
- Cost: on every context switch on the machine, one per-CPU array write (about 40 bytes). The splitting work only happens when a watched thread ends a wait.

**Example** (`tools/scenario.sh noisy-neighbor`: feed producer + unmodified `md-net-consumer` on one CPU, a CPU hog named `backup-job` joins after 2 s):

```json
{"v":1,"timestamp":1797073607,"ts_ms":1797073607375,"event":"slow_wait","pid":175317,"tid":175317,"cpu":23,"wait_us":3356,"culprit":{"pid":175324,"comm":"backup-job"}}
{"v":1,"timestamp":1797073607,"ts_ms":1797073607481,"event":"sample","pid":175317,"interval_ms":999,...,"runnable_delay_ms":4.477,"runnable_delay_histogram_us":[998,0,0,1,0],...,"wait_culprits":[{"pid":175324,"comm":"backup-job","cpu":23,"wait_ms":3.355},{"pid":175313,"comm":"feed-net-produc","cpu":23,"wait_ms":1.119},{"pid":149571,"comm":"Bun Pool 8","cpu":23,"wait_ms":0.003}]}
```

Reading it: the second the hog started, the consumer waited 3.36 ms once (`runnable_delay_histogram_us` has one wait in the 1-10 ms bucket), and the observer named `backup-job` both in the `slow_wait` line and at the top of `wait_culprits`. The 998 other waits were each about a microsecond, behind the feed producer: sending a message is what wakes the consumer, so it waits until the producer gives the CPU back. A blame-whoever-ran-last design would have blamed the producer for the 3.36 ms too.

**A finding on the way: on Linux 7.0 a CPU hog barely hurts a program that sleeps.** The scheduler (EEVDF) gives a thread that just woke up the CPU almost at once. The consumer sleeps 99.6% of the time, so it beats a CPU-bound neighbour at every message. Measured consumer wait next to a pinned hog: nice 0: 0.7 ms/s (same as with no hog), nice -10: 0.8 ms/s, realtime SCHED_RR: 0.9 ms/s (the kernel reserves some CPU for normal tasks, and the consumer needs only 0.4%), nice -20: 206 ms/s. So the dangerous neighbour is one with a much higher priority, and that's the setup our tests use.

**Limits.** 16 slices per CPU, so a very long wait is only partly explained (the rest isn't charged; the total is then below `runnable_delay_ms`). A thread that moved to another CPU while waiting is charged with the history of the CPU it finally ran on.
