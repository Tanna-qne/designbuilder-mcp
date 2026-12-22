import unittest
from copy import deepcopy

from shapely.geometry import box, Point
from cad_wall_faces import bridge, centerlines, extend, faces, reconstruct
from cad_room_topology import adjacent
from cad_calibration import calibrate
from cad_review_zones import plan_for
from test_cad_calibration import sample


class WallTests(unittest.TestCase):
    def test_pair_and_extend(self):
        runs = {(i,h):[(.1,3.9)] for i in (0,1) for h in (-.1,.1,3.9,4.1)}
        center, widths = centerlines(runs)
        self.assertEqual(widths,[.2])
        polys,_ = faces(extend(center))
        self.assertEqual([p.area for p in polys],[16])
        self.assertFalse(centerlines({(0,0):[(0,3)],(0,.15):[(2,5)]})[0])

    def test_symbol_required(self):
        runs = {(0,0):[(0,2),(3,5)]}
        self.assertFalse(bridge(runs,[],False)[1])
        self.assertEqual(bridge(runs,[Point(2,.1)],False)[0][0,0],[(0,5)])

    def test_contacts_and_links(self):
        cells = dict(a=box(0,0,2,2),b=box(2,0,4,2),c=box(4,2,6,4),
                     d=box(4.2,0,6,2),e=box(4.05,0,4.1,1))
        result = adjacent(cells,[("b","c"),("a","b")],max_gap=.3)
        self.assertEqual(result["links"],[("a","b")])
        self.assertEqual(result["orphan"],[("b","c")])
        self.assertIn(("b","d"),result["blocked"])
        self.assertIn(("b","e"),result["potential"])
        cells["b"] = box(1,0,4,2)
        self.assertIn(("a","b"),adjacent(cells)["overlaps"])

    def test_incomplete(self):
        h = reconstruct(dict(lines=[],labels=[],arcs=[],scale=None,incomplete={"missing":1}))
        self.assertFalse(h["ready_3d"])
        self.assertEqual(h["status"],"incomplete")

    def test_local_scale(self):
        for reverse in (False,True):
            for size,state in [("8m X 6m","reject"),(None,"hold"),("4m X 3m","supported")]:
                obj = sample()
                second = deepcopy(obj["views"][0])
                second["bounds"] = (20,0,28.2,3)
                for room in second["rooms"]:
                    room["ring"] = [(x+20,y) for x,y in room["ring"]]
                obj["views"].append(second)
                if reverse:
                    obj["views"].reverse()
                texts = [("4m X 3m",x,1) for x in (1,6)]
                if size:
                    texts.extend((size,x,1) for x in (21,26))
                obj["calibration"] = calibrate(dict(evidence=dict(texts=texts)),obj)
                obj["scale_unconfirmed"] = obj["calibration"]["state"]!="supported"
                self.assertEqual(second["calibration"]["state"],state)
                self.assertTrue(plan_for(obj,1+int(reverse)))
                if state=="supported":
                    self.assertTrue(plan_for(obj,2-int(reverse)))
                else:
                    with self.assertRaises(ValueError):
                        plan_for(obj,2-int(reverse))
    def test_lost_neighbour_pair(self):
        from cad_review_zones import verify
        cells = [dict(name=str(i),polygon=list(box(i,0,i+1,1).exterior.coords)) for i in range(3)]
        plan = dict(floors=[dict(rooms=cells)])
        def side(a,b):
            return dict(identifier=f"{a}-{b}",face_type="Wall",boundary_condition=dict(
                type="Surface",boundary_condition_objects=[f"{b}-{a}",str(b)]))
        rooms = [dict(identifier=str(i),faces=[]) for i in range(3)]
        for a,b in [(0,1),(1,0),(1,2),(2,1)]:
            rooms[a]["faces"].append(side(a,b))
        self.assertEqual(verify(dict(rooms=rooms),plan)["shared_faces"],2)
        rooms[1]["faces"].pop()
        rooms[2]["faces"].clear()
        with self.assertRaises(ValueError):
            verify(dict(rooms=rooms),plan)
