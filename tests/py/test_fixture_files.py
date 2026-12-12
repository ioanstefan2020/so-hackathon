"""Every fixture stream is valid JSON lines with the keys every C1 line has."""

import json
import unittest

from tests.helpers import ROOT

SAMPLES = ROOT / "tests" / "fixtures" / "samples"
BASE_KEYS = {"v", "timestamp", "ts_ms", "event", "pid"}


class FixtureFilesTest(unittest.TestCase):
    def test_lines_parse_and_have_base_keys(self):
        files = sorted(SAMPLES.glob("*.jsonl"))
        if not files:
            self.skipTest("no fixtures yet (task I1.4)")
        for f in files:
            for n, line in enumerate(f.read_text().splitlines(), 1):
                if not line.strip():
                    continue
                with self.subTest(file=f.name, line=n):
                    obj = json.loads(line)
                    self.assertTrue(BASE_KEYS <= obj.keys(), BASE_KEYS - obj.keys())


if __name__ == "__main__":
    unittest.main()
