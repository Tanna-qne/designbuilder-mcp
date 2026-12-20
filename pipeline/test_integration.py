"""Offline contract checks. Fixtures contain no solver output or client data."""
import csv
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import flow
from prep_io import save


def read(p):
    return json.loads(p.read_text(encoding="utf8"))


class Integration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "建模核對"
        self.src.mkdir()

    def put(self, file, data):
        (self.src/file).write_text(json.dumps(data), encoding="utf8")

    def model(self):
        floors, zones = [], []
        for level in ("F01", "F02"):
            room = dict(name=level+" Office", use="辦公", polygon=[[0,0],[4,0],[4,3],[0,3]])
            floors.append(dict(label=level, height=3, rooms=[room]))
            zones.append(dict(room, block=level, area=12))
        self.put("layout.json", dict(floors=floors))
        self.put("zones.json", zones)
        save(self.src/"office-readback.csv",
             "floor,elevation_m,height_m,zones,xml_windows,outline_m2,db_zone_m2".split(","),
             [["F01",0,3,1,0,12,10],["F02",3,3,1,0,12,10]])

    def mismatched(self):
        save(self.src/"rooms.csv", "room_id name area_m2 cooling_kw heating_kw".split(),
             [["R01","Office",30,1,1]])
        save(self.src/"cooling.csv", ["timestamp","R99"], [["2024-01-01 00:00",1]])

    def test_multilevel(self):
        self.model()
        data = read(flow.run(self.src)/"project.json")
        self.assertEqual(len(data["rooms"]), 2)
        self.assertEqual(len(data["area_audit"]), 2)
        self.assertEqual(data["status"], "待复核")

    def test_silent_skip(self):
        self.model()
        save(self.src/"hourly.csv",["timestamp","base_kwh"],[["2024-01-01 00:00",1]])
        dest = flow.run(self.src)
        self.assertTrue((dest/"manifest.csv").is_file())
        self.assertEqual(len(read(dest/"project.json")["rooms"]),2)
        self.assertIn("待复核",(dest/"dashboard.html").read_text(encoding="utf8"))

    def test_id_mismatch(self):
        self.mismatched()
        with self.assertRaisesRegex(ValueError,"R01.*R99|R99.*R01"):
            flow.run(self.src)

    def test_only_dxf(self):
        import ezdxf
        doc = ezdxf.new()
        doc.units = 4
        m = doc.modelspace()
        m.add_lwpolyline([(0,0),(6000,0),(6000,4000),(0,4000)],close=True,
                         dxfattribs={"layer":"A-WALL"})
        m.add_text("Office",dxfattribs={"layer":"A-TEXT","insert":(1000,2000)})
        doc.saveas(self.src/"plan.dxf")
        dest = flow.run(self.src)
        self.assertTrue((dest/"review/room_review.xlsx").exists())
        self.assertEqual(len(read(dest/"project.json")["rooms"]),1)

    def test_mixed_batch(self):
        self.mismatched()
        good = self.root/"good"
        good.mkdir()
        save(good/"hourly.csv",["timestamp","base_kwh"],[["2024-01-01 00:00",1]])
        folder,n = flow.batch(self.root)
        self.assertEqual(n,1)
        self.assertEqual(len(list(folder.glob("*/dashboard.html"))),1)
        self.assertIn("R99",(folder/"index.csv").read_text(encoding="utf-8-sig"))
