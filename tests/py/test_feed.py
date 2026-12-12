"""Unit tests for paced feed producers in feed/ (task I1.3, no root)."""

from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from tests.helpers import ROOT, bazel_bin, run

UPDATES_10K = ROOT / "market-data" / "updates__10k.txt"
UPDATES_100 = ROOT / "market-data" / "updates.txt"


def _connect_tcp_retry(host: str, port: int, timeout: float = 3.0) -> socket.socket:
    deadline = time.monotonic() + timeout
    last_err: OSError | None = None
    while time.monotonic() < deadline:
        try:
            return socket.create_connection((host, port), timeout=3.0)
        except OSError as exc:
            last_err = exc
            time.sleep(0.05)
    raise AssertionError(f"timed out connecting to {host}:{port}: {last_err}")


def _wait_path(path: Path, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.05)


class FeedProducersTest(unittest.TestCase):
    PRODUCERS: dict[str, Path] = {}
    CONSUMERS: dict[str, Path] = {}

    @classmethod
    def setUpClass(cls):
        for ipc in ("net", "unix", "shm"):
            cls.PRODUCERS[ipc] = bazel_bin(f"//feed:feed-{ipc}-producer")
            cls.CONSUMERS[ipc] = bazel_bin(f"//market-data:md-{ipc}-consumer")

    def _run_pair(
        self, ipc: str, extra_args: list[str], *, env: dict[str, str] | None = None
    ) -> tuple[dict, int]:
        prod_cmd = [str(self.PRODUCERS[ipc]), *extra_args]
        prod = subprocess.Popen(
            prod_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        cons = None
        cons_out_f = tempfile.TemporaryFile(mode="w+")
        cons_err_f = tempfile.TemporaryFile(mode="w+")
        try:
            if ipc == "unix":
                _wait_path(Path("/tmp/producer_consumer.sock"))
            elif ipc == "shm":
                _wait_path(Path("/dev/shm/shm-object-name"))
            else:
                time.sleep(0.15)
            self.assertIsNone(prod.poll(), f"{ipc} producer exited early")
            cons = subprocess.Popen(
                [str(self.CONSUMERS[ipc])],
                stdout=cons_out_f,
                stderr=cons_err_f,
                text=True,
            )
            prod_out, prod_err = prod.communicate(timeout=15)
            cons.wait(timeout=15)
            cons_out_f.seek(0)
            cons_err_f.seek(0)
            cons_out = cons_out_f.read()
            cons_err = cons_err_f.read()
        except Exception:
            if cons is not None and cons.poll() is None:
                cons.kill()
                cons.wait()
            if prod.poll() is None:
                prod.kill()
                prod.wait()
            raise
        finally:
            cons_out_f.close()
            cons_err_f.close()
            if prod.stdout:
                prod.stdout.close()
            if prod.stderr:
                prod.stderr.close()

        self.assertEqual(prod.returncode, 0, f"{ipc} prod failed: {prod_err}")
        self.assertEqual(cons.returncode, 0, f"{ipc} cons failed: {cons_err}")
        stats = json.loads(prod_out.strip())
        consumed = sum(1 for ln in cons_out.splitlines() if "Consumed" in ln)
        return stats, consumed

    def test_all_ipcs_rate_and_exact_consumed_count(self):
        for ipc in ("net", "unix", "shm"):
            with self.subTest(ipc=ipc):
                stats, consumed = self._run_pair(
                    ipc,
                    ["--rate", "2000", "--duration", "2", "--file", str(UPDATES_10K)],
                )
                self.assertEqual(
                    consumed,
                    stats["sent"],
                    f"{ipc}: consumed={consumed} != sent={stats['sent']}",
                )
                self.assertGreaterEqual(stats["rate"], 1900)
                self.assertLessEqual(stats["rate"], 2100)
                self.assertGreaterEqual(stats["sent"], 3800)
                self.assertLessEqual(stats["sent"], 4200)

    def test_loop_wraps_small_file(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as tf:
            tf.write("AAPL 180\nMSFT 410\nNVDA 130\n")
            tmp_path = Path(tf.name)
        try:
            for ipc in ("net", "unix", "shm"):
                with self.subTest(ipc=ipc):
                    stats, consumed = self._run_pair(
                        ipc,
                        [
                            "--rate",
                            "300",
                            "--duration",
                            "1",
                            "--file",
                            str(tmp_path),
                            "--loop",
                        ],
                    )
                    self.assertEqual(consumed, stats["sent"])
                    self.assertGreaterEqual(stats["sent"], 270)
                    self.assertLessEqual(stats["sent"], 330)
        finally:
            tmp_path.unlink(missing_ok=True)

    def test_feed_data_env_fallback(self):
        env = dict(os.environ)
        env["FEED_DATA"] = str(UPDATES_100)
        stats, consumed = self._run_pair(
            "unix", ["--rate", "200", "--duration", "1", "--loop"], env=env
        )
        self.assertEqual(consumed, stats["sent"])
        self.assertGreaterEqual(stats["sent"], 180)

    def test_net_packet_monotonic_timestamp(self):
        prod = subprocess.Popen(
            [
                str(self.PRODUCERS["net"]),
                "--rate",
                "100",
                "--duration",
                "1",
                "--file",
                str(UPDATES_100),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            first_mono: float | None = None
            with _connect_tcp_retry("127.0.0.1", 12026) as sock:
                buf = b""
                while True:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                    if first_mono is None and len(buf) >= 27:
                        first_mono = time.monotonic()
            self.assertIsNotNone(first_mono)
            self.assertGreaterEqual(len(buf), 27 * 5)
            sym_raw, price, tv_sec, tv_nsec = struct.unpack("<7sIqq", buf[:27])
            sym = sym_raw.split(b"\x00", 1)[0].decode("ascii")
            self.assertEqual(sym, "IBM")
            self.assertEqual(price, 222)
            pkt_ts = tv_sec + tv_nsec / 1e9
            assert first_mono is not None
            self.assertLess(abs(first_mono - pkt_ts), 1.0, f"pkt_ts={pkt_ts}, now={first_mono}")
            prod_out, prod_err = prod.communicate(timeout=5)
            self.assertEqual(prod.returncode, 0, prod_err)
            self.assertIn("sent", prod_out)
        finally:
            if prod.poll() is None:
                prod.kill()
                prod.wait()

    def test_bad_args_and_missing_file_exit_1(self):
        missing = "/tmp/definitely-missing-feed-file-99999.txt"
        for ipc in ("net", "unix", "shm"):
            with self.subTest(ipc=ipc, case="bad_rate"):
                proc = run([self.PRODUCERS[ipc], "--rate", "0", "--file", UPDATES_100])
                self.assertEqual(proc.returncode, 1)
                self.assertTrue(proc.stderr.strip())
            with self.subTest(ipc=ipc, case="unknown_flag"):
                proc = run([self.PRODUCERS[ipc], "--nope"])
                self.assertEqual(proc.returncode, 1)
                self.assertTrue(proc.stderr.strip())
            with self.subTest(ipc=ipc, case="missing_file"):
                proc = run([self.PRODUCERS[ipc], "--file", missing])
                self.assertEqual(proc.returncode, 1)
                self.assertIn(missing, proc.stderr)
            with self.subTest(ipc=ipc, case="unset_env"):
                env = dict(os.environ)
                env.pop("FEED_DATA", None)
                proc = run([self.PRODUCERS[ipc]], env=env)
                self.assertEqual(proc.returncode, 1)
                self.assertTrue(proc.stderr.strip())


if __name__ == "__main__":
    unittest.main()
