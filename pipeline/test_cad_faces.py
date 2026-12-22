"""Synthetic invariants for the offline reconstruction and room exam."""
import json
from importlib.util import find_spec
from pathlib import Path
import tempfile
import unittest

import ezdxf
from shapely.geometry import box, LineString
from cad_faces import net_faces, recover
from cad_exam import compare, grade, match, roster


def lines(*polys):
    return [LineString((a,b)) for p in polys for a,b in zip(p.exterior.coords, list(p.exterior.coords)[1:])]


class NetFaces(unittest.TestCase):
    def setUp(self):
        self.walls = lines(box(0,0,10,6), box(.25,.25,4.9,5.75), box(5.1,.25,9.75,5.75))

    def test_preserve_net_area_and_island(self):
        faces, small = net_faces(self.walls + lines(box(2,2,3,3)), 1.5)
        self.assertEqual(len(faces), 2)
        self.assertEqual(sum(len(p.interiors) for p in faces), 1)
        self.assertAlmostEqual(sum(p.area for p in faces), 2*4.65*5.5-1)
        self.assertFalse(small)

    def test_reject_open_crossing_and_single_outlines(self):
        self.assertIsNone(net_faces(self.walls[:-1], 1.5))
        self.assertIsNone(net_faces(self.walls + [LineString([(0,3),(10,3)])], 1.5))
        self.assertIsNone(net_faces(lines(box(0,0,10,5),box(12,0,20,5)), 1.5))

    def test_fallback_scope_and_scale(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = ezdxf.new("R2010")
            doc.units = 4
            doc.layers.add("Walls")
            for p in self.walls:
                a,b = [[x*1000,y*1000] for x,y in p.coords]
                doc.modelspace().add_line(a,b,dxfattribs={"layer":"Walls"})
            path = Path(tmp)/"test.dxf"
            doc.saveas(path)
            opts = dict(exact_layers={"wall":["Walls"]}, scale=.001)
            error = "Overlapping rooms 1 and 2"
            result = recover(path,opts,error)
            self.assertAlmostEqual(result["rooms"][0]["area_m2"], 4.65*5.5)
            self.assertIsNone(recover(path,opts,"no walls"))
            self.assertIsNone(recover(path,dict(opts,manual_keys=["close"]),error))
            doc.modelspace().add_arc((1,2),2,0,90,dxfattribs={"layer":"Walls"})
            doc.saveas(path)
            self.assertIsNone(recover(path,opts,error))


class Exam(unittest.TestCase):
    def test_leakage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for group in ("train","val","test"):
                (root/(group+".jsonl")).write_text(json.dumps(dict(id="S1-P1-F1",site="1",plan="1",
                    floor="1",split=group,vectors="vectors/S1-P1-F1.json")))
            with self.assertRaisesRegex(ValueError, "leakage"):
                roster(root)

    def test_regression(self):
        base = dict(id="A", style="named", matches=5, extra=0, iou_sum=4.5, method="walls",
                    dxf_sha256="a",vector_sha256="b")
        self.assertTrue(compare([dict(base,matches=4)],[base]))
        self.assertTrue(compare([dict(base,extra=1)],[base]))
        self.assertFalse(compare([base],[base]))
        with self.assertRaises(ValueError):
            compare([dict(base,dxf_sha256="c")],[base])

    @unittest.skipUnless(find_spec("scipy"), "optional exam dependency")
    def test_assignment_and_overlap(self):
        self.assertEqual(len(match([[.99,.5],[.5,.49]])),2)
        a,b=box(0,0,1,1),box(1,0,2,1)
        merged=grade([box(0,0,2,1)], [a,b])
        self.assertEqual(len(merged["missed"]),1)
        self.assertEqual(grade([], [a,b])["missed"],[0,1])
        with self.assertRaises(ValueError):
            grade([a,a], [a,b])
