#!/bin/bash
# Package Team 25 submission archive: 25_Ioan_David.zip
# Preserves results/ into submitted-results/ so ./run.sh never overwrites
# submitted artefacts, verifies report + lint + untouched workloads, and zips cleanly.

set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"

archive_name="25_Ioan_David.zip"
out_zip="$root/$archive_name"

echo "== 1. Checking given workloads are untouched"
if git diff --name-only f1457b3 -- market-data cpu-intensive io-intensive | grep -q .; then
	echo "ERROR: given workloads (market-data, cpu-intensive, io-intensive) were modified!" >&2
	exit 1
fi
echo "   OK: market-data/, cpu-intensive/, io-intensive/ untouched"

echo "== 2. Syncing preserved artefacts into submitted-results/"
rm -rf "$root/submitted-results"
mkdir -p "$root/submitted-results"
cp -a "$root/results/." "$root/submitted-results/"
echo "   Copied $(ls -1 "$root/submitted-results" | wc -l) artefact files to submitted-results/"

echo "== 3. Checking REPORT.md and C lint"
python3 "$root/tools/check_report.py" "$root/REPORT.md"
"$root/tools/lint.sh" observer/ tests/c/

echo "== 4. Creating $out_zip"
rm -f "$out_zip"
python3 - "$root" "$out_zip" <<'PY'
import os
import sys
import zipfile
from pathlib import Path

root = Path(sys.argv[1]).resolve()
out_zip = Path(sys.argv[2]).resolve()

SKIP_DIRS = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "run-output",
    "handoffs",
}
SKIP_PREFIXES = ("bazel-",)
SKIP_SUFFIXES = (".pyc", ".pyo", ".zip")

count = 0
with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        # Filter directories in-place (skip symlinks like bazel-* and cache dirs)
        kept = []
        for d in sorted(dirnames):
            full = Path(dirpath) / d
            if full.is_symlink() or d in SKIP_DIRS or any(d.startswith(p) for p in SKIP_PREFIXES):
                continue
            kept.append(d)
        dirnames[:] = kept

        for fn in sorted(filenames):
            if any(fn.endswith(s) for s in SKIP_SUFFIXES):
                continue
            full = Path(dirpath) / fn
            if full == out_zip or full.is_symlink():
                continue
            arcname = (rel_dir / fn).as_posix() if rel_dir != Path(".") else fn
            zf.write(full, arcname)
            count += 1

size_mb = out_zip.stat().st_size / (1024 * 1024)
print(f"Created {out_zip.name}: {count} files, {size_mb:.2f} MB")
PY
