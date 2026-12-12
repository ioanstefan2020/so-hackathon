"""Pitwall CLI entry point (`python3 -m pitwall ...`, contract C5)."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from pitwall.engine import Engine, EngineContext, diagnose_file, findings_to_dicts
from pitwall.output.terminal import format_finding
from pitwall.reader import ReaderStats, iter_records, read_observer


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
    watch.add_argument("cmd", nargs=argparse.REMAINDER, help="optional '-- CMD...' to launch")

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
            print(format_finding(f))
    return 0


def _cmd_watch(args: argparse.Namespace) -> int:
    eng = Engine(ctx=EngineContext())
    if args.stdin:
        for rec in iter_records(sys.stdin):
            for f in eng.process(rec):
                print(format_finding(f), flush=True)
        return 0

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

    try:
        for rec in read_observer(obs_cmd):
            for f in eng.process(rec):
                print(format_finding(f), flush=True)
    except FileNotFoundError:
        print(f"error: observer binary not found: {args.observer}", file=sys.stderr)
        return 2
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
    if args.command == "fix":
        print("pitwall fix: coming in D4.1")
        return 0
    if args.command == "demo":
        print("pitwall demo: coming in I5.3")
        return 0
    return 1
