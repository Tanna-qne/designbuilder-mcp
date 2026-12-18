"""Check the public examples through the CLI without modifying project tables."""
import csv
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

DEMO = Path(__file__).resolve().parent


class DemoTest(unittest.TestCase):
    def run_case(self, rooms, expected_code):
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "result.csv"
            run = subprocess.run([
                sys.executable, DEMO.parent / "lighting_oa.py", rooms,
                "--lpd", DEMO / "lpd_2019_demo.csv", "--oa", DEMO / "oa_2016s_demo.csv",
                "--ez", "1", "--strict", "--out", out
            ], capture_output=True)
            self.assertEqual(run.returncode, expected_code, run.stderr)
            with out.open(encoding="utf-8-sig", newline="") as f:
                return list(csv.DictReader(f))

    def test_office(self):
        rows = self.run_case(DEMO / "office_7.csv", 0)
        self.assertEqual(len(rows), 8)
        self.assertEqual(rows[2]["people_from"], "given")
        self.assertAlmostEqual(float(rows[2]["voz_cfm"]), 80.666688)
        total = rows[-1]
        self.assertEqual(float(total["area_m2"]), 600)
        self.assertAlmostEqual(float(total["allowance_w"]), 4045.288898)
        self.assertAlmostEqual(float(total["voz_l_s"]), 326.766251)
        self.assertEqual(total["lighting_ok"], "")

    def test_partial(self):
        rows = self.run_case(DEMO.parent / "example_rooms.csv", 1)
        self.assertEqual(len(rows), 13)
        self.assertEqual([r["name"] for r in rows if r["status"] == "REVIEW"],
                         ["Male WC", "Server Room", "Copy Area", "Fitting Room", "Mystery Room"])
        self.assertEqual(float(rows[-1]["area_m2"]), 660)
        self.assertEqual(rows[-1]["status"], "INCOMPLETE")
        for field in ("allowance_w", "voz_l_s", "lighting_ok"):
            self.assertEqual(rows[-1][field], "")


if __name__ == "__main__":
    unittest.main()
