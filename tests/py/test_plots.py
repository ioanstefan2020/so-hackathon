"""Unit tests for tools/plot_results.py (task I5.1, no root)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from tests.helpers import ROOT

SCRIPT = ROOT / "tools" / "plot_results.py"
NOISY_FIXTURE = ROOT / "tests" / "fixtures" / "samples" / "noisy-neighbor.jsonl"
CALM_FIXTURE = ROOT / "tests" / "fixtures" / "samples" / "calm.jsonl"

EXPECTED_SVGS = (
    "syscall-histogram.svg",
    "syscalls-over-time.svg",
    "feed-scenario-latency.svg",
)


def _sample(
    ts: int,
    count: int,
    hist: list[int],
    *,
    interval_ms: int = 1000,
    delay_ms: float = 0.5,
    p99_us: float | None = 45.0,
    culprits: list[dict] | None = None,
) -> dict:
    row: dict = {
        "v": 1,
        "timestamp": ts,
        "ts_ms": ts * 1000,
        "event": "sample",
        "pid": 4242,
        "interval_ms": interval_ms,
        "syscall_count": count,
        "syscall_errors": 0,
        "unmatched_exits": 0,
        "start_failures": 0,
        "syscall_duration_histogram": hist,
        "runnable_delay_ms": delay_ms,
        "wait_culprits": culprits or [],
    }
    if p99_us is not None:
        row["msg"] = {
            "count": 1000,
            "p50_us": 18,
            "p99_us": p99_us,
            "max_us": p99_us + 20,
            "stale_ratio": 0.0 if p99_us < 1000 else 0.04,
        }
    return row


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _parse_svg(path: Path) -> ET.Element:
    root = ET.fromstring(path.read_text(encoding="utf-8"))
    tag = root.tag.split("}")[-1]
    if tag != "svg":
        raise AssertionError(f"Expected <svg> root in {path}, got <{root.tag}>")
    return root


def _bar_elements(root: ET.Element) -> list[ET.Element]:
    bars: list[ET.Element] = []
    for elem in root.iter():
        if elem.tag.split("}")[-1] == "rect":
            classes = (elem.attrib.get("class") or "").split()
            if "bar" in classes:
                bars.append(elem)
    return bars


def _all_text(root: ET.Element) -> str:
    parts: list[str] = []
    for elem in root.iter():
        if elem.tag.split("}")[-1] == "text" and elem.text:
            parts.append(elem.text)
    return "\n".join(parts)


def _run_plot(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


class PlotResultsTest(unittest.TestCase):
    def test_fixture_results_produce_valid_svgs(self):
        with tempfile.TemporaryDirectory() as td:
            in_dir = Path(td) / "in"
            out_dir = Path(td) / "out"
            in_dir.mkdir()

            for ipc, mult in (("shm", 2), ("unix", 1), ("net", 1)):
                p = in_dir / f"feed-{ipc}-consumer.json"
                rows = [
                    _sample(100 + sec, 1000 * mult, [700 * mult, 200 * mult, 80 * mult, 20 * mult, 0])
                    for sec in range(5)
                ]
                _write_jsonl(p, rows)

            proc = _run_plot(
                [
                    str(in_dir / "feed-shm-consumer.json"),
                    str(in_dir / "feed-unix-consumer.json"),
                    str(in_dir / "feed-net-consumer.json"),
                    str(NOISY_FIXTURE),
                    "-o",
                    str(out_dir),
                ]
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

            for name in EXPECTED_SVGS:
                svg_path = out_dir / name
                self.assertTrue(svg_path.is_file(), f"missing expected SVG: {svg_path}")
                root = _parse_svg(svg_path)
                self.assertIn("viewBox", root.attrib)

            hist_text = _all_text(_parse_svg(out_dir / "syscall-histogram.svg"))
            for label in ("<10", "<100", "<1ms", "<10ms", "shm", "unix", "net"):
                self.assertIn(label, hist_text)

            time_text = _all_text(_parse_svg(out_dir / "syscalls-over-time.svg")).lower()
            self.assertIn("syscalls/s", time_text)

    def test_bar_count_equals_bucket_count_single_and_multi_ipc(self):
        with tempfile.TemporaryDirectory() as td:
            in_dir = Path(td) / "in"
            in_dir.mkdir()

            single = in_dir / "feed-net-consumer.json"
            _write_jsonl(single, [_sample(100, 500, [300, 100, 50, 40, 10])])

            out_single = Path(td) / "out_single"
            proc1 = _run_plot([str(single), "-o", str(out_single)])
            self.assertEqual(proc1.returncode, 0, proc1.stderr)
            bars_single = _bar_elements(_parse_svg(out_single / "syscall-histogram.svg"))
            self.assertEqual(len(bars_single), 5, f"expected 5 bucket bars, got {len(bars_single)}")

            for ipc in ("shm", "unix"):
                _write_jsonl(
                    in_dir / f"feed-{ipc}-consumer.json",
                    [_sample(100, 400, [250, 80, 40, 20, 10])],
                )
            out_multi = Path(td) / "out_multi"
            proc3 = _run_plot(
                [
                    str(in_dir / "feed-shm-consumer.json"),
                    str(in_dir / "feed-unix-consumer.json"),
                    str(single),
                    "-o",
                    str(out_multi),
                ]
            )
            self.assertEqual(proc3.returncode, 0, proc3.stderr)
            bars_multi = _bar_elements(_parse_svg(out_multi / "syscall-histogram.svg"))
            self.assertEqual(len(bars_multi), 15, f"expected 15 bars (3 IPCs x 5 buckets), got {len(bars_multi)}")

    def test_empty_results_file_renders_no_data_label_without_crash(self):
        with tempfile.TemporaryDirectory() as td:
            empty = Path(td) / "market-data-net-consumer.json"
            empty.write_text("", encoding="utf-8")
            out_dir = Path(td) / "out"

            proc = _run_plot([str(empty), "-o", str(out_dir)])
            self.assertEqual(proc.returncode, 0, proc.stderr)

            for name in EXPECTED_SVGS:
                svg_path = out_dir / name
                self.assertTrue(svg_path.is_file(), f"missing {name} for empty input")
                root = _parse_svg(svg_path)
                self.assertIn("no data", _all_text(root).lower(), f"{name} missing 'no data' label")

            self.assertEqual(len(_bar_elements(_parse_svg(out_dir / "syscall-histogram.svg"))), 0)

    def test_feed_scenario_marks_noise_start_and_fix(self):
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "out"
            proc = _run_plot([str(NOISY_FIXTURE), "-o", str(out_dir)])
            self.assertEqual(proc.returncode, 0, proc.stderr)

            lat_svg = _parse_svg(out_dir / "feed-scenario-latency.svg")
            text = _all_text(lat_svg).lower()
            self.assertIn("msg p99", text)
            self.assertIn("runnable delay", text)
            self.assertIn("noise start", text)
            self.assertIn("fix", text)

    def test_deterministic_output_same_input_same_bytes(self):
        with tempfile.TemporaryDirectory() as td:
            out_a = Path(td) / "a"
            out_b = Path(td) / "b"
            inputs = [str(CALM_FIXTURE), str(NOISY_FIXTURE)]

            proc_a = _run_plot([*inputs, "-o", str(out_a)])
            proc_b = _run_plot([*inputs, "-o", str(out_b)])
            self.assertEqual(proc_a.returncode, 0, proc_a.stderr)
            self.assertEqual(proc_b.returncode, 0, proc_b.stderr)

            for name in EXPECTED_SVGS:
                bytes_a = (out_a / name).read_bytes()
                bytes_b = (out_b / name).read_bytes()
                self.assertEqual(bytes_a, bytes_b, f"non-deterministic bytes for {name}")

    def test_garbage_lines_and_partial_intervals_do_not_crash(self):
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "feed-net-consumer.json"
            lines = [
                "not json at all\n",
                json.dumps({"v": 1, "timestamp": 99, "ts_ms": 99000, "event": "observer_start", "pid": 1}) + "\n",
                json.dumps(_sample(100, 10, [10, 0, 0, 0, 0], interval_ms=100)) + "\n",
                json.dumps(_sample(101, 500, [400, 100, 0, 0, 0], interval_ms=1000)) + "\n",
            ]
            bad.write_text("".join(lines), encoding="utf-8")
            out_dir = Path(td) / "out"

            proc = _run_plot([str(bad), "-o", str(out_dir)])
            self.assertEqual(proc.returncode, 0, proc.stderr)
            bars = _bar_elements(_parse_svg(out_dir / "syscall-histogram.svg"))
            self.assertEqual(len(bars), 5)

    def test_missing_input_file_returns_exit_2(self):
        with tempfile.TemporaryDirectory() as td:
            proc = _run_plot([str(Path(td) / "missing.json"), "-o", str(Path(td) / "out")])
            self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
