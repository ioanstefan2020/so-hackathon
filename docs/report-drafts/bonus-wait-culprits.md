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

```
TODO(D2.3): paste a real sample line and slow_wait line from the root test run
```

**Limits.** 16 slices per CPU, so a very long wait is only partly explained (the rest isn't charged; the total is then below `runnable_delay_ms`). A thread that moved to another CPU while waiting is charged with the history of the CPU it finally ran on.
