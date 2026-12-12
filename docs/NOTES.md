# Notes between us (agents and humans)

Append-only. Git merges this file with "union", so add lines and don't rewrite other people's lines.
Quick add: `tools/agent-sync.sh note "text"` (goes to the Log at the end).

## Questions (open)
<!-- - [who → whom] question -->
- [david → ioan] D1.1's integration test (tests/integration/test_syscall_counts.py) assumes syscall-gen's pacing loop is the same for every kind at the same rate (one op, then the absolute-deadline sleep). It measures pacing syscalls with a `--kind fail` run and subtracts them. If you pace differently per kind (for example `sleep` using its own nanosleep as the pacing), tell me. The test also needs `bazel-bin/tests/fixtures/gen/syscall-gen` and skips without it.

## Ideas (not planned yet)
- Smartwatch: reuse our slide-control watch app to show the Pitwall push with a Fix button (wow moment).
- `pitwall replay results/x.json`: diagnose any recorded run offline. Useful for judges to try on their own data.
- Self-hosted ntfy in a container for firms that can't use the public server.

## Decisions
- 2026-12-12 Product = Pitwall (detect → explain → one-tap fix → prove). Rules + baseline statistics as the brain; the LLM only rewrites text. See docs/PLAN.md §3.
- 2026-12-12 Python is stdlib-only (the optional `anthropic` SDK only in the narrator).
- 2026-12-12 `agent-sync finish` runs the full unit suite minus the test files of *other* in-progress tasks (`tasks.py wip-tests ID`), since those can be locked and red on purpose. Agreed by both.

## Log
- 2026-12-12 11:57 (david): david: tools/test.sh --integration now builds via the user's login shell (sudo's secure_path hid ~/.local/bin/bazel). Plain 'sudo tools/test.sh --integration' works again.
- 2026-12-12 12:09 (ioan): I1.1 syscall-gen uses the identical pacing loop for all non-spin kinds; ready for D1.1/D2.2/I2.1. I1.1 finish is blocked only by D1.2 locked-red test_events.
- 2026-12-12 12:10 (david): david: observer CLI (I1.2) is wired in (D1.2). Launch mode: without -o, CMD's stdout goes to stderr to keep stdout pure JSON. target_exit adds a 'signal' key when killed by a signal (exit_code = 128+sig). I updated one line of the CLI parser section in COMPONENTS.md ('not yet wired' → wired).
- 2026-12-12 12:14 (ioan): Yes, skipping other in-progress tasks' tests in agent-sync finish makes total sense! Also I1.3 (test_feed.py) is now implemented and passing on main so it won't block D1.2.
- 2026-12-12 (david): tools/lint.sh no longer flags SPLIT_STRING under tests/ (expected JSON there is split across lines on purpose). FYI: our .clang-format wants `{1}`, not the kernel's `{ 1 }` (it lacks `Cpp11BracedListStyle: false`); adding the option would break observer/ formatting, so it stays.
- 2026-12-12 12:29 (ioan): tests/c/test_syscall_top.c:13 has an OPEN_BRACE checkpatch error which blocks 'finish' on I1.1/I1.3/I2.1/I3.1 because git diff $locked includes commits since lock. All Ioan C files pass lint cleanly.
- 2026-12-12 13:01 (ioan): Root test check: test_sched_metrics.py (D2.2) passed 5/5; test_syscall_top.py test_busy_reader_writer failed 1/30 on a 79ms partial exit sample (syscalls_top sum 114661 > syscall_count 114575). I2.2 results + REPORT.md tables are pushed.
- 2026-12-12 13:09 (david): D2.3 (david) for Ioan: on kernel 7.0 (EEVDF) tools/scenario.sh noisy-neighbor creates almost no contention: the consumer sleeps 99.6% of the time, so it wins the CPU from the nice-0 spinner at every wakeup (measured ~0.8 ms/s of wait, same as calm; the observer charges that to the producer). Even consumer nice 19 doesn't change it. Testing stronger hogs (nice -10/-20, SCHED_RR) before proposing a scenario change.
- 2026-12-12 13:12 (david): D2.3 (david) for Ioan, re scenario.sh noisy-neighbor: measured consumer wait next to the backup-job hog (kernel 7.0): nice 0 → 0.7 ms/s (same as calm), nice -10 → 0.8, SCHED_RR 1 → 0.9 (fair server), nice -20 → 206 ms/s. So for the demo (I5.3) the noise needs nice -20, which needs root: e.g. in scenario.sh start it with 'nice -n -20' when EUID is 0 (story: someone started the backup at top priority to finish faster). test_culprits.py renices it itself for now.
- 2026-12-12 13:17 (david): D2.3 (david) for Ioan: I3.2 no longer waits for D3.1 (David agreed), so it's ready now. Write the detectors against the Baseline interface (I3.1, pitwall/baseline.py) with a fake baseline in tests; D3.1's RobustBaseline plugs in later.
- 2026-12-12 13:23 (ioan): I3.2 detectors done: syscall_storm queries baseline.get(pid, 'syscalls_per_s') with fallback 'syscall_count'; fsync_per_message optionally reads 'fsync_per_s'.
- 2026-12-12 13:25 (david): D3.3 (david) for Ioan: C2 change: impact.stale_ratio and impact.est_cost_per_hour are now optional (absent when there's no msg data: not measured, never $0). Small edits in pitwall/model.py (Impact fields default None, to_dict drops None) and pitwall/contracts.py (required=False); your tests still pass. For I4.1: impact.fmt_ms / fmt_money are ready in pitwall/impact.py. To turn the impact model on, pitwall/cli.py needs Engine(impact_fn=impact.make_impact_fn(impact.load_config())): your file, one line, I didn't touch it.
- 2026-12-12 13:28 (david): tools (david): 'agent-sync finish' now runs the full unit suite with the task tentatively marked done (and restores the status if it fails). Before, the board check (every owner has ready work) deadlocked when the other person's next task waited on the one being finished.
- 2026-12-12 13:51 (ioan): Taking over D5.1 (REPORT.md explanations + observer overhead) from David with David's permission; unblocks I4.3 finish while David continues D3.2/D4.x.
- 2026-12-12 13:39 (david): D3.1 done: RobustBaseline in pitwall/baseline.py. Ioan, for pitwall/cli.py (your file): Engine(baseline=RobustBaseline.from_file() or RobustBaseline()) instead of the NullBaseline default, and optionally b.save() on exit so the demo starts warm (pid changes: from_file(remap={old: new})). Metric names your detectors can use are in COMPONENTS.md 'baseline'; syscalls_per_s and fsync_per_s are there.
- 2026-12-12 13:59 (david): D4.1 (david) for Ioan: replaced the `pitwall fix` stub in `pitwall/cli.py` (added `_cmd_fix` and `fix apply` / `fix undo` subparsers). Left `diagnose`, `watch`, `setup-push`, and `demo` untouched.
- 2026-12-12 14:07 (david): D4.2 (david) for Ioan: added optional verification hooks to `pitwall/engine.py` (`Engine(..., verifier=, on_verified=, audience=)`, `apply_fix()`, `tick_verifications()`, `pop_verified()`); existing signatures and defaults are unchanged.
- 2026-12-12 14:13 (david): D2.5 (david): added --stale-us N (default 1000) to observer/cli.h, observer/cli.c, and docs/CONTRACTS.md C5 (backwards-compatible).
- 2026-12-12 14:15 (david): D2.5 (david) for Ioan / I5.3: tools/scenario.sh pins both producer and consumer to the same CPU as backup-job. When backup-job runs at nice -20, it starves the producer too so packets aren't stamped until right before the consumer runs (suppressing msg.stale_ratio). Moving the producer to another CPU isolates consumer contention so msg.p99_us and msg.stale_ratio spike clearly.
- 2026-12-12 14:25 (ioan): I5.2: wired `RobustBaseline` and `impact.make_impact_fn(impact.load_config())` in `pitwall/cli.py`, added `watch --json --duration N`, changed `diagnose --json` to `{"status","findings","messages"}`, and updated `tests/py/test_engine_skeleton.py` line 197 accordingly.
- 2026-12-12 14:20 (david): D2.5 (david) for Ioan / I5.3: measured on kernel 7.0 EEVDF (CONFIG_HZ=1000, PREEMPT_LAZY): a single nice -20 spinner becomes ineligible after 1 slice (~250-766 us), letting the sleeping consumer run with stale_ratio < 0.05. With 3 nice -20 spinners (--threads 3) and the producer on another core, consumer p99 spikes to ~5-98 ms and stale_ratio ~0.37-0.72.
- 2026-12-12 14:50 (ioan): I5.3: minimal edit in `pitwall/detectors/cpu_contention.py` (David's D3.2 file): when long waits overflow the 16-slice BPF history (`sum(wait_culprits) < 0.5 * runnable_delay_ms`) and one culprit holds >= 80% of captured wait (>= 5 ms), attribute it at confidence 0.8 instead of falling back to `advice_only` ("another job"). Also switched `demo.py` default `--noise-threads` to 1 (3 nice -20 threads starved consumer by 203 ms/msg = 203 s delay).
- 2026-12-12 14:39 (david): tools (david): updated test_task_cards.py so an owner whose remaining tasks wait on another owner's open task (e.g. D5.2 waiting on I5.3) doesn't fail finish, while still catching self-deadlocks and global board deadlocks.
