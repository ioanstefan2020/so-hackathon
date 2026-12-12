"""Deterministic generator of C1 observer JSONL fixture streams."""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path
from typing import Any

TARGET_PID = 4242
CULPRIT_PID = 4411
CULPRIT_COMM = "backup-job"
BASE_TS = 1765300000
DEFAULT_OUT = Path(__file__).resolve().parent / "samples"


def _calm_sample(rng: random.Random, sec: int, *, rss_bytes: int = 16_777_216) -> dict[str, Any]:
    ts = BASE_TS + sec
    recv_cnt = 1000 + rng.randint(-15, 15)
    clk_cnt = 2000 + rng.randint(-30, 30)
    write_cnt = 2000 + rng.randint(-30, 30)
    b1 = 34 + rng.randint(0, 6)
    b2 = rng.randint(2, 6)
    b0 = max(1, recv_cnt + clk_cnt + write_cnt - b1 - b2)
    hist = [b0, b1, b2, 0, 0]
    total = sum(hist)
    delay = round(0.35 + rng.uniform(-0.1, 0.25), 2)
    vol = 990 + rng.randint(-20, 20)
    invol = rng.randint(2, 7)
    p50 = 18 + rng.randint(-2, 3)
    p99 = 40 + rng.randint(-5, 10)
    minor_pf = rng.randint(0, 1)
    return {
        "v": 1,
        "timestamp": ts,
        "ts_ms": ts * 1000,
        "event": "sample",
        "pid": TARGET_PID,
        "interval_ms": 1000,
        "syscall_count": total,
        "syscall_errors": 0,
        "unmatched_exits": 1 if sec == 0 else 0,
        "start_failures": 0,
        "syscall_duration_histogram": hist,
        "syscalls_top": [
            {
                "name": "recvfrom",
                "nr": 45,
                "count": recv_cnt,
                "errors": 0,
                "total_us": 4100 + rng.randint(-200, 200),
                "max_us": 28 + rng.randint(0, 12),
            },
            {
                "name": "write",
                "nr": 1,
                "count": write_cnt,
                "errors": 0,
                "total_us": 2600 + rng.randint(-150, 150),
                "max_us": 19 + rng.randint(0, 8),
            },
            {
                "name": "clock_gettime",
                "nr": 228,
                "count": clk_cnt,
                "errors": 0,
                "total_us": 850 + rng.randint(-50, 50),
                "max_us": 4 + rng.randint(0, 3),
            },
        ],
        "cpu_time_ms": (sec + 1) * 120,
        "cpu_percent": round(11.5 + rng.uniform(-0.8, 0.8), 2),
        "context_switches": vol + invol,
        "voluntary_switches": vol,
        "involuntary_switches": invol,
        "runnable_delay_ms": delay,
        "runnable_delay_histogram_us": [vol + invol - 15, 13, 2, 0, 0],
        "off_cpu_blocked_ms": round(880.0 - delay, 2),
        "off_cpu_runnable_ms": delay,
        "cpu_migrations": rng.randint(0, 1),
        "page_faults": minor_pf,
        "minor_page_faults": minor_pf,
        "major_page_faults": 0,
        "rss_bytes": rss_bytes,
        "wait_culprits": [],
        "msg": {
            "count": recv_cnt,
            "p50_us": p50,
            "p99_us": p99,
            "max_us": p99 + rng.randint(15, 45),
            "stale_ratio": 0.0,
        },
        "threads": 2,
    }


def _gen_calm(rng: random.Random) -> list[dict[str, Any]]:
    return [_calm_sample(rng, sec) for sec in range(120)]


def _gen_noisy_neighbor(rng: random.Random) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for sec in range(100):
        row = _calm_sample(rng, sec)
        if 40 <= sec < 70:
            wait = round(295.0 + rng.uniform(-25.0, 35.0), 2)
            invol = 280 + rng.randint(-30, 50)
            row["involuntary_switches"] = invol
            row["context_switches"] = row["voluntary_switches"] + invol
            row["runnable_delay_ms"] = wait
            row["off_cpu_runnable_ms"] = wait
            row["off_cpu_blocked_ms"] = round(max(10.0, 880.0 - wait), 2)
            row["runnable_delay_histogram_us"] = [800, 120, 180, 95, 12]
            row["wait_culprits"] = [
                {
                    "pid": CULPRIT_PID,
                    "comm": CULPRIT_COMM,
                    "cpu": 3,
                    "wait_ms": round(wait * 0.94, 2),
                }
            ]
            row["msg"] = {
                "count": row["msg"]["count"],
                "p50_us": 140 + rng.randint(-15, 25),
                "p99_us": 3050 + rng.randint(-200, 350),
                "max_us": 4700 + rng.randint(-200, 600),
                "stale_ratio": round(0.038 + rng.uniform(0.0, 0.012), 4),
            }
            if sec % 5 == 0:
                ts = BASE_TS + sec
                sw_ts_ms = ts * 1000 - 250
                rows.append(
                    {
                        "v": 1,
                        "timestamp": sw_ts_ms // 1000,
                        "ts_ms": sw_ts_ms,
                        "event": "slow_wait",
                        "pid": TARGET_PID,
                        "tid": TARGET_PID,
                        "cpu": 3,
                        "wait_us": 2900 + rng.randint(-200, 500),
                        "culprit": {"pid": CULPRIT_PID, "comm": CULPRIT_COMM},
                    }
                )
        rows.append(row)
    return rows


def _gen_syscall_storm(rng: random.Random) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for sec in range(70):
        row = _calm_sample(rng, sec)
        if sec >= 40:
            storm_writes = 115_000 + rng.randint(-4000, 4000)
            b0 = storm_writes + 4000
            b1 = 900 + rng.randint(0, 150)
            b2 = 25 + rng.randint(0, 10)
            row["syscall_duration_histogram"] = [b0, b1, b2, 0, 0]
            row["syscall_count"] = b0 + b1 + b2
            row["cpu_percent"] = round(74.0 + rng.uniform(-3.0, 4.0), 2)
            row["syscalls_top"] = [
                {
                    "name": "write",
                    "nr": 1,
                    "count": storm_writes,
                    "errors": 0,
                    "total_us": 345_000 + rng.randint(-15_000, 15_000),
                    "max_us": 18 + rng.randint(0, 6),
                },
                *row["syscalls_top"][:1],
            ]
            p99 = 850 + rng.randint(-50, 90)
            row["msg"]["p99_us"] = p99
            row["msg"]["max_us"] = p99 + rng.randint(120, 400)
        rows.append(row)
    return rows


def _gen_fsync_storm(rng: random.Random) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for sec in range(70):
        row = _calm_sample(rng, sec)
        if sec >= 40:
            fsyncs = 950 + rng.randint(-50, 50)
            b0 = 4200 + rng.randint(-50, 50)
            b1 = 80
            b2 = 280
            b3 = fsyncs - 60
            b4 = 60
            row["syscall_duration_histogram"] = [b0, b1, b2, b3, b4]
            row["syscall_count"] = b0 + b1 + b2 + b3 + b4
            row["off_cpu_blocked_ms"] = round(720.0 + rng.uniform(-30.0, 30.0), 2)
            row["syscalls_top"] = [
                {
                    "name": "fsync",
                    "nr": 74,
                    "count": fsyncs,
                    "errors": 0,
                    "total_us": 640_000 + rng.randint(-25_000, 25_000),
                    "max_us": 12_500 + rng.randint(-500, 1500),
                },
                *row["syscalls_top"][:2],
            ]
            row["msg"] = {
                "count": row["msg"]["count"],
                "p50_us": 420 + rng.randint(-30, 40),
                "p99_us": 3900 + rng.randint(-200, 400),
                "max_us": 13_000 + rng.randint(-500, 1000),
                "stale_ratio": round(0.058 + rng.uniform(0.0, 0.015), 4),
            }
        rows.append(row)
    return rows


def _gen_page_fault_storm(rng: random.Random) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    rss = 16_777_216
    for sec in range(70):
        if sec >= 40:
            rss += 4_194_304
        row = _calm_sample(rng, sec, rss_bytes=rss)
        if sec >= 40:
            minor = 7200 + rng.randint(-400, 400)
            major = rng.randint(15, 45)
            row["minor_page_faults"] = minor
            row["major_page_faults"] = major
            row["page_faults"] = minor + major
            row["msg"] = {
                "count": row["msg"]["count"],
                "p50_us": 95 + rng.randint(-10, 15),
                "p99_us": 1950 + rng.randint(-150, 250),
                "max_us": 3400 + rng.randint(-200, 400),
                "stale_ratio": round(0.025 + rng.uniform(0.0, 0.01), 4),
            }
        rows.append(row)
    return rows


def _gen_migration_jitter(rng: random.Random) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for sec in range(70):
        row = _calm_sample(rng, sec)
        if sec >= 40:
            row["cpu_migrations"] = 480 + rng.randint(-40, 60)
            row["runnable_delay_ms"] = round(42.0 + rng.uniform(-5.0, 8.0), 2)
            row["off_cpu_runnable_ms"] = row["runnable_delay_ms"]
            row["msg"] = {
                "count": row["msg"]["count"],
                "p50_us": 85 + rng.randint(-10, 15),
                "p99_us": 1650 + rng.randint(-150, 200),
                "max_us": 2900 + rng.randint(-200, 300),
                "stale_ratio": round(0.015 + rng.uniform(0.0, 0.008), 4),
            }
        rows.append(row)
    return rows


def _gen_startup_faults(rng: random.Random) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    rss = 8_388_608
    for sec in range(60):
        if sec < 3:
            rss += 2_097_152
        row = _calm_sample(rng, sec, rss_bytes=rss)
        if sec < 3:
            minor = 2400 + rng.randint(-100, 100)
            major = rng.randint(5, 15)
            row["minor_page_faults"] = minor
            row["major_page_faults"] = major
            row["page_faults"] = minor + major
        rows.append(row)
    return rows


GENERATORS = {
    "calm.jsonl": _gen_calm,
    "noisy-neighbor.jsonl": _gen_noisy_neighbor,
    "syscall-storm.jsonl": _gen_syscall_storm,
    "fsync-storm.jsonl": _gen_fsync_storm,
    "page-fault-storm.jsonl": _gen_page_fault_storm,
    "migration-jitter.jsonl": _gen_migration_jitter,
    "startup-faults.jsonl": _gen_startup_faults,
}


def generate_all(out_dir: Path = DEFAULT_OUT) -> list[Path]:
    """Write all deterministic sample JSONL files to out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for idx, (filename, fn) in enumerate(GENERATORS.items()):
        rng = random.Random(1000 + idx)
        rows = fn(rng)
        path = out_dir / filename
        text = "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows)
        path.write_text(text, encoding="utf-8")
        written.append(path)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate C1 fixture samples")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output directory")
    args = parser.parse_args(argv)
    paths = generate_all(args.out)
    for p in paths:
        print(p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
