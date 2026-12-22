"""Generated fixtures for the failed-CAD review branch, independent of real filenames."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import ezdxf
import flow
from cad_rescue import analyse, category, extract, try_review


class RescueTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.file = self.root/"case.dxf"
        self.doc = ezdxf.new("R2010")
        self.doc.units = 6
        self.m = self.doc.modelspace()

    def plan(self, x, layer="0", labels=True):
        def rectangle(a,b,c,d):
            self.m.add_lwpolyline([(x+a,b),(x+c,b),(x+c,d),(x+a,d)],
                                  close=True,dxfattribs={"layer":layer})
        rectangle(0,0,12,6)
        for i, room in enumerate(["Office","Kitchen","Bedroom"]):
            rectangle(4*i+.1,.1,4*i+3.9,5.9)
            if labels:
                self.m.add_text(room,dxfattribs={"insert":(x+2+4*i,3),"height":.2})

    def test_exclusions(self):
        for layer in ("E-WIRE", "P-HVAC", "Lighting", "插座配線"):
            self.assertEqual(category(layer), "mep")
        self.assertEqual(category("CHAIR"), "furniture")
        self.assertEqual(category("DIMENSIONS"), "annotation")
        self.assertEqual(category("0"), "other")

    def test_mixed_sheet(self):
        self.plan(0)
        self.plan(20)
        self.plan(45, "A-FURN")
        self.m.add_line((0,3),(55,3),dxfattribs={"layer":"Light load wiring"})
        self.m.add_line((0,2),(55,2),dxfattribs={"layer":"DIM"})
        self.doc.saveas(self.file)
        old = self.file.read_bytes()
        summary,path = try_review(self.file,self.root,"未找到可分辨的牆線")
        self.assertEqual(self.file.read_bytes(),old)
        self.assertEqual(summary["views"],2)
        result = json.loads(path.with_name("views.json").read_text("utf8"))
        self.assertTrue(result["review_only"])
        self.assertEqual(result["counts"]["mep"],1)
        self.assertEqual(result["counts"]["furniture"],16)
        self.assertFalse(result["scale_unconfirmed"])
        self.assertEqual(summary["single"],6)
        self.assertEqual(len(ezdxf.readfile(path.with_name("part-01.dxf")).modelspace().query("LWPOLYLINE")),3)

    def test_no_plan_evidence(self):
        self.plan(0,labels=False)
        self.doc.saveas(self.file)
        self.assertFalse(analyse(extract(self.file))["views"])
        self.assertEqual(try_review(self.file,self.root,"unrelated error"),(None, ""))

    def test_furniture_only(self):
        self.plan(0,"FURNITURE")
        self.doc.saveas(self.file)
        self.assertFalse(analyse(extract(self.file))["views"])

    def test_repeated_label_does_not_erase_room(self):
        from cad_calibration import calibrate
        from cad_review_zones import plan_for
        self.plan(0)
        for x in (2,6,10):
            self.m.add_text("3.8m X 5.8m",dxfattribs={"insert":(x,2)})
        self.m.add_text("Office",dxfattribs={"insert":(2,4)})
        self.doc.saveas(self.file)
        data = extract(self.file)
        result = analyse(data)
        view = result["views"][0]
        self.assertEqual(len(view["rooms"]),3)
        self.assertEqual(view["total_labels"],4)
        self.assertEqual(len(view["label_records"]),4)
        self.assertEqual(view["unassigned"],[])
        self.assertAlmostEqual(view["coverage"],.9183)
        self.assertTrue(any(r["missing"] for r in view["radii"]))
        result["calibration"] = calibrate(data,result)
        self.assertEqual(view["calibration"]["state"],"supported")
        with self.assertRaises(ValueError):
            plan_for(result)

    def test_service_text_cannot_supply_room_names(self):
        self.plan(0,labels=False)
        for x in (2,6,10):
            self.m.add_text("Office",dxfattribs={"insert":(x,3),"layer":"E-WIRE"})
        self.doc.saveas(self.file)
        self.assertFalse(extract(self.file)["labels"])
