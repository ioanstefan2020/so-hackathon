# Bonus: scheduler metrics (CPU time, switches, runnable delay, off-CPU split, migrations): draft for REPORT.md (D2.2)

**What.** Every sample line also says how the process used the CPU in that interval:
- `cpu_time_ms` / `cpu_percent`: how long its threads ran.
- `voluntary_switches` / `involuntary_switches`: how often a thread gave up the CPU itself (sleep, I/O, a lock) vs. was taken off while it still wanted to run.
- `runnable_delay_ms` and its histogram: how long its threads were ready to run but waited for a CPU.
- `off_cpu_blocked_ms` / `off_cpu_runnable_ms`: off-CPU time split by why.
- `cpu_migrations`: moves to another CPU.
- `threads`: live threads.

**How.** Four scheduler tracepoints (`sched_switch`, `sched_wakeup`, `sched_wakeup_new`, `sched_migrate_task`, BTF versions, so the program can read `task->tgid` and filter by process) drive a small per-thread state machine in the kernel:
- A thread switched out while still runnable (`prev_state == TASK_RUNNING`) was preempted: an involuntary switch, and it starts waiting for a CPU.
- Any other switch-out is voluntary: the thread is blocked until a wakeup makes it runnable.
- At switch-in, the wait that just ended goes into the totals and the histogram.

The state machine is one C function shared by the BPF program and the unit tests (`observer/sched_account.h`), so the tests check the exact code that runs in the kernel. That includes edge cases like a thread seen for the first time, a missed wakeup, and the clock going backwards.

One trap: a thread that never leaves its CPU never produces a switch-out, so counting CPU time only at switch-out reports 0% for the busiest program. User space therefore also adds, each interval, the slice each thread is running at that moment.

**Example** (`syscall-gen --kind sleep --rate 100`, 1 s interval):

```json
"cpu_time_ms":10,"cpu_percent":0.3,"context_switches":202,"voluntary_switches":200,"involuntary_switches":2,
"runnable_delay_ms":1.53,"runnable_delay_histogram_us":[139,63,0,0,0],
"off_cpu_blocked_ms":995.531,"off_cpu_runnable_ms":1.53,"cpu_migrations":4,"threads":1
```

Reading it:
- The program sleeps 200 times a second: syscall-gen's sleep op is a nanosleep, followed by a pacing nanosleep.
- Each sleep is one voluntary switch, and the observer counts exactly 200.
- It is off the CPU 99.5% of the time, almost all of it blocked by choice.
- When it wakes, it gets a CPU within 10 µs (139 waits) or 100 µs (63 waits).

**Noisy neighbour** (the integration test): two CPU-bound programs pinned to the same CPU. The observed one shows `cpu_percent` ≈ 50 and `runnable_delay_ms` ≈ 500 per second. Half its time it is ready to run but the other program holds the CPU, and `involuntary_switches` counts every time the scheduler swaps them. Alone on the CPU, the same program shows ≈ 100% and < 5 ms/s of delay. This is the signal Pitwall's CPU-contention detector uses, and D2.3 adds *who* held the CPU.

**Insight for the IPC comparison:** TODO (from the `results/` runs, I2.2). Expected:
- A busy-polling shm consumer: high `cpu_percent`, few voluntary switches.
- Socket consumers: low `cpu_percent`, one voluntary switch per blocking receive.

Quote the numbers.
