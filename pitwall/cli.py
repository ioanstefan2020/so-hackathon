"""Pitwall CLI entry point (`python3 -m pitwall ...`, contract C5)."""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from pitwall import impact
from pitwall.baseline import Baseline, RobustBaseline
from pitwall.channels.ntfy import (
    DEFAULT_SERVER,
    NtfyChannel,
    load_or_create_topic,
    subscribe_url,
)
from pitwall.channels.terminal import write_card
from pitwall.demo import (
    DEFAULT_AUTO_DELAY_S,
    DEFAULT_DURATION_S,
    DEFAULT_FIXTURE,
    DEFAULT_FIXTURE_PACE_S,
    DEFAULT_INTERVAL_MS,
    DEFAULT_NOISE_AT_S,
    DEFAULT_OBSERVER,
    DEFAULT_SCENARIO,
    DemoConfig,
    LiveSession,
    format_timeline,
    resolve_saved_push_topic,
    run_demo,
)
from pitwall.engine import Engine, EngineContext, diagnose_file, findings_to_dicts
from pitwall.fixer import (
    DEFAULT_JOURNAL_PATH,
    apply as apply_fix,
    plan as plan_fix,
    undo as undo_fix,
    undo_all as undo_all_fixes,
)
from pitwall.model import Finding
from pitwall.narrator import narrate
from pitwall.reader import ReaderStats, iter_records, read_observer
from pitwall.web import StatusServer


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pitwall", description="Pitwall kernel slowdown explainer")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging to stderr")
    sub = p.add_subparsers(dest="command", required=True)

    diag = sub.add_parser("diagnose", help="diagnose a recorded observer JSONL file")
    diag.add_argument("file", help="path to C1 JSONL recording")
    diag.add_argument("--json", action="store_true", help="print findings as JSON")
    diag.add_argument("--audience", choices=("trader", "ops", "dev"), default="ops")

    watch = sub.add_parser("watch", help="watch a live observer stream")
    watch.add_argument("--stdin", action="store_true", help="read C1 JSONL from stdin")
    watch.add_argument("--pid", type=int, help="target pid to attach observer to")
    watch.add_argument("--observer", default="bazel-bin/observer/observer", help="observer binary")
    watch.add_argument("--audience", choices=("trader", "ops", "dev"), default="ops")
    watch.add_argument("--json", action="store_true", help="print status, findings, and messages as JSON")
    watch.add_argument(
        "--duration",
        type=float,
        default=None,
        metavar="SEC",
        help="stop watching after SEC seconds",
    )
    watch.add_argument(
        "--push",
        nargs="?",
        const="__saved__",
        default=None,
        metavar="TOPIC",
        help="push alerts to ntfy topic (uses saved setup-push topic if omitted)",
    )
    watch.add_argument(
        "--ntfy-server",
        default=os.environ.get("PITWALL_NTFY_SERVER", DEFAULT_SERVER),
        help="ntfy server URL (default: https://ntfy.sh)",
    )
    watch.add_argument(
        "--web",
        type=int,
        default=None,
        metavar="PORT",
        help="serve projector status page on http://127.0.0.1:PORT",
    )
    watch.add_argument(
        "--auto-fix",
        action="store_true",
        help="automatically apply safe fixes when an actionable finding appears",
    )
    watch.add_argument(
        "--interval-ms",
        "-i",
        type=int,
        default=None,
        metavar="MS",
        help="observer sampling interval in ms (passed to observer -i)",
    )
    watch.add_argument(
        "--msg-layout",
        choices=("net", "unix"),
        default=None,
        help="enable per-message latency tracking in observer",
    )
    watch.add_argument("cmd", nargs=argparse.REMAINDER, help="optional '-- CMD...' to launch")

    setup_push = sub.add_parser("setup-push", help="create/show ntfy phone & watch push topic")
    setup_push.add_argument(
        "--server",
        default=os.environ.get("PITWALL_NTFY_SERVER", DEFAULT_SERVER),
        help="ntfy server URL (default: https://ntfy.sh)",
    )
    setup_push.add_argument("--new", action="store_true", help="generate a fresh random topic")

    fix = sub.add_parser("fix", help="apply or undo a fix (contract C4)")
    fix_sub = fix.add_subparsers(dest="fix_command", required=True)
    fix_apply = fix_sub.add_parser("apply", help="apply a finding's proposed fix")
    fix_apply.add_argument("finding", help="path to C2 finding JSON file")
    fix_apply.add_argument("--dry-run", action="store_true", help="validate and plan without modifying the system")
    fix_apply.add_argument("--journal", type=Path, default=DEFAULT_JOURNAL_PATH, help="path to actions journal")

    fix_undo = fix_sub.add_parser("undo", help="undo one applied fix by token, or --all")
    fix_undo_group = fix_undo.add_mutually_exclusive_group(required=True)
    fix_undo_group.add_argument("token", nargs="?", help="undo token returned by apply")
    fix_undo_group.add_argument("--all", action="store_true", help="undo all active fixes in reverse order")
    fix_undo.add_argument("--journal", type=Path, default=DEFAULT_JOURNAL_PATH, help="path to actions journal")

    demo = sub.add_parser("demo", help="run the one-command Pitwall stage demo")
    demo.add_argument("--dry-run", action="store_true", help="print the demo timeline and exit")
    demo.add_argument("--fixtures", action="store_true", help="replay noisy-neighbor.jsonl offline (dry-run fixer)")
    demo.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE, help="fixture JSONL path for --fixtures")
    demo.add_argument("--auto", action="store_true", help="apply the fix automatically after --auto-delay seconds")
    demo.add_argument("--auto-delay", type=float, default=DEFAULT_AUTO_DELAY_S, metavar="SEC")
    demo.add_argument("--pace", type=float, default=DEFAULT_FIXTURE_PACE_S, metavar="SEC", help="delay per sample in --fixtures")
    demo.add_argument("--web", type=int, default=None, metavar="PORT", help="status page port (default 8080 live, 0 fixtures)")
    demo.add_argument("--no-web", action="store_true", help="disable the local web status page")
    demo.add_argument(
        "--push",
        nargs="?",
        const="__saved__",
        default=None,
        metavar="TOPIC",
        help="push alerts to ntfy topic (uses saved topic if omitted)",
    )
    demo.add_argument("--no-push", action="store_true", help="disable ntfy push alerts")
    demo.add_argument(
        "--ntfy-server",
        default=os.environ.get("PITWALL_NTFY_SERVER", DEFAULT_SERVER),
        help="ntfy server URL (default: https://ntfy.sh)",
    )
    demo.add_argument("--audience", choices=("trader", "ops", "dev"), default="trader")
    demo.add_argument("--duration", type=int, default=DEFAULT_DURATION_S, metavar="SEC")
    demo.add_argument("--noise-at", type=int, default=DEFAULT_NOISE_AT_S, metavar="SEC")
    demo.add_argument("--noise-threads", type=int, default=1, metavar="N")
    demo.add_argument("--interval-ms", type=int, default=DEFAULT_INTERVAL_MS, metavar="MS")
    demo.add_argument("--cpu", type=int, default=None)
    demo.add_argument("--ipc", choices=("net", "unix", "shm"), default="net")
    demo.add_argument("--observer", type=Path, default=DEFAULT_OBSERVER)
    demo.add_argument("--scenario", type=Path, default=DEFAULT_SCENARIO)
    demo.add_argument("--json", action="store_true", help="print findings, actions, and messages as JSON")
    return p


def _make_engine(*, baseline: Baseline | None = None, audience: str = "ops") -> Engine:
    b = baseline if baseline is not None else RobustBaseline()
    cfg = impact.load_config()
    return Engine(
        baseline=b,
        impact_fn=impact.make_impact_fn(cfg),
        ctx=EngineContext(),
        audience=audience,
    )


def _build_report_json(findings: list[Finding], audience: str) -> dict[str, Any]:
    return {
        "status": "degraded" if findings else "ok",
        "findings": findings_to_dicts(findings),
        "messages": [narrate(f, audience=audience) for f in findings],
    }


def _cmd_diagnose(args: argparse.Namespace) -> int:
    path = Path(args.file)
    if not path.is_file():
        print(f"error: input file not found: {path}", file=sys.stderr)
        return 2
    try:
        stats = ReaderStats()
        eng = _make_engine(baseline=RobustBaseline(), audience=args.audience)
        findings = diagnose_file(path, engine=eng, stats=stats)
    except OSError as exc:
        print(f"error: cannot read '{path}': {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(_build_report_json(findings, args.audience), indent=2))
    elif not findings:
        print("All clear: no issues detected.")
    else:
        for f in findings:
            write_card(narrate(f, audience=args.audience))
    return 0


def _cmd_setup_push(args: argparse.Namespace) -> int:
    topic, created = load_or_create_topic(reset=args.new)
    url = subscribe_url(topic, server=args.server)
    status = "Created new" if created else "Using existing"
    print(f"{status} Pitwall push topic: {topic}")
    print(f"Subscribe URL (QR-able): {url}")
    print("Phone & smartwatch setup:")
    print("  1. Install the ntfy app (iOS/Android) and subscribe to the URL/topic above.")
    print("  2. Enable ntfy notifications in your smartwatch companion app to mirror alerts to your wrist.")
    print(f"  3. Run: python3 -m pitwall watch --push {topic} ...")
    qrencode = shutil.which("qrencode")
    if qrencode:
        proc = subprocess.run(
            [qrencode, "-t", "ANSIUTF8", url],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            print(proc.stdout, end="")
    return 0


def _make_push_channel(args: argparse.Namespace) -> NtfyChannel | None:
    if args.push is None:
        return None
    if args.push == "__saved__":
        topic, _ = load_or_create_topic()
    else:
        topic = args.push
    return NtfyChannel(topic, server=args.ntfy_server)


def _cmd_watch(args: argparse.Namespace) -> int:
    if args.duration is not None and (not math.isfinite(args.duration) or args.duration <= 0):
        print("error: --duration must be a positive number of seconds", file=sys.stderr)
        return 1

    if args.stdin:
        baseline: Baseline = RobustBaseline()
        records = iter_records(sys.stdin)
    else:
        cmd_tail = list(args.cmd)
        if cmd_tail and cmd_tail[0] == "--":
            cmd_tail = cmd_tail[1:]
        obs_args = [args.observer]
        if args.interval_ms is not None:
            obs_args.extend(["-i", str(args.interval_ms)])
        if args.msg_layout is not None:
            obs_args.extend(["--msg-layout", args.msg_layout])
        if args.duration is not None:
            obs_args.extend(["-d", str(max(1, int(math.ceil(args.duration))))])
        if args.pid is not None:
            obs_cmd = [*obs_args, str(args.pid)]
        elif cmd_tail:
            obs_cmd = [*obs_args, "--", *cmd_tail]
        else:
            print("error: watch needs --stdin, --pid PID, or -- CMD", file=sys.stderr)
            return 1
        baseline = RobustBaseline.from_file() or RobustBaseline()
        records = read_observer(obs_cmd)

    eng = _make_engine(baseline=baseline, audience=args.audience)
    push = _make_push_channel(args)
    web = StatusServer(port=args.web) if args.web is not None else None
    session = LiveSession(
        eng,
        audience=args.audience,
        push=push,
        web=web,
        auto_delay_s=0.0 if args.auto_fix else None,
        quiet=args.json,
    )
    session.start()
    if web is not None:
        print(f"Pitwall status page: {web.url}/", file=sys.stderr, flush=True)

    deadline = time.monotonic() + args.duration if args.duration is not None else None
    try:
        for rec in records:
            session.process_record(rec)
            session.maybe_auto_apply()
            if deadline is not None and time.monotonic() >= deadline:
                break
    except KeyboardInterrupt:
        pass
    except FileNotFoundError:
        print(f"error: observer binary not found: {args.observer}", file=sys.stderr)
        return 2
    finally:
        session.stop()
        close_fn = getattr(records, "close", None)
        if callable(close_fn):
            close_fn()

    if args.json:
        print(json.dumps(_build_report_json(session.findings, args.audience), indent=2))
    return 0


def _cmd_fix(args: argparse.Namespace) -> int:
    if args.fix_command == "apply":
        path = Path(args.finding)
        if not path.is_file():
            print(f"error: finding file not found: {path}", file=sys.stderr)
            return 2
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"error: cannot read finding '{path}': {exc}", file=sys.stderr)
            return 2
        if not isinstance(data, dict):
            print(f"error: finding '{path}' must be a JSON object", file=sys.stderr)
            return 2
        res = apply_fix(plan_fix(data), dry_run=args.dry_run, journal_path=args.journal)
        print(json.dumps(res.to_dict(), indent=2))
        return 0 if res.status in ("planned", "applied", "undone") else 3

    if args.fix_command == "undo":
        if args.all:
            results = undo_all_fixes(journal_path=args.journal)
            print(json.dumps([r.to_dict() for r in results], indent=2))
            return 3 if any(r.status == "failed" for r in results) else 0
        res = undo_fix(args.token, journal_path=args.journal)
        print(json.dumps(res.to_dict(), indent=2))
        return 0 if res.status == "undone" else 3
    return 1


def _cmd_demo(args: argparse.Namespace) -> int:
    if args.duration <= 0 or args.noise_at < 0 or args.noise_threads < 1 or args.interval_ms < 10:
        print("error: invalid demo timing arguments", file=sys.stderr)
        return 1
    if not math.isfinite(args.pace) or args.pace < 0 or not math.isfinite(args.auto_delay) or args.auto_delay < 0:
        print("error: --pace and --auto-delay must be non-negative", file=sys.stderr)
        return 1

    if args.no_web:
        web_port = None
    elif args.web is not None:
        web_port = args.web
    else:
        web_port = 0 if args.fixtures else 8080

    push_topic: str | None = None
    if not args.no_push:
        if args.push == "__saved__":
            topic, _ = load_or_create_topic()
            push_topic = topic
        elif args.push is not None:
            push_topic = args.push
        elif not args.fixtures:
            push_topic = os.environ.get("PITWALL_PUSH_TOPIC") or resolve_saved_push_topic()

    cfg = DemoConfig(
        fixtures=args.fixtures,
        fixture_path=args.fixture,
        auto=args.auto,
        auto_delay_s=args.auto_delay,
        pace_s=args.pace,
        web_port=web_port,
        push_topic=push_topic,
        ntfy_server=args.ntfy_server,
        audience=args.audience,
        duration_s=args.duration,
        noise_at_s=args.noise_at,
        noise_threads=args.noise_threads,
        interval_ms=args.interval_ms,
        cpu=args.cpu,
        ipc=args.ipc,
        observer_bin=args.observer,
        scenario_script=args.scenario,
        json_output=args.json,
    )

    if args.dry_run:
        print(format_timeline(cfg))
        return 0

    try:
        result = run_demo(cfg)
    except (FileNotFoundError, PermissionError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3

    if args.json:
        payload = {
            "status": "degraded" if result.findings else "ok",
            "verdict": result.verdict,
            "findings": findings_to_dicts(result.findings),
            "actions": [a.to_dict() for a in result.actions],
            "messages": result.messages,
        }
        print(json.dumps(payload, indent=2))
    else:
        mode = " (dry-run)" if cfg.fixtures else ""
        if result.verdict:
            print(f"Demo complete{mode}. Verdict: {result.verdict}", flush=True)
        elif result.interrupted:
            print(f"Demo stopped cleanly{mode}.", flush=True)
        else:
            print(f"Demo complete{mode}.", flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    if args.command == "diagnose":
        return _cmd_diagnose(args)
    if args.command == "watch":
        return _cmd_watch(args)
    if args.command == "setup-push":
        return _cmd_setup_push(args)
    if args.command == "fix":
        return _cmd_fix(args)
    if args.command == "demo":
        return _cmd_demo(args)
    return 1
