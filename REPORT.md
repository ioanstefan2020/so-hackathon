# eBPF Market Data Observer: our report

We built the observer, answered the questions, then built **Pitwall**: a tool that finds out _why_ a feed is slow and fixes it.

- results: `artifacts/results/` (kept apart so `run.sh` can't overwrite them)
- build and run: `./build_and_run.sh` (see the end)

## 1. The six TODOs

On syscall entry we save the time in a BPF map; on exit we subtract, pick one of the 5 buckets, and count errors. Every second, user space adds up the per-CPU counters and prints one JSON line.

**First big bug:** the market-data results were **empty**. 100 updates take ~2 ms, so the program was gone before the observer attached. So we added **launch mode** (`observer -- ./md-net-consumer`): the observer starts the program paused, attaches, then lets it go. We also wrote paced producers (`feed/`) that send the _original_ consumers 1,000 messages/s, for longer runs.

## 2. The three questions

**Which IPC makes the most syscalls?** The sockets, because every message is a `sendto` + `recvfrom` through the kernel. In market-data the socket consumers made 105 `recvfrom` for 100 updates; the shm consumer made **zero** data syscalls. One surprise: in our paced feed, shm made **twice as many** (2,054/s vs 1,052/s). The shm consumer sleeps between messages in `futex` and gets woken with another `futex`: 2 syscalls per message.

![Syscalls per second over time](docs/img/syscalls-over-time.svg)

**Why is shm different?** The data never goes through the kernel, so the kernel only sees _how they wait_. In cpu-intensive/shm there's no waiting at all: the consumer loops lock/check/unlock, both processes burn 100% CPU and make **zero syscalls**. The only trace is in the scheduler: 1 voluntary context switch in 42 s.

**How does the histogram change?** cpu-intensive: 98–100% of calls are under 10 µs. io-intensive splits in **two groups**: `write` is fast (it only copies to memory), but `fsync` after every message waits for the disk, ~1 ms each, and it's **99.7% of the consumer's run time**.

![Syscall duration histogram](docs/img/syscall-histogram.svg)

## 3. Bonus: asking "ok, but _why_ is it slow?"

How we checked it all: `syscall-gen`, our test program, does an exact amount of work (say 5,000 page faults/s) and tests compare the observer against it. Tests first, code second.

### Scheduler metrics <!-- D2.2 -->

CPU %, context switches, migrations and **runnable delay** (time spent waiting for a CPU). Bug: a program that spins forever never leaves the CPU, so its CPU time showed 0. Fix: we also count the slice that is running right now.

### Top syscalls <!-- D2.1 -->

The top 8 syscalls of every second. For io-intensive one line says it all: `fsync` 993 ms of the second, `write` 3 ms.

### Who took my CPU? (our favourite) <!-- D2.3 -->

For every CPU the kernel side remembers the **last 16 time slices**: who ran, from when, until when. When our consumer finally runs, we lay its wait over those slices and charge each process exactly its part. Better than "blame whoever ran last": that would often be the feed producer, which ran for a few µs.

```json
"runnable_delay_ms":289.888,"wait_culprits":[{"pid":519489,"comm":"backup-job","cpu":23,"wait_ms":289.888}]
```

What broke:

- the BPF verifier rejected our 16-slice loop (`E2BIG`), so we rewrote it with `bpf_loop()`
- **our CPU hog made no noise.** Kernel 7.0's scheduler (EEVDF) gives a mostly-sleeping consumer the CPU right away. A normal hog caused 0.7 ms/s of waiting, same as no hog. Only a hog at **nice -20** hurt (206 ms/s). That became our story: someone starts a backup "at top priority so it finishes faster".
- the producer was on the same CPU, so it got delayed too, stamped its messages late, and they looked fresh. We moved it to another CPU

### Message delay <!-- D2.5 -->

The producer writes the send time inside each message. When `recvfrom` returns, our BPF code reads it from the received bytes. Calm: half the messages arrive within 45 µs. With the hog: half took 546 µs or more, the worst 2.5 ms. (Not possible for shm, there's no syscall per message, so we leave it out instead of printing a fake 0.)

### Page faults and memory <!-- D2.4 -->

Minor/major faults and RSS. We can't read `/proc`, and the kernel only reports memory when it changes, so we read it with a BPF task iterator.

### Also

Several PIDs, child processes, `-i/-d/-o/-v/-q`, a ring-buffer alert for every wait over 1 ms (with the culprit), scenario scripts and plots. Overhead at 20,000 msg/s: our observer **1.34×** the CPU of the program alone, `bpftrace` 2.07×, `strace` **5.24×**.

## 4. Pitwall: from numbers to "fixed"

Graphs still need a kernel expert, so Pitwall does that part: it learns what's normal (first 30 s), speaks up only after 3 bad seconds in a row, says in one sentence what and who, applies one safe fix that can be undone (move to a quiet CPU, lower priority, limit CPU), then **proves** it with before/after numbers.

![Pitwall status page](docs/img/status-page.png)

A real recorded run: at 40 s `backup-job` starts on the consumer's CPU and the wait jumps from ~3 to **290 ms per second**. At 42 s Pitwall says _"waits 337 ms/s because `backup-job` shares its CPU. Fix: move to idle CPU 22"_ and does it. 10 s later: _"Fixed. CPU wait 290 ms -> 3.1 ms (94x faster)."_

![Message delay and CPU wait during the recorded run](docs/img/feed-scenario-latency.svg)

([observer output](artifacts/results/scenarios/noisy-neighbor-observer.json), [Pitwall output](artifacts/results/scenarios/noisy-neighbor-pitwall.txt))

It took three tries:

1. Pitwall alarmed _before_ the backup started. It was right: our own recording script was polling on that CPU! Its 60 s cooldown then hid the real `backup-job` alarm. Fix: a _new_ culprit always gets through.
2. It fixed it but said "no change": its "before" window was mostly calm. Fix: "before" starts where the problem starts.
3. Worked.

## 5. The last day

Rechecking before sending, we found the results came from an early observer, and market-data showed `interval_ms: 0`: we started the clock _after_ reading memory sizes, which took longer than the whole 2 ms run. We fixed it and recollected everything with one script (`tools/collect-results.sh`, ~8 min).

## 6. How we used AI

- **The six TODOs we wrote ourselves**, to really understand the observer first.
- **For the extras we used AI coding agents** (Claude Code and Antigravity) to go further and faster, and to build our own idea.
- To trust them we built a pipeline: a task card per feature, **tests locked before the code** (a script refuses to close a task if a test changed without a reason), and all tests + style checks before "done". Everything needing root we ran ourselves.
- The tests caught AI mistakes: it expected 100 sleeps/s (the kernel said 200, our test program sleeps twice per step) and a normal hog to slow the consumer (EEVDF says no).
- In Pitwall, Claude can optionally reword an alarm. It never decides anything, and if it invents a number or a name we drop its sentence.

## 7. How to run it

Ubuntu with `clang`, `llvm`, `libbpf-dev`, `bpftool`, Bazel and a kernel with BTF.

```bash
./build_and_run.sh              # build, collect fresh results (sudo, ~8 min), graphs, demo
./build_and_run.sh --no-root    # build + offline demo only
```

New output goes into `results/`, so `artifacts/results/` is never touched.
