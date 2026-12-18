"""Regression fixtures use invented numbers, not standard coefficients."""
import csv
import json
import subprocess
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from importlib.util import find_spec

HERE = Path(__file__).resolve().parent


class LightingTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "lpd.csv").write_text(
            "space_type,keywords,lpd_w_per_ft2\nOffice,office,1\nHall,hall,0.5\n")
        (self.root / "oa.csv").write_text(
            "space_type,rp_cfm_per_person,ra_cfm_per_ft2,default_people_per_1000ft2\n"
            "Office,5,0.1,10\nHall,0,0.1,\n")

    def run_tool(self, data, *args, status=0, fmt="csv"):
        filename = "rooms.json" if isinstance(data, list) else "rooms.csv"
        if isinstance(data, list):
            data = json.dumps({"rooms": data})
        (self.root / filename).write_text(data, encoding="utf-8-sig")
        path = self.root / ("output." + fmt)
        result = subprocess.run([sys.executable, HERE / "lighting_oa.py", filename,
                                 "--lpd", "lpd.csv", "--oa", "oa.csv", "--out", path, *args],
                                cwd=self.root, capture_output=True)
        self.assertEqual(result.returncode, status, result.stderr)
        if fmt == "xlsx" or status == 2:
            return path
        with path.open(encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))

    def test_no_silent_drop_or_partial_total(self):
        rows = self.run_tool("name,area_m2,people,installed_w\nOffice,100,10,900\n"
                             "Office 2,30㎡,3,200\nHall,20,,\n", "--strict", status=1)
        self.assertEqual(len(rows), 4)
        self.assertEqual(float(rows[-1]["area_m2"]), 150)
        self.assertAlmostEqual(float(rows[-1]["voz_cfm"]), 283.073125)
        self.assertEqual(rows[-1]["installed_w"], "")
        self.assertEqual(rows[-1]["status"], "INCOMPLETE")
        self.assertIn("installed_w", rows[2]["review"])

    def test_invalid_numbers_and_unmatched_rows(self):
        rows = self.run_tool("name,area_m2,people,ez\nOffice,NaN,2,1\nOffice,20,bad,1\n"
                             "Hall,10,,0\nUnknown,5,,1\n,-3,,1\n", "--strict", status=1)
        self.assertEqual(len(rows), 6)
        self.assertTrue(all(r["review"] for r in rows))
        for key in ("allowance_w", "area_m2", "voz_cfm"):
            self.assertEqual(rows[-1][key], "")
        self.run_tool("name,area_m2\nOffice,20", "--ez", "-1", status=2)

    def test_json_overrides_and_zero(self):
        r, total = self.run_tool([dict(name="Office", area_m2=100, people=0, installed_w=0,
                                      oa_type="Hall", ez=1, exhaust_rate_cfm=4, exhaust_units=3)])
        self.assertEqual(r["oa_type"], "Hall")
        self.assertEqual(float(total["installed_w"]), 0)
        self.assertEqual(float(total["voz_cfm"]), 107.639)
        self.assertEqual(float(total["exhaust_cfm"]), 12)
        self.assertEqual(total["lighting_ok"], "YES")

    def test_template_and_missing_density(self):
        (self.root / "blank_lpd.csv").write_text("space_type,keywords,lpd_w_per_ft2\nOffice,office,\n")
        (self.root / "blank_oa.csv").write_text(
            "space_type,rp_cfm_per_person,ra_cfm_per_ft2,default_people_per_1000ft2\nOffice,,,\n")
        rows = self.run_tool("name,area_m2\nOffice,100", "--lpd", "blank_lpd.csv",
                             "--oa", "blank_oa.csv", "--strict", status=1)
        self.assertEqual(rows[-1]["voz_cfm"], "")
        self.assertEqual(rows[-1]["allowance_w"], "")
        path = self.root / "oa.csv"
        path.write_text(path.read_text().replace("0.1,10", "0.1,"))
        rows = self.run_tool("name,area_m2\nOffice,100", "--strict", status=1)
        self.assertIn("density", rows[0]["review"])

    @unittest.skipUnless(find_spec("openpyxl") and find_spec("xlsxwriter"), "optional Excel dependencies")
    def test_excel_groups_and_formulas(self):
        import openpyxl
        data = ("name,area_m2,people,floor,system,installed_w\n"
                "Office,100,10,F1,A,900\nOffice 2,30㎡,3,F1,B,200\nHall,20,,F2,B,\n")
        rows = self.run_tool(data)
        path = self.run_tool(data, fmt="xlsx")
        cached = openpyxl.load_workbook(path, data_only=True)
        self.assertEqual(len(cached.sheetnames), 6)
        s = cached["Summary"]
        self.assertEqual(s["D2"].value, 150)
        self.assertEqual(s["D3"].value, 130)
        self.assertEqual(s["F3"].value, 1100)
        self.assertIsNone(s["F2"].value)
        self.assertEqual(s["D6"].value, 50)
        self.assertAlmostEqual(s["G2"].value, float(rows[-1]["voz_cfm"]))
        self.assertEqual(cached["Review Required"]["A2"].value, 4)
        formulas = openpyxl.load_workbook(path)
        self.assertEqual(formulas["Outdoor Air"]["L2"].data_type, "f")
        self.assertEqual(formulas["Lighting"]["H2"].data_type, "f")

    def test_keywords_match_whole_words(self):
        sys.path.insert(0, str(HERE))
        from lighting_oa import classify, table
        lpd = table(HERE / "tables/lpd_90_1.csv", "keywords", "lpd_w_per_ft2")
        cases = [("Collaboration Room", ""), ("Teaching Room", ""), ("Steam Room", ""),
                 ("Selection Room", ""), ("Restore Area", ""), ("Breakout Space", ""),
                 ("Tea Room", "Break room/pantry"), ("Lab 2", "Laboratory"),
                 ("Laboratory", "Laboratory"), ("Offices", "Office - enclosed"),
                 ("WC2", "Restroom"), ("Bathroom", "Restroom"), ("Toil.", "Restroom"),
                 ("Utility", "Electrical/mechanical"), ("Open Office 1F", "Office - open plan"),
                 ("经理办公室", "Office - enclosed"), ("男卫生间", "Restroom")]
        for name, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(classify(name, lpd)[0], expected)

    def test_dxf_outdoor_rooms_excluded(self):
        data = [dict(name="Office", area_m2=100, people=10), dict(name="DECK", area_m2=30)]
        rows = self.run_tool(data)
        self.assertEqual([r["name"] for r in rows], ["Office", "TOTAL"])
        self.assertEqual(float(rows[-1]["area_m2"]), 100)
        rows = self.run_tool(data, "--exclude", "", "--strict", status=1)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1]["source_row"], "2")
        self.run_tool(data, "--exclude", "(", status=2)

    def test_history_memory(self):
        hist = self.root / "history.csv"
        confirmed = "name,area_m2,space_type,people\nFocus Room 1,10,Office,1\n"
        self.run_tool(confirmed, "--history", "history.csv", "--remember")
        self.run_tool(confirmed, "--history", "history.csv", "--remember")
        self.assertEqual(len(hist.read_text(encoding="utf-8-sig").splitlines()), 2)
        rows = self.run_tool("name,area_m2,people\nFocus Room 2,12,1\nfocus  room,8,1\n"
                             "Hall,5,\n", "--history", "history.csv")
        self.assertEqual([r["space_type"] for r in rows[:3]], ["Office", "Office", "Hall"])
        self.assertTrue(rows[0]["classified_by"].startswith('history "Focus Room 1"'))
        self.assertTrue(rows[2]["classified_by"].startswith("keyword"))
        rows = self.run_tool("name,area_m2,space_type,people\nFocus Room 3,5,Hall,\n",
                             "--history", "history.csv")
        self.assertEqual(rows[0]["classified_by"], "manual")
        with hist.open("a", encoding="utf-8") as f:
            f.write("Ghost,Missing Type,,,\n")
        rows = self.run_tool("name,area_m2,people\nGhost,5,1\n", "--history", "history.csv",
                             "--strict", status=1)
        self.assertIn("history type", rows[0]["review"])
        self.run_tool("name,area_m2\nOffice,5\n", "--remember", status=2)

    def test_plausibility_checks(self):
        rows = self.run_tool("name,area_m2,people,installed_w\nOffice,10,50,10\nOffice 2,100,1,100\n"
                             "Office 3,100,10,5000\nOffice 4,20000,10,100\nOffice 5,100,0,100\n",
                             "--strict", status=1)
        self.assertIn("people/m2 > 1", rows[0]["review"])
        self.assertIn("people/m2 < 0.02", rows[1]["review"])
        self.assertIn("allowance", rows[2]["review"])
        self.assertIn("ft2 entered", rows[3]["review"])
        self.assertEqual(rows[4]["review"], "")
        rows = self.run_tool([dict(name="Office", area_m2=100, model_area_m2=130, people=10)],
                             "--strict", status=1)
        self.assertIn("model_area_m2", rows[0]["review"])
        rows = self.run_tool("name,area_m2,people\nOffice,10,50\n", "--max_density", "0")
        self.assertEqual(rows[0]["status"], "OK")
        self.run_tool("name,area_m2\nOffice,5\n", "--area_diff", "-1", status=2)

    def test_exhaust_from_drawing(self):
        (self.root / "oa_x.csv").write_text(
            "space_type,rp_cfm_per_person,ra_cfm_per_ft2,default_people_per_1000ft2,source_note\n"
            "Office,5,0.1,10,\nHall,0,0.1,,check exhaust\n")
        (self.root / "fx.csv").write_text("room,toilet,urinal,lavatory\nWC,2,1,3\nOffice,0,0,0\n"
                                          "(outside rooms),1,0,0\n")
        data = ("name,area_m2,space_type,people,exhaust_rate_cfm,exhaust_units\nWC,10,Hall,,,\n"
                "Office,20,,2,,\nWC 2,5,Hall,,,\nWC 3,5,Hall,,10,4\n")
        rows = self.run_tool(data, "--oa", "oa_x.csv", "--fixtures", "fx.csv",
                             "--exhaust_rate", "50", "--strict", status=1)
        self.assertEqual(float(rows[0]["exhaust_units"]), 3)
        self.assertEqual(float(rows[0]["exhaust_cfm"]), 150)
        self.assertIn("toilet 2", rows[0]["exhaust_from"])
        self.assertEqual((rows[1]["status"], float(rows[1]["exhaust_cfm"])), ("OK", 0))
        self.assertIn("no exhaust fixtures", rows[2]["review"])
        self.assertEqual((rows[3]["exhaust_from"], float(rows[3]["exhaust_cfm"])), ("input", 40))
        rows = self.run_tool(data, "--oa", "oa_x.csv", "--fixtures", "fx.csv", "--strict", status=1)
        self.assertIn("exhaust_rate_cfm", rows[0]["review"])
        self.run_tool(data, "--exhaust_rate", "5", status=2)

    @unittest.skipUnless(find_spec("openpyxl") and find_spec("xlsxwriter"), "optional Excel dependencies")
    def test_excel_review_roundtrip(self):
        import openpyxl
        data = "name,area_m2,people\nMystery,10,1\nOffice,10,1\n"
        path = self.run_tool(data, "--strict", status=1, fmt="xlsx")
        book = openpyxl.load_workbook(path)
        ws = book["Review Required"]
        head = [c.value for c in ws[1]]
        self.assertEqual(ws.cell(2, 2).value, "Mystery")
        self.assertTrue(ws.data_validations.dataValidation)
        ws.cell(2, head.index("Confirm space_type") + 1, "Office")
        book.save(path)
        rows = self.run_tool(data, "--history", "history.csv", "--apply_review", "output.xlsx",
                             "--strict")
        self.assertEqual(rows[0]["space_type"], "Office")
        self.assertTrue(rows[0]["classified_by"].startswith("history"))
        ws.cell(2, head.index("Confirm space_type") + 1, "Nope")
        book.save(path)
        self.run_tool(data, "--history", "history.csv", "--apply_review", "output.xlsx", status=2)


if __name__ == "__main__":
    unittest.main()
