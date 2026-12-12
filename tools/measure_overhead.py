#!/usr/bin/env python3
"""Measure observer overhead vs baseline, strace -c, and bpftrace on a paced net feed (D5.1)."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PRODUCER = ROOT / "bazel-bin" / "feed" / "feed-net-producer"
CONSUMER = ROOT / "bazel-bin" / "market-data" / "md-net-consumer"
OBSERVER = ROOT / "bazel-bin" / "observer" / "observer"
DATA_FILE = ROOT / "market-data" / "updates__10k.txt"

_BPFTRACE_PROG = (
    "tracepoint:raw_syscalls:sys_enter /pid == cpid/ { "
    "@start[tid] = nsecs; @calls = count(); } "
    "tracepoint:raw_syscalls:sys_exit /pid == cpid && @start[tid]/ { "
    "@dur_us = stats((nsecs - @start[tid]) / 1000); delete(@start[tid]); } "
    "tracepoint:syscalls:sys_enter_recvfrom /pid == cpid/ { @rstart[tid] = nsecs; } "
    "tracepoint:syscalls:sys_exit_recvfrom /pid == cpid && @rstart[tid]/ { "
    "@recv_us = stats((nsecs - @rstart[tid]) / 1000); delete(@rstart[tid]); }"
)


def _wait_for_port_12026(timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with open("/proc/net/tcp", encoding="utf-8") as fh:
                for line in fh:
                    if ":2EFA " in line and " 0A " in line:
                        return
        except OSError:
            pass
        time.sleep(0.02)
    raise RuntimeError("timed out waiting for feed-net-producer on port 12026")


def _as_user_prefix() -> list[str]:
    sudo_user = os.environ.get("SUDO_USER")
    if os.geteuid() == 0 and sudo_user:
        return ["sudo", "-u", sudo_user]
    return []


def _parse_strace_recv_us(stderr_text: str) -> str:
    for line in stderr_text.splitlines():
        if line.strip().endswith("recvfrom"):
            parts = line.split()
            if len(parts) >= 4:
                return f"{parts[2]} µs/call ({parts[3]} calls)"
    return "n/a"


def _parse_observer_stats(jsonl_path: Path) -> tuple[float | None, str]:
    cpu_ms: float | None = None
    recv_us = 0.0
    recv_calls = 0
    for raw in jsonl_path.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        rec = json.loads(raw)
        if rec.get("event") != "sample":
            continue
        if isinstance(rec.get("cpu_time_ms"), (int, float)):
            cpu_ms = float(rec["cpu_time_ms"])
        for sc in rec.get("syscalls_top") or []:
            if sc.get("name") == "recvfrom":
                recv_us += float(sc.get("total_us", 0))
                recv_calls += int(sc.get("count", 0))
    if recv_calls > 0:
        return cpu_ms, f"{recv_us / recv_calls:.1f} µs/call ({recv_calls} calls)"
    return cpu_ms, "n/a"


def _parse_bpftrace_stats(stdout_text: str) -> str:
    m = re.search(r"@recv_us:\s*count\s+(\d+),\s+(?:average|avg)\s+(\d+)", stdout_text)
    if m:
        return f"{m.group(2)} µs/call ({m.group(1)} calls)"
    m2 = re.search(r"@dur_us:\s*count\s+(\d+),\s+(?:average|avg)\s+(\d+)", stdout_text)
    if m2:
        return f"{m2.group(2)} µs/call ({m2.group(1)} calls)"
    return "n/a"


def run_mode(mode: str, *, rate: int, duration: int) -> dict[str, str]:
    prod_cmd = [
        *_as_user_prefix(),
        str(PRODUCER),
        "--rate",
        str(rate),
        "--duration",
        str(duration),
        "--file",
        str(DATA_FILE),
        "--loop",
    ]
    prod = subprocess.Popen(
        prod_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    tmp_file: Path | None = None
    err_file: Path | None = None
    try:
        _wait_for_port_12026()
        with tempfile.NamedTemporaryFile(suffix=".err", delete=False) as ef:
            err_file = Path(ef.name)
        t0 = time.monotonic()

        with open(err_file, "wb") as err_fh:
            if mode == "none":
                proc = subprocess.Popen(
                    [str(CONSUMER)], stdout=subprocess.DEVNULL, stderr=err_fh
                )
                _, status, ru = os.wait4(proc.pid, 0)
                wall = time.monotonic() - t0
                total_cpu_ms = (ru.ru_utime + ru.ru_stime) * 1000.0
                detail = "no syscall tracing"
                cons_cpu_ms = total_cpu_ms
                tracer_cpu_ms = 0.0
            elif mode == "strace":
                with tempfile.NamedTemporaryFile(suffix=".strace", delete=False) as tf:
                    tmp_file = Path(tf.name)
                proc = subprocess.Popen(
                    ["strace", "-c", "-o", str(tmp_file), str(CONSUMER)],
                    stdout=subprocess.DEVNULL,
                    stderr=err_fh,
                )
                _, status, ru = os.wait4(proc.pid, 0)
                wall = time.monotonic() - t0
                stderr_text = tmp_file.read_text(encoding="utf-8", errors="replace")
                total_cpu_ms = (ru.ru_utime + ru.ru_stime) * 1000.0
                cons_cpu_ms = total_cpu_ms
                tracer_cpu_ms = 0.0
                detail = _parse_strace_recv_us(stderr_text)
            elif mode == "observer":
                with tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False) as tf:
                    tmp_file = Path(tf.name)
                proc = subprocess.Popen(
                    [str(OBSERVER), "-i", "1000", "-o", str(tmp_file), "--", str(CONSUMER)],
                    stdout=subprocess.DEVNULL,
                    stderr=err_fh,
                )
                _, status, ru = os.wait4(proc.pid, 0)
                wall = time.monotonic() - t0
                total_cpu_ms = (ru.ru_utime + ru.ru_stime) * 1000.0
                obs_cons_cpu, detail = _parse_observer_stats(tmp_file)
                cons_cpu_ms = obs_cons_cpu if obs_cons_cpu is not None else total_cpu_ms
                tracer_cpu_ms = max(0.0, total_cpu_ms - cons_cpu_ms)
            elif mode == "bpftrace":
                with tempfile.NamedTemporaryFile(suffix=".bt", delete=False) as tf:
                    tmp_file = Path(tf.name)
                proc = subprocess.Popen(
                    ["bpftrace", "-q", "-o", str(tmp_file), "-e", _BPFTRACE_PROG, "-c", str(CONSUMER)],
                    stdout=subprocess.DEVNULL,
                    stderr=err_fh,
                )
                _, status, ru = os.wait4(proc.pid, 0)
                wall = time.monotonic() - t0
                out_text = tmp_file.read_text(encoding="utf-8", errors="replace")
                total_cpu_ms = (ru.ru_utime + ru.ru_stime) * 1000.0
                cons_cpu_ms = total_cpu_ms
                tracer_cpu_ms = 0.0
                detail = _parse_bpftrace_stats(out_text)
            else:
                raise ValueError(f"unknown mode: {mode}")

        rc = os.waitstatus_to_exitcode(status)
        if rc != 0:
            err_tail = err_file.read_text(encoding="utf-8", errors="replace").strip()[-300:]
            raise RuntimeError(f"mode {mode!r} failed with exit code {rc}: {err_tail}")
        p_out, _ = prod.communicate(timeout=10)
        sent_rate = f"{rate}/s"
        try:
            pdata = json.loads(p_out.strip().splitlines()[-1])
            sent_rate = f"{pdata['sent']} msgs ({pdata['rate']:.0f}/s)"
        except (IndexError, ValueError, KeyError):
            pass

        return {
            "mode": mode,
            "rc": str(rc),
            "wall_s": f"{wall:.3f}",
            "total_cpu_ms": f"{total_cpu_ms:.1f}",
            "cons_cpu_ms": f"{cons_cpu_ms:.1f}",
            "tracer_cpu_ms": f"{tracer_cpu_ms:.1f}" if mode == "observer" else "included",
            "cpu_pct": f"{total_cpu_ms / (wall * 10):.2f}%",
            "throughput": sent_rate,
            "recv_latency": detail,
        }
    finally:
        if prod.poll() is None:
            prod.terminate()
            prod.wait(timeout=2)
        if tmp_file is not None and tmp_file.exists():
            tmp_file.unlink()
        if err_file is not None and err_file.exists():
            err_file.unlink()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure Pitwall observer overhead")
    parser.add_argument("--rate", type=int, default=20000, help="feed messages/s (default 20000)")
    parser.add_argument("--duration", type=int, default=3, help="run duration in s (default 3)")
    args = parser.parse_args(argv)

    modes = ["none", "strace"]
    if os.geteuid() == 0:
        modes.append("observer")
        if shutil.which("bpftrace"):
            modes.append("bpftrace")
    else:
        print("Note: running without root; skipping observer and bpftrace (run with sudo for all 4).", flush=True)

    rows = []
    for idx, m in enumerate(modes, 1):
        print(f"[{idx}/{len(modes)}] running {m} ({args.duration}s)...", file=sys.stderr, flush=True)
        rows.append(run_mode(m, rate=args.rate, duration=args.duration))
    print("| tracer | wall (s) | consumer+tracer CPU (ms) | CPU % | throughput | recvfrom / syscall latency |")
    print("| --- | --- | --- | --- | --- | --- |")
    for r in rows:
        cpu_str = f"{r['total_cpu_ms']} (cons {r['cons_cpu_ms']}, obs {r['tracer_cpu_ms']})" if r["mode"] == "observer" else r["total_cpu_ms"]
        print(f"| {r['mode']} | {r['wall_s']} | {cpu_str} | {r['cpu_pct']} | {r['throughput']} | {r['recv_latency']} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
