#!/usr/bin/env python3
"""Read and update task cards in tasks/*.md (stdlib only).

A card starts with a front-matter block between two '---' lines:
    id: D1.1
    owner: david
    status: todo
    depends: [I1.2, D1.1]
    tests: [tests/c/test_x.c]
    priority: 10                     optional; lower is picked first by `next`

Usage:
    tasks.py list [--owner NAME] [--json]
    tasks.py next [--owner NAME]          first ready task (deps done) for NAME
    tasks.py get ID FIELD
    tasks.py set ID FIELD VALUE
    tasks.py check-deps ID                exit 1 and list unmet deps
    tasks.py tests ID                     test files, one per line
    tasks.py test-note ID                 exit 0 if "## Test changes" has text
    tasks.py wip-tests ID                 test files of OTHER in-progress tasks (finish skips them)
    tasks.py progress ID TEXT             append a dated line under "## Progress"
    tasks.py validate                     sanity-check every card (CI / tests)
    tasks.py whoami                       team member name (.team-member or $TEAM_MEMBER)
"""

import datetime
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TASKS = ROOT / "tasks"
OWNERS = ("david", "ioan")
STATUSES = ("todo", "in-progress", "done", "blocked")
REQUIRED = ("id", "title", "owner", "stage", "status", "depends", "skills",
            "tests", "tests_locked")


class CardError(Exception):
    pass


def _parse_value(raw):
    raw = re.sub(r"\s+#.*$", "", raw).strip()
    if raw.startswith("[") and raw.endswith("]"):
        inner = raw[1:-1].strip()
        return [x.strip() for x in inner.split(",") if x.strip()] if inner else []
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1]
    return raw


def _split(text):
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        raise CardError("missing front matter")
    try:
        end = lines.index("---", 1)
    except ValueError as exc:
        raise CardError("front matter not closed") from exc
    return lines[1:end], lines[end + 1:]


def load(path):
    head, _ = _split(path.read_text())
    card = {"_path": path}
    for line in head:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, val = line.partition(":")
        if not sep:
            raise CardError(f"{path.name}: bad front-matter line: {line!r}")
        card[key.strip()] = _parse_value(val)
    return card


def all_cards():
    cards = []
    for p in sorted(TASKS.glob("*.md")):
        if p.name.startswith("_"):
            continue
        cards.append(load(p))
    return cards


def find(task_id):
    for c in all_cards():
        if c.get("id") == task_id:
            return c
    raise CardError(f"no task {task_id!r} (see: tools/tasks.py list)")


def set_field(task_id, field, value):
    card = find(task_id)
    path = card["_path"]
    text = path.read_text()
    head, body = _split(text)
    pat = re.compile(rf"^{re.escape(field)}:")
    for i, line in enumerate(head):
        if pat.match(line):
            comment = ""
            m = re.search(r"(\s+#.*)$", line)
            if m:
                comment = m.group(1)
            head[i] = f"{field}: {value}{comment}"
            break
    else:
        head.append(f"{field}: {value}")
    path.write_text("\n".join(["---", *head, "---", *body]))


def section(task_id, name):
    card = find(task_id)
    _, body = _split(card["_path"].read_text())
    out, inside = [], False
    for line in body:
        if line.startswith("## "):
            inside = line[3:].strip().lower() == name.lower()
            continue
        if inside:
            out.append(line)
    return "\n".join(out).strip()


def append_progress(task_id, text):
    card = find(task_id)
    path = card["_path"]
    content = path.read_text().rstrip("\n")
    if "\n## Progress" not in content:
        content += "\n\n## Progress"
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    path.write_text(f"{content}\n- {stamp} ({whoami() or '?'}): {text}\n")


def whoami():
    env = os.environ.get("TEAM_MEMBER", "").strip().lower()
    if env:
        return env
    f = ROOT / ".team-member"
    return f.read_text().strip().lower() if f.exists() else ""


def unmet_deps(card, by_id):
    return [d for d in card.get("depends", [])
            if by_id.get(d, {}).get("status") != "done"]


def _stage_key(card):
    try:
        stage = int(card.get("stage", 99))
    except ValueError:
        stage = 99
    try:
        prio = int(card.get("priority", 50))
    except ValueError:
        prio = 50
    return (stage, prio, card.get("id", ""))


def ready_tasks(owner=None):
    cards = all_cards()
    by_id = {c["id"]: c for c in cards}
    ready = [c for c in cards
             if c.get("status") == "todo" and not unmet_deps(c, by_id)
             and (owner is None or c.get("owner") == owner)]
    return sorted(ready, key=_stage_key)


def validate():
    problems = []
    cards = all_cards()
    ids = [c.get("id") for c in cards]
    by_id = {c.get("id"): c for c in cards}
    for c in cards:
        name = c["_path"].name
        for key in REQUIRED:
            if key not in c:
                problems.append(f"{name}: missing '{key}'")
        if c.get("id") and name != f"{c['id']}.md":
            problems.append(f"{name}: file name must be {c['id']}.md")
        if c.get("owner") not in OWNERS:
            problems.append(f"{name}: owner must be one of {OWNERS}")
        if c.get("status") not in STATUSES:
            problems.append(f"{name}: status must be one of {STATUSES}")
        for d in c.get("depends", []):
            if d not in by_id:
                problems.append(f"{name}: depends on unknown task {d}")
        for t in c.get("tests", []):
            if not t.startswith("tests/"):
                problems.append(f"{name}: test path must be under tests/: {t}")
        if c.get("status") == "done" and c.get("tests") and not c.get("tests_locked"):
            problems.append(f"{name}: done but tests were never locked")
    dupes = {i for i in ids if ids.count(i) > 1}
    for d in sorted(x for x in dupes if x):
        problems.append(f"duplicate id {d}")
    # cycle check (depth-first search)
    state = {}

    def visit(tid, trail):
        if state.get(tid) == "done":
            return
        if state.get(tid) == "visiting":
            problems.append("dependency cycle: " + " -> ".join(trail + [tid]))
            return
        state[tid] = "visiting"
        for d in by_id.get(tid, {}).get("depends", []):
            if d in by_id:
                visit(d, trail + [tid])
        state[tid] = "done"

    for tid in by_id:
        visit(tid, [])
    return problems


def cmd_list(args):
    owner = None
    as_json = "--json" in args
    if "--owner" in args:
        owner = args[args.index("--owner") + 1]
    cards = sorted(all_cards(), key=_stage_key)
    by_id = {c["id"]: c for c in cards}
    rows = []
    for c in cards:
        if owner and c.get("owner") != owner:
            continue
        blocked_by = unmet_deps(c, by_id)
        rows.append({"id": c["id"], "owner": c.get("owner"), "status": c.get("status"),
                     "ready": c.get("status") == "todo" and not blocked_by,
                     "waiting_for": blocked_by, "title": c.get("title")})
    if as_json:
        print(json.dumps(rows, indent=1))
        return 0
    icon = {"done": "✔", "in-progress": "▶", "blocked": "✖"}
    for r in rows:
        mark = icon.get(r["status"], "→" if r["ready"] else "·")
        wait = f"  (waits for {', '.join(r['waiting_for'])})" if r["waiting_for"] and r["status"] == "todo" else ""
        print(f" {mark} {r['id']:<5} {r['owner']:<6} {r['status']:<11} {r['title']}{wait}")
    print("\n ✔ done  ▶ in progress  → ready to start  · waiting for dependencies")
    return 0


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    cmd, args = argv[0], argv[1:]
    try:
        if cmd == "list":
            return cmd_list(args)
        if cmd == "next":
            owner = args[args.index("--owner") + 1] if "--owner" in args else (whoami() or None)
            ready = ready_tasks(owner)
            if not ready:
                print("nothing ready" + (f" for {owner}" if owner else ""), file=sys.stderr)
                return 1
            print(ready[0]["id"])
            return 0
        if cmd == "get":
            val = find(args[0]).get(args[1], "")
            print(" ".join(val) if isinstance(val, list) else val)
            return 0
        if cmd == "set":
            set_field(args[0], args[1], " ".join(args[2:]))
            return 0
        if cmd == "check-deps":
            by_id = {c["id"]: c for c in all_cards()}
            unmet = unmet_deps(find(args[0]), by_id)
            for d in unmet:
                print(f"{d} ({by_id.get(d, {}).get('status', 'missing')}): {by_id.get(d, {}).get('title', '')}")
            return 1 if unmet else 0
        if cmd == "tests":
            for t in find(args[0]).get("tests", []):
                print(t)
            return 0
        if cmd == "wip-tests":
            # Test files of other in-progress tasks: they may be locked and
            # still red, so `finish` leaves them out of the full-suite run.
            mine = set(find(args[0]).get("tests", []))
            seen = set()
            for c in all_cards():
                if c["id"] == args[0] or c.get("status") != "in-progress":
                    continue
                for t in c.get("tests", []):
                    if t not in mine and t not in seen:
                        seen.add(t)
                        print(t)
            return 0
        if cmd == "test-note":
            note = re.sub(r"\(Only if.*?\)", "", section(args[0], "Test changes"), flags=re.S).strip()
            return 0 if note else 1
        if cmd == "progress":
            append_progress(args[0], " ".join(args[1:]))
            return 0
        if cmd == "validate":
            problems = validate()
            for p in problems:
                print(p)
            return 1 if problems else 0
        if cmd == "whoami":
            name = whoami()
            if not name:
                print("unknown: run tools/setup.sh (writes .team-member) or export TEAM_MEMBER", file=sys.stderr)
                return 1
            print(name)
            return 0
    except (CardError, IndexError) as exc:
        print(f"tasks.py: {exc or 'missing argument'}", file=sys.stderr)
        return 2
    print(f"tasks.py: unknown command {cmd!r}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
