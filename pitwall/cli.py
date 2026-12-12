"""Pitwall CLI entry point (`python3 -m pitwall ...`, contract C5)."""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from pitwall.channels.ntfy import (
    DEFAULT_SERVER,
    NtfyChannel,
    load_or_create_topic,
    subscribe_url,
)
from pitwall.channels.terminal import write_card
from pitwall.engine import Engine, EngineContext, diagnose_file, findings_to_dicts
from pitwall.model import Sample
from pitwall.narrator import explain_why, narrate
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
    watch.add_argument("cmd", nargs=argparse.REMAINDER, help="optional '-- CMD...' to launch")

    setup_push = sub.add_parser("setup-push", help="create/show ntfy phone & watch push topic")
    setup_push.add_argument(
        "--server",
        default=os.environ.get("PITWALL_NTFY_SERVER", DEFAULT_SERVER),
        help="ntfy server URL (default: https://ntfy.sh)",
    )
    setup_push.add_argument("--new", action="store_true", help="generate a fresh random topic")

    fix = sub.add_parser("fix", help="apply or undo a fix (coming in D4.1)")
    fix.add_argument("rest", nargs=argparse.REMAINDER)

    demo = sub.add_parser("demo", help="run the stage demo (coming in I5.3)")
    demo.add_argument("rest", nargs=argparse.REMAINDER)
    return p


def _cmd_diagnose(args: argparse.Namespace) -> int:
    path = Path(args.file)
    if not path.is_file():
        print(f"error: input file not found: {path}", file=sys.stderr)
        return 2
    try:
        stats = ReaderStats()
        findings = diagnose_file(path, stats=stats)
    except OSError as exc:
        print(f"error: cannot read '{path}': {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(findings_to_dicts(findings), indent=2))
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


def _record_web_sample(web: StatusServer | None, rec: Any) -> None:
    if web is None or not isinstance(rec, Sample):
        return
    if rec.msg is not None and isinstance(rec.msg.get("p99_us"), (int, float)):
        web.store.record_latency(
            rec.ts_ms, float(rec.msg["p99_us"]) / 1000.0, metric_label="msg p99"
        )
    elif rec.runnable_delay_ms is not None:
        web.store.record_latency(
            rec.ts_ms, float(rec.runnable_delay_ms), metric_label="CPU wait"
        )


def _emit_finding(
    finding: Any,
    audience: str,
    push: NtfyChannel | None,
    web: StatusServer | None = None,
) -> None:
    msg = narrate(finding, audience=audience)
    write_card(msg)
    if push is not None:
        push.send(msg)
    if web is not None:
        web.store.set_message(msg, why=explain_why(finding))


def _cmd_watch(args: argparse.Namespace) -> int:
    eng = Engine(ctx=EngineContext())
    push = _make_push_channel(args)

    if args.stdin:
        records = iter_records(sys.stdin)
    else:
        cmd_tail = list(args.cmd)
        if cmd_tail and cmd_tail[0] == "--":
            cmd_tail = cmd_tail[1:]
        if args.pid is not None:
            obs_cmd = [args.observer, str(args.pid)]
        elif cmd_tail:
            obs_cmd = [args.observer, "--", *cmd_tail]
        else:
            print("error: watch needs --stdin, --pid PID, or -- CMD", file=sys.stderr)
            return 1
        records = read_observer(obs_cmd)

    web: StatusServer | None = None
    if args.web is not None:
        web = StatusServer(port=args.web).start()
        print(f"Pitwall status page: {web.url}/", file=sys.stderr, flush=True)

    try:
        for rec in records:
            _record_web_sample(web, rec)
            for f in eng.process(rec):
                _emit_finding(f, args.audience, push, web)
    except FileNotFoundError:
        print(f"error: observer binary not found: {args.observer}", file=sys.stderr)
        return 2
    finally:
        if web is not None:
            web.stop()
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
        print("pitwall fix: coming in D4.1")
        return 0
    if args.command == "demo":
        print("pitwall demo: coming in I5.3")
        return 0
    return 1
