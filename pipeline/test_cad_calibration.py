import unittest

from shapely.geometry import Point, box

from cad_calibration import calibrate
from cad_partitions import divide, strokes
from cad_review_zones import plan_for, verify


def sample():
    cells = [box(0,0,4,3), box(4.2,0,8.2,3)]
    view = dict(bounds=(0,0,8.2,3),arcs=5,rooms=[
        dict(ring=list(p.exterior.coords), holes=[], labels=["Office"]) for p in cells])
    return dict(views=[view], header_scale=.001, scale=1., angle=0.)


class CalibrationTests(unittest.TestCase):
    def test_dimension_veto(self):
        dims = [[str(i),i,1,4,"",["5'"]] for i in (60,72)]
        result = calibrate(dict(evidence=dict(dims=dims)), sample())
        self.assertEqual(result["state"],"reject")
        self.assertEqual(result["metres_per_unit"],.0254)
        for field, val in [(4,"5'"), (2,2), (3,2), (1,60)]:
            d = [r[:] for r in dims]
            d[1][field] = val
            self.assertEqual(calibrate(dict(evidence=dict(dims=d)),sample())["state"],"hold")

    def test_independent_rooms(self):
        def state(t,x):
            return calibrate(dict(evidence=dict(texts=[(t,1,1),(t,x,1)])), sample())["state"]
        self.assertEqual(state("4m X 3m",6),"supported")
        self.assertEqual(state("400 x 300",6),"likely")
        self.assertEqual(state("4m X 3m",2),"likely")
        self.assertEqual(state("4m X 3m",20),"likely")

    def test_wall_and_door(self):
        pts = [(Point(1,1),"A"),(Point(5,1),"B")]
        def attempt(kind, pts=pts):
            lines = [(3,0,3,1.5,kind),(3,2.4,3,4,kind)]
            return divide(box(0,0,6,4),pts,strokes(lines),[])
        result = attempt("wall")
        self.assertEqual(len(result),2)
        self.assertAlmostEqual(sum(p.area for p,l in result),24)
        for kind in ["mep","furniture","other","annotation"]:
            self.assertEqual(len(attempt(kind)),1)
        self.assertEqual(len(attempt("wall",[(Point(1,1),"OPEN KITCHEN"),pts[1]])),1)

    def test_trial_limits(self):
        obj = sample()
        with self.assertRaises(ValueError):
            plan_for(obj)
        obj.update(scale_unconfirmed=False,calibration=dict(state="supported",metres_per_unit=1.))
        plan = plan_for(obj)
        self.assertTrue(plan["geometry_only"])
        zones = plan["floors"][0]["rooms"]
        self.assertAlmostEqual(max(x for x,y in zones[0]["polygon"]),4.1)
        with self.assertRaises(ValueError):
            verify(dict(rooms=[dict(faces=[]),dict(faces=[])]),plan)
        obj["views"][0]["cuts"] = [{}]
        with self.assertRaises(ValueError):
            plan_for(obj)
