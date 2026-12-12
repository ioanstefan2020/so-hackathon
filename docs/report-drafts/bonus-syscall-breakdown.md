# Bonus: per-syscall breakdown (`syscalls_top`): draft for REPORT.md (D2.1)

**What.** Every sample line now says *which* syscalls the process made, not only how many. It lists the top 8 by time spent inside the kernel in that interval, each with its count, how many failed, the total time and the single slowest call.

**How.** When a syscall returns, the BPF program adds to a per-CPU hash keyed by (process, syscall number): count, errors, total time and longest call. Each interval, user space reads the map, subtracts the previous totals, sorts by total time and keeps 8. Names come from the kernel's x86_64 syscall table (`asm/unistd_64.h`), turned into a header at build time. The longest call has to be "per interval", but a running maximum can't be split by subtraction. So the kernel side tags each maximum with an interval number that user space advances every round, and only this interval's maxima are reported.

**Example** (`syscall-gen --kind fsync --rate 50`, 1 s interval):

```json
"syscalls_top":[{"name":"clock_nanosleep","nr":230,"count":50,"errors":0,"total_us":997858,"max_us":20870},
                {"name":"write","nr":1,"count":50,"errors":0,"total_us":1328,"max_us":80},
                {"name":"fsync","nr":74,"count":50,"errors":0,"total_us":75,"max_us":2}]
```

Reading it: the program spends almost all its kernel time *sleeping* on purpose (pacing). The 50 writes cost 1.3 ms, and the 50 fsyncs only 75 µs, because `/tmp` is in RAM (tmpfs) on this machine, so there's nothing to flush. On a real disk, `fsync` jumps to the top. The breakdown makes that difference visible without changing the program.

**Insight for the IPC comparison:** TODO (fill in from the `results/` runs once I2.2 has collected them). Which syscalls dominate for shm vs. unix vs. net consumers: expected futex/poll-style waiting for shm, recvfrom/read for sockets. Quote the numbers.
