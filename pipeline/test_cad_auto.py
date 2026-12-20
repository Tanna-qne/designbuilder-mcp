"""Geometry-only, synthetic CAD checks. Do not require vendor drawings."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

import ezdxf
sys.path.insert(0,str(Path(__file__).resolve().parent))
import flow
import cad_auto


class Drawings(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder=Path(temp.name)
        self.doc=ezdxf.new()
        self.doc.units=4
        self.m=self.doc.modelspace()

    def room(self,x=0,floor=1,name="Office",area=True):
        attrs={"layer":f"L{floor}-ROOM"}
        self.m.add_lwpolyline([(x,0),(x+3000,0),(x+3000,4000),(x,4000)],close=True,dxfattribs=attrs)
        for y,t in [(1500,name),(1000,"12 m²" if area else "")]:
            if t:
                self.m.add_text(t,dxfattribs={"layer":f"L{floor}-ROOM-NAME","insert":(x+1200,y)})

    def result(self):
        for layer in {e.dxf.layer for e in self.m}:
            if layer not in self.doc.layers:
                self.doc.layers.add(layer)
        self.doc.saveas(self.folder/"test.dxf")
        dest=flow.run(self.folder)
        return json.loads((dest/"project.json").read_text(encoding="utf8"))

    def test_shared_xy_floors(self):
        for k in [1,2]:
            self.room(floor=k)
            self.room(3000,k)
        project=self.result()
        self.assertEqual(len(project["rooms"]),4)
        for uid,r in project["rooms"].items():
            self.assertEqual(r["name"],"Office")
            self.assertTrue(r["adjacent"].startswith(r["floor"]+"/"))
            self.assertEqual(r["area_m2"],12)

    def test_cross_units_need_evidence(self):
        self.doc.units=0
        self.room()
        self.room(3000)
        with self.assertRaisesRegex(ValueError,"单位"):
            self.result()

    def test_infer_from_three_annotations(self):
        self.doc.units=1
        for x in [0,3000,6000]:
            self.room(x)
        data=self.result()
        self.assertEqual(data["cad"]["scale"],.001)
        self.assertEqual(data["cad"]["basis"],"annotations")
        self.assertEqual(data["status"],"待复核")

    def test_exclude_terrace_and_pair_gap(self):
        self.room()
        self.room(3120)
        self.room(6120,name="Balcony")
        data=self.result()
        self.assertEqual(data["cad"]["omitted"],1)
        self.assertEqual(len(data["rooms"]),2)
        for r in data["rooms"].values():
            self.assertAlmostEqual(r["model_area_m2"],12.24)
            self.assertAlmostEqual(r["area_m2"],12)
            self.assertTrue(r["adjacent"])

    def test_duplicate_boundary(self):
        self.room()
        self.room()
        with self.assertRaisesRegex(ValueError,"重叠"):
            self.result()

    def test_labels_and_units(self):
        self.assertEqual(cad_auto.role("A-WALL-PATT"),"")
        self.assertEqual(cad_auto.role("M-ANNO"),"")
        self.assertEqual(cad_auto.role("PLAN-WALLS"),"wall")
        self.assertEqual(cad_auto.role("間取り2階"),"space")
        self.assertEqual(cad_auto.role("房间名称"),"label")
        self.assertEqual(cad_auto.annotation("S = 13,2 m²"),("m2",13.2))
        self.assertAlmostEqual(cad_auto.annotation("100 SF")[1],9.290304)
        self.assertEqual(cad_auto.level("部屋名2階"),"F02")
