"""Synthetic plans only. No customer data or network services."""
import csv
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import ezdxf
import openpyxl

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
from review import Session, parser
from engine import Project
from exchange import read_edits


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.lpd = self.dir / "light.csv"
        self.lpd.write_text("space_type,keywords,lpd_w_per_ft2\nHall,hall;wc,1\nOffice,office,1\n")
        self.oa = self.dir / "air.csv"
        self.oa.write_text(
            "space_type,rp_cfm_per_person,ra_cfm_per_ft2,default_people_per_1000ft2,source_note\n"
            "Hall,0,0.1,,请复核排风\nOffice,5,0.06,5,\n", encoding="utf-8")
        self.file = self.dir / "test.dxf"
        self.rooms = self.dir / "rooms.json"
        self.fx = self.dir / "fixtures_by_room.csv"
        self.out = self.dir / "test.csv"

    def command(self, script, *args, code=0):
        result = subprocess.run([sys.executable, ROOT / script, *args], capture_output=True)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)

    def calculate(self, *args, code=0):
        self.command("lighting_oa/lighting_oa.py", self.rooms, "--lpd", self.lpd,
                     "--oa", self.oa, "--out", self.out, "--strict", *args, code=code)
        if code != 2 and self.out.suffix == ".csv":
            with self.out.open(encoding="utf-8-sig") as fp:
                return list(csv.DictReader(fp))

    def plan(self):
        doc = ezdxf.new()
        doc.units = 4
        m = doc.modelspace()
        for x in (0, 5200):
            m.add_lwpolyline([(x, 0), (x+5000, 0), (x+5000, 4000), (x, 4000)],
                             close=True, dxfattribs={"layer": "A-WALL"})
            m.add_text("WC", dxfattribs={"layer": "A-TEXT", "insert": (x+1000, 1000)})
        doc.blocks.new("TOILET").add_circle((0, 0), 100)
        for x in (1000, 6200, 8000):
            m.add_blockref("TOILET", (x, 2000))
        doc.saveas(self.file)

    def test_mm_duplicate_labels_and_missing_exhaust(self):
        self.plan()
        self.command("dxf_import/dxf_rooms.py", self.file, "--out", self.dir)
        data = json.loads(self.rooms.read_text(encoding="utf-8"))["rooms"]
        self.assertEqual([(r["name"], r["area_m2"]) for r in data], [("WC", 20)]*2)
        self.command("dxf_import/dxf_fixtures.py", self.file, "--rooms", self.rooms, "--out", self.dir)
        args = ["--fixtures", self.fx, "--exhaust_rate", "50"]
        rows = self.calculate(*args)
        self.assertEqual([float(r["exhaust_cfm"]) for r in rows], [50, 100, 150])
        for text in ("room,toilet\n", "room,toilet\nWC,3\n"):
            self.fx.write_text(text)
            rows = self.calculate(*args, code=1)
            self.assertTrue(all(not r["exhaust_cfm"] for r in rows))

    def test_independent_uses(self):
        self.rooms.write_text('{"rooms":[{"name":"Office / Hall","area_m2":20}]}')
        rows = self.calculate(code=1)
        self.assertIn("AMBIGUOUS", rows[0]["review"])

    def test_desktop_options(self):
        from desktop import options
        fields = dict(source=str(HERE / "example.csv"), project="P1", version="DEMO",
                      directory=str(self.dir), unit="auto", lpd="", oa="", decisions="", ez="1")
        session = Session(options(fields, False, False))
        self.assertTrue((session.save() / "review.xlsx").exists())
        with self.assertRaises(ValueError):
            options(dict(fields, lpd=str(self.lpd)), False, False)

    def test_standard_isolation(self):
        self.rooms.write_text('{"rooms":[{"name":"Focus Room 101","space_type":"Office","area_m2":20}]}')
        args = ["--history", self.dir / "history.csv"]
        self.calculate(*args, "--standard", "A", "--remember")
        self.rooms.write_text('{"rooms":[{"name":"Focus Room 202","area_m2":20}]}')
        self.assertEqual(self.calculate(*args, "--standard", "A")[0]["space_type"], "Office")
        self.assertFalse(self.calculate(*args, "--standard", "B", code=1)[0]["space_type"])

    def test_separate_workbook_edits_and_stale_source(self):
        self.rooms.write_text('{"rooms":[{"name":"Focus","area_m2":20},{"name":"Focus","area_m2":21}]}')
        self.out = path = self.dir / "review.xlsx"
        self.calculate(code=1)
        book = openpyxl.load_workbook(path)
        sheet = book["Review Required"]
        sheet["F2"], sheet["F3"] = "Office", "Hall"
        book.save(path)
        book.close()
        self.out = self.dir / "result.csv"
        args = ["--history", self.dir / "history.csv", "--apply_review", path]
        rows = self.calculate(*args, code=1)
        self.assertEqual([r["space_type"] for r in rows[:2]], ["Office", "Hall"])
        self.rooms.write_text(self.rooms.read_text().replace("21", "23"))
        self.calculate(*args, code=2)

    def session(self, source, *args):
        return Session(parser().parse_args([str(source), "--project", "P1", "--directory",
                                            str(self.dir), *map(str, args)]))

    def test_private_blocks(self):
        self.plan()
        session = self.session(self.file)
        self.assertEqual([r["counts"]["wc"] for r in session.rooms], [1, 2])
        self.assertNotIn("source", json.loads(session.model.read_text(encoding="utf-8")))
        self.assertTrue(all(r["exhaust_cfm"] is None for r in session.rows))
        self.assertTrue((session.save() / "review.xlsx").exists())

    def test_offline_roundtrip(self):
        source = HERE / "example.csv"
        session = self.session(source)
        self.assertIn("ft²", session.rows[7]["review"])
        self.assertIn("跨层", session.rows[6]["review"])
        self.assertEqual(session.rows[9]["confidence"], "多义")
        file = session.save() / "review.xlsx"
        self.assertFalse((self.dir / "decisions.sqlite3").exists())
        book = openpyxl.load_workbook(file)
        ws = book["人工确认"]
        ws["C10"], ws["K10"] = "Meeting", "是"
        book.save(file)
        book.close()
        for project, version in [("P2", "DEMO"), ("P1", "B")]:
            with self.assertRaises(ValueError):
                read_edits(Project(self.dir, project, version), file, session.rooms)
        explicit = self.session(source, "--remember", "--decisions", file)
        self.assertEqual(explicit.rows[8]["space_type"], "Meeting")
        self.assertNotEqual(explicit.save(), file.parent)
        later = self.session(source, "--remember")
        self.assertFalse(later.rows[8]["space_type"])
        self.assertIn("Meeting", later.rows[8]["previous"])
        self.assertFalse(Project(self.dir, "P2", "DEMO", remember=True).memory)
        self.assertFalse(Project(self.dir, "P1", "B", remember=True).memory)


if __name__ == "__main__":
    unittest.main()
