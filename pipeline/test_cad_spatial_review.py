import unittest

from shapely.geometry import Point, LineString, box, Polygon
import ezdxf

import cad_mainland_review as cn
import cad_spatial_review as sr


def room(i, p):
    return dict(id=i, ring=list(p.exterior.coords), labels=['room'])


class SpatialReviewTests(unittest.TestCase):
    def test_mixed_rescue_preserves_default_and_ignores_dimensions(self):
        doc = ezdxf.new()
        m = doc.modelspace()
        layer = 'A-WALL-DIM'
        for y in (0, 200, 3000, 3200, 6000, 6200, 9000, 9200):
            m.add_line((0,y),(4000,y),dxfattribs={'layer':layer})
        for tag in (layer,'DIM','A-WALL-DIM-FURN'):
            m.add_line((6000,6000),(9000,6000),dxfattribs={'layer':tag})
        args = m, [], (-100,-100,10000,10000), .001
        self.assertFalse(cn.extract(*args)['lines'])
        data = cn.extract(*args,auto_mixed=True)
        self.assertEqual(len(data['lines']),8)
        self.assertEqual(data['mixed'][0]['total'],9)
        self.assertFalse(sr.mixed_name('墙体-尺寸-家具'))

    def test_door_needs_gap_and_symbol(self):
        frame = dict(angle=0,scale=1)
        wall = {(0,0):[(0,1),(2,4)]}
        def detect(x,y,layer):
            data = dict(lines=[[1,0,x,y,'other',layer]],arcs=[])
            return sr.door_cuts(data,frame,wall)
        self.assertEqual(len(detect(1,1,'door')),1)
        self.assertEqual(len(detect(1.6,.8,'门')),1)
        self.assertFalse(detect(1,1,'window'))
        self.assertFalse(detect(2,0,'door'))
        self.assertFalse(detect(1,.5,'door'))

    def test_partition_without_wall_is_quarantined_on_both_sides(self):
        rooms = [room(1,box(0,0,3,3)),room(2,box(3,0,6,3))]
        support = [box(0,0,6,3).boundary]
        held = sr.screen(rooms,support)
        self.assertEqual(len(held),2)
        self.assertEqual(sr.suspect_splits(rooms,held)[0]['rooms'],[1,2])
        support.append(LineString([(3,0),(3,3)]))
        self.assertFalse(sr.screen(rooms,support))

    def test_courtyard_and_disconnected_wings(self):
        shell = Polygon(box(0,0,10,10).exterior,[box(3,3,6,6).exterior])
        labels = [(Point(i,1),'x') for i in (1,2,8)]
        result = sr.outline([shell],labels)
        self.assertTrue(result['all_anchors_in_one_loop'])
        self.assertEqual(len(result['parts'][0]['holes']),1)
        self.assertFalse(sr.outline([shell],labels,box(0,0,10,10))['all_anchors_in_one_loop'])
        result = sr.outline([shell,box(12,0,15,4)],labels+[(Point(13,1),'x')])
        self.assertFalse(result['all_anchors_in_one_loop'])
        self.assertEqual(len(result['parts']),2)

    def test_corridor_requires_both_sides_clear_and_supported(self):
        doors, rooms = [], []
        for i,x in enumerate((2,5,8)):
            h,k = (2.2,2) if i==1 else (-.2,0)
            rooms.append(room(i,box(x-1,h,x+1,h+(3 if i==1 else -3))))
            doors.extend(LineString([(x-.5,y),(x+.5,y)]) for y in (h,k))
        sides = [LineString([(1,y),(9,y)]) for y in (0,2)]
        result = sr.corridors(rooms,doors,sides)
        self.assertEqual(result[0]['rooms'],[0,1,2])
        self.assertTrue(result[0]['open_ends'])
        self.assertFalse(sr.corridors(rooms,doors,sides[:1]))
        self.assertFalse(sr.corridors(rooms,doors,sides+[LineString([(4,0),(4,2)])]))
        self.assertFalse(sr.corridors(rooms,doors[:4],sides))

    def test_loop_must_also_include_corridor(self):
        labels = [(Point(i,1),'x') for i in (1,2,8)]
        strip = dict(ring=list(box(2,5,8,7).exterior.coords))
        result = sr.outline([box(0,0,10,4)],labels,strips=[strip])
        self.assertTrue(result['all_anchors_in_one_loop'])
        self.assertEqual(result['uncovered_corridors'],[0])
        self.assertEqual(result['status'],'incomplete')
        self.assertFalse(result['verified'])

    def test_open_wall_is_not_filled_by_hull(self):
        runs = {(0,0):[(0,5)],(0,4):[(0,5)],(1,0):[(0,4)],(1,5):[(0,2),(3,4)]}
        frame = dict(scale=1,angle=0)
        data = dict(lines=[],arcs=[])
        _,_,faces,_ = sr.bounded(data,frame,runs,runs)
        self.assertEqual(faces,[])
        data['lines']=[[5,2,4,2,'other','door']]
        _,_,faces,_ = sr.bounded(data,frame,runs,runs)
        self.assertEqual(len(faces),1)
        self.assertAlmostEqual(faces[0].area,20)

    def test_repetitive_strokes_are_reported_without_removing_walls(self):
        runs = {(0,i*.28):[(0,1.2)] for i in range(9)}
        self.assertEqual(len(sr.repetitive_runs(runs)),9)
        self.assertFalse(sr.repetitive_runs({(0,i*3.):[(0,1.2)] for i in range(9)}))

    def test_exterior_strokes_prevent_premature_acceptance(self):
        labels = [(Point(i,1),'x') for i in (1,2,8)]
        walls = [LineString([(0,6),(9,6)]), LineString([(0,40),(9,40)])]
        result = sr.outline([box(0,0,10,4)],labels,wall_lines=walls)
        self.assertEqual(len(result['exterior_strokes']),1)
        self.assertEqual(result['status'],'incomplete')
