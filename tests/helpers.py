"""Shared helpers for Python tests (unit and integration).

    from tests.helpers import ROOT, bazel_bin, run, read_jsonl, needs_root
"""

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def bazel_bin(target):
    """Build a Bazel target and return the path of its binary.

    bazel_bin("//tests/fixtures/gen:syscall-gen")
    """
    subprocess.run(["bazel", "build", target], cwd=ROOT, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    pkg, _, name = target.lstrip("/").partition(":")
    path = ROOT / "bazel-bin" / pkg / name
    if not path.exists():
        raise FileNotFoundError(path)
    return path


def run(cmd, timeout=30, **kw):
    """Run a command, capture text output, never hang a test forever."""
    return subprocess.run([str(c) for c in cmd], capture_output=True, text=True,
                          timeout=timeout, **kw)


def read_jsonl(path_or_text):
    """Parse JSON lines from a file path or a string; skip blank lines."""
    if isinstance(path_or_text, Path) or (isinstance(path_or_text, str)
                                          and "\n" not in path_or_text
                                          and os.path.exists(path_or_text)):
        text = Path(path_or_text).read_text()
    else:
        text = path_or_text
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def is_root():
    return os.geteuid() == 0


needs_root = unittest.skipUnless(is_root(), "needs root (sudo tools/test.sh --integration)")
needs_strace = unittest.skipUnless(shutil.which("strace"), "strace not installed")
