"""Tolerant C1 JSONL reader for files, stdin, or a live observer subprocess."""

from __future__ import annotations

import json
import logging
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Sequence

from pitwall.contracts import validate_observer_line
from pitwall.model import Event, Sample

log = logging.getLogger(__name__)


@dataclass
class ReaderStats:
    """Counts of valid and skipped lines seen while reading a C1 stream."""

    total_lines: int = 0
    valid: int = 0
    skipped: int = 0


def iter_records(
    stream: IO[str],
    *,
    stats: ReaderStats | None = None,
    validate: bool = True,
) -> Iterator[Sample | Event]:
    """Yield Sample/Event objects from a JSONL stream, skipping invalid lines."""
    st = stats if stats is not None else ReaderStats()
    for raw_line in stream:
        line = raw_line.strip()
        if not line:
            continue
        st.total_lines += 1
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            st.skipped += 1
            log.debug("skipping invalid JSON line: %s", exc)
            continue

        if not isinstance(obj, dict):
            st.skipped += 1
            log.debug("skipping non-object JSON line")
            continue

        if validate:
            errs = validate_observer_line(obj)
            if errs:
                st.skipped += 1
                log.debug("skipping invalid C1 record: %s", "; ".join(errs))
                continue

        try:
            rec: Sample | Event
            if obj.get("event") == "sample":
                rec = Sample.from_dict(obj)
            else:
                rec = Event.from_dict(obj)
        except (KeyError, TypeError, ValueError) as exc:
            st.skipped += 1
            log.debug("skipping malformed C1 record: %s", exc)
            continue

        st.valid += 1
        yield rec


def read_file(
    path: str | Path,
    *,
    stats: ReaderStats | None = None,
    validate: bool = True,
) -> Iterator[Sample | Event]:
    """Stream C1 records from a JSONL file path."""
    with Path(path).open("r", encoding="utf-8", errors="replace") as fh:
        yield from iter_records(fh, stats=stats, validate=validate)


def read_observer(
    cmd: Sequence[str],
    *,
    stats: ReaderStats | None = None,
    validate: bool = True,
) -> Iterator[Sample | Event]:
    """Spawn an observer command and stream its stdout C1 JSONL records."""
    proc = subprocess.Popen(
        list(cmd),
        stdout=subprocess.PIPE,
        stderr=None,
        text=True,
        bufsize=1,
    )
    try:
        assert proc.stdout is not None
        yield from iter_records(proc.stdout, stats=stats, validate=validate)
    finally:
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        else:
            proc.wait()
