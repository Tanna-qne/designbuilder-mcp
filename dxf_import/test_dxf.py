"""End-to-end regression tests with synthetic millimetre plans."""
import csv
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET

import ezdxf

HERE = Path(__file__).resolve().parent


class PlanTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)

    def script(self, name, *args, success=True):
        result = subprocess.run([sys.executable, HERE / name, *args],
                                capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result

    def test_plan_openings(self):
        doc = ezdxf.new()
        doc.units = 1
        m = doc.modelspace()
        for y in (0, 5, 10):
            m.add_line((20, y), (60, y), dxfattribs={"layer": "A-GLAZ"})
        for x, end in [(0, (0, 30)), (100, (130, 0))]:
            m.add_arc((x, 0), 30, 0, 90, dxfattribs={"layer": "A-DOOR"})
            m.add_line(end, (x, 0), dxfattribs={"layer": "A-DOOR"})
        doc.saveas(self.out / "test.dxf")
        self.script("prepare_inch_plan.py", self.out / "test.dxf", self.out)
        spans = self.out / "openings.json"
        data = json.loads(spans.read_text())
        self.assertEqual(data["doors"][0]["ends"][1], [.762, 0])
        self.assertEqual(data["doors"][1]["ends"][1], [2.54, .762])
        self.assertEqual(data["windows"], [[[.508, .127], [1.524, .127]]])
        rooms = self.out / "rooms.json"
        rooms.write_text(json.dumps({"rooms": [{"name": "Living",
                          "polygon_m": [[0, 0], [5, 0], [5, 4], [0, 4]]}]}))
        args = ("rooms_to_gbxml.py", rooms, "--openings", spans, "--wwr", "0", "--out", self.out)
        self.script(*args)
        self.assertEqual(len(ET.parse(self.out / "dxf_model.xml").findall(".//{*}Opening")), 1)
        data["windows"] = [[[.5, 1], [1.5, 1]]]
        spans.write_text(json.dumps(data))
        self.assertIn("needs review", self.script(*args, success=False).stderr)

    def plan(self, gap, block=False):
        doc = ezdxf.new()
        doc.units = 4
        m = doc.modelspace()
        for x, label in ((0, "R&D Office"), (5000 + gap, "车库")):
            poly = [(0, 0), (5000, 0), (5000, 4000), (0, 4000)]
            if block and x:
                doc.blocks.new("walls").add_lwpolyline(poly, close=True)
                m.add_blockref("walls", (x, 0), dxfattribs={"layer": "a-wall"})
            else:
                m.add_lwpolyline([(x+u, v) for u, v in poly], close=True,
                                 dxfattribs={"layer": "A-WALL"})
            m.add_text(label, dxfattribs={"layer": "A-TEXT", "insert": (x+1000, 2000)})
        doc.saveas(self.out / "plan.dxf")
        self.script("dxf_rooms.py", self.out / "plan.dxf", "--scale", "0.001",
                    "--close", "500", "--wall_max", "300", "--line_buf", "25",
                    "--out", self.out)
        ET.parse(self.out / "plan.svg")
        path = self.out / "rooms.json"
        rooms = json.loads(path.read_text(encoding="utf-8"))["rooms"]
        self.assertEqual([r["area_m2"] for r in rooms], [20, 20])
        self.assertTrue(all(len(r["polygon_m"]) >= 4 for r in rooms))
        output = self.script("rooms_to_gbxml.py", path, "--out", self.out)
        self.assertIn("unconditioned", output.stdout)
        self.assertIn("2019::MediumOffice::OpenOffice", output.stdout)
        xml = self.out / "dxf_model.xml"
        self.script("check_gbxml.py", xml)
        root = ET.parse(xml)
        self.assertEqual(len(root.findall(".//{*}Space")), 2)
        self.assertEqual(len(root.findall(".//{*}Opening")), 8 if gap > 300 else 6)
        self.assertEqual(len(root.findall(".//{*}Surface[@surfaceType='InteriorWall']")),
                         0 if gap > 300 else 1)

    def test_shared_walls(self):
        for gap in (0, 200, 300):
            with self.subTest(gap=gap):
                self.plan(gap, block=gap == 300)

    def test_detached(self):
        self.plan(5000)

    def test_invalid_geometry_stops_export(self):
        path = self.out / "bad.json"
        path.write_text('{"rooms":[{"name":"Office","polygon_m":[]}]}')
        self.script("rooms_to_gbxml.py", path, "--out", self.out, success=False)
        self.assertFalse((self.out / "dxf_model.xml").exists())

    def test_check_gbxml_usage(self):
        self.assertIn("Usage", self.script("check_gbxml.py", success=False).stderr)
        bad = self.out / "bad.xml"
        bad.write_text("<gbXML>")
        self.assertIn("Cannot read", self.script("check_gbxml.py", bad, success=False).stderr)

    def test_bad_manual_use(self):
        path = self.out / "r.json"
        path.write_text('{"rooms":[{"name":"Office","polygon_m":[[0,0],[5,0],[5,4],[0,4]]}]}')
        self.script("rooms_to_gbxml.py", path, "--set", "Office=不存在", "--out", self.out,
                    success=False)

    def test_fixture_counts(self):
        doc = ezdxf.new()
        doc.units = 6  # deliberately wrong header: rooms.json scale must win
        m = doc.modelspace()
        doc.blocks.new("WC-01").add_lwpolyline([(0, 0), (400, 0), (400, 700), (0, 700)], close=True)
        for x in (500, 1500):  # insert point on the corner, symbol centre inside the room
            m.add_blockref("WC-01", (x, 500), dxfattribs={"layer": "P-FIXT"})
        doc.blocks.new("FIXT-XYZ").add_circle((0, 0), 200)
        m.add_blockref("FIXT-XYZ", (3000, 1000))
        lav = {"layer": "FIXTURE-LAV"}
        m.add_lwpolyline([(6000, 1000), (6600, 1000), (6600, 1500), (6000, 1500)], close=True, dxfattribs=lav)
        m.add_lwpolyline([(6100, 1100), (6500, 1100), (6500, 1400), (6100, 1400)], close=True, dxfattribs=lav)
        m.add_circle((8000, 1000), 20, dxfattribs=lav)  # bolt-sized detail, not an item
        doc.saveas(self.out / "fx.dxf")
        rooms = self.out / "fx_rooms.json"
        rooms.write_text(json.dumps({"scale": 0.001, "rooms": [
            {"name": "WC", "polygon_m": [[0, 0], [5, 0], [5, 4], [0, 4]]},
            {"name": "Lab", "polygon_m": [[5, 0], [10, 0], [10, 4], [5, 4]]}]}))

        def counts(*extra):
            self.script("dxf_fixtures.py", self.out / "fx.dxf", "--rooms", rooms, *extra, "--out", self.out)
            with (self.out / "fixtures_by_room.csv").open(encoding="utf-8-sig") as f:
                return {r.pop("room"): {k: int(v) for k, v in r.items() if int(v)} for r in csv.DictReader(f)}

        self.assertEqual(counts(), {"WC": {"toilet": 2, "unclassified": 1}, "Lab": {"lavatory": 1}})
        self.assertEqual(counts("--rule", "shower=xyz")["WC"], {"toilet": 2, "shower": 1})
        self.script("dxf_fixtures.py", self.out / "fx.dxf", "--rooms", rooms, "--scale", "1",
                    "--out", self.out, success=False)
        self.script("dxf_fixtures.py", self.out / "fx.dxf", "--rule", "bad", "--out", self.out,
                    success=False)


if __name__ == "__main__":
    unittest.main()
