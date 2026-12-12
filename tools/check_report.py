#!/usr/bin/env python3
"""Validate REPORT.md completeness against tasks/ and results/ (task D5.1)."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

_TOOLS_DIR = Path(__file__).resolve().parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))


# Submitted results live in artifacts/results/; results/ is run.sh's scratch output.
_RESULTS_REF_RE = re.compile(r"\b((?:artifacts/)?results/[A-Za-z0-9_./*?-]+)")
_IMG_REF_RE = re.compile(r"\b(docs/img/[A-Za-z0-9_.*?-]+)")
_TODO_RE = re.compile(r"(?<![A-Za-z0-9])TODO(?![A-Za-z0-9])", re.IGNORECASE)
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+)$", re.MULTILINE)


def _done_bonus_task_ids(root: Path) -> list[str]:
    """Return IDs of done tasks whose card requires a REPORT.md bonus section."""
    tasks_dir = root / "tasks"
    if not tasks_dir.is_dir():
        return []
    import tasks  # tools/tasks.py; only needed when task cards exist

    ids: list[str] = []
    for card_path in sorted(tasks_dir.glob("*.md")):
        if card_path.name.startswith("_"):
            continue
        card = tasks.load(card_path)
        if card.get("status") != "done":
            continue
        body = card_path.read_text(encoding="utf-8")
        if re.search(
            r"^\s*-\s+\[[ xX]\]\s+.*REPORT\.md bonus section",
            body,
            re.IGNORECASE | re.MULTILINE,
        ):
            ids.append(str(card["id"]))
    return ids


def check_report(report_path: Path, *, root: Path | None = None) -> list[str]:
    """Return a list of validation errors for REPORT.md (empty = valid)."""
    repo_root = root if root is not None else _TOOLS_DIR.parent
    if not report_path.is_file():
        return [f"missing report file: {report_path}"]

    text = report_path.read_text(encoding="utf-8")
    errors: list[str] = []

    if _TODO_RE.search(text):
        errors.append("REPORT.md still contains TODO markers")

    seen_results: set[str] = set()
    for m in _RESULTS_REF_RE.finditer(text):
        rel = m.group(1).rstrip(".")
        if rel in ("results/", "artifacts/results/") or any(ch in rel for ch in "*?["):
            continue
        if rel in seen_results:
            continue
        seen_results.add(rel)
        if not (repo_root / rel).exists():
            errors.append(f"referenced results file does not exist: {rel}")

    seen_imgs: set[str] = set()
    for m in _IMG_REF_RE.finditer(text):
        rel = m.group(1).rstrip(".")
        if rel == "docs/img/" or any(ch in rel for ch in "*?["):
            continue
        if rel in seen_imgs:
            continue
        seen_imgs.add(rel)
        if not (repo_root / rel).exists():
            errors.append(f"referenced image file does not exist: {rel}")

    headings = _HEADING_RE.findall(text)
    for task_id in _done_bonus_task_ids(repo_root):
        pat = re.compile(rf"\b{re.escape(task_id)}\b")
        if not any(pat.search(h) for h in headings):
            errors.append(f"missing REPORT.md heading for done bonus task {task_id}")

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate REPORT.md completeness")
    parser.add_argument(
        "report",
        nargs="?",
        default=str(_TOOLS_DIR.parent / "REPORT.md"),
        help="path to REPORT.md",
    )
    args = parser.parse_args(argv)
    report_path = Path(args.report)
    errors = check_report(report_path, root=_TOOLS_DIR.parent)
    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    print(f"OK: {report_path} passes all checks")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
