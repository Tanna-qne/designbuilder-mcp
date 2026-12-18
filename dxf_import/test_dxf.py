"""End-to-end regression tests with synthetic millimetre plans."""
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


if __name__ == "__main__":
    unittest.main()
