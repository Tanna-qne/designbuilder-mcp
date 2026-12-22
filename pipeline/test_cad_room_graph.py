import unittest
from shapely.geometry import LineString, Point

from cad_room_graph import context, close_gaps, recover, select, check_view
from cad_first_pass import audit_draft


def paired_rooms():
    lines = [(0,0,4,0),(4,0,8,0),(0,4,4,4),(4,4,8,4),(0,0,0,4),(8,0,8,4),
             (4,0,4,1.5),(4,2.4,4,4)]
    return dict(lines=[[*xy,'wall','A-WALL'] for xy in lines], scale=1.,
                arcs=[(4,1.5,.9)],labels=[(2,2,'room','Office'),(6,2,'room','Hall')])


class RoomGraphTests(unittest.TestCase):
    def test_shared_wall_and_hinge(self):
        data = paired_rooms()
        r = recover(data)
        self.assertEqual(r['named'],2)
        self.assertEqual(r['topology']['contacts'],[(1,2)])
        self.assertEqual(r['passage_candidates'],[dict(rooms=(1,2),repairs=[0])])
        self.assertEqual(check_view(data,r)['calibration']['state'],'header')
        self.assertFalse(r['ready_3d'])

    def test_wrong_radius_or_middle_arc_never_closes(self):
        for x,r in ((1,.5),(1.45,.9)):
            _,edits = close_gaps({(0,2):[(0,1),(1.9,4)]},[(Point(x,2),r)],[],True)
            self.assertFalse(edits)

    def test_axial_support_and_deduplication(self):
        lines = [LineString([(1,2),(1.4,2)])]*4+[LineString([(1,2),(1,3)])]
        runs = {(0,2):[(0,1),(2,4)]}
        self.assertFalse(close_gaps(runs,[],lines,True)[1])
        lines.append(LineString([(1.4,2),(2,2)]))
        self.assertEqual(close_gaps(runs,[],lines,True)[1][0][1],'opening_lines')

    def test_window_does_not_make_passage(self):
        data = paired_rooms()
        data['arcs'] = []
        data['lines'].append([4,1.5,4,2.4,'other','window'])
        result = recover(data)
        self.assertEqual(result['named'],2)
        self.assertFalse(result['passage_candidates'])

    def test_incomplete_and_tie(self):
        r = recover(paired_rooms())
        self.assertEqual(select(r,r),'original')
        self.assertEqual(select(r,dict(r,named=1)),'original')
        data = dict(paired_rooms(),incomplete={'missing':3})
        other = recover(data)
        self.assertEqual(select(other,r),'original')
        self.assertFalse(other['passage_candidates'])
        with self.assertRaises(ValueError):
            check_view(data,other)

    def test_repeated_detail_vs_wall(self):
        data = dict(instances=[dict(definition='block')]*4,
                    line_owners=[i//4 for i in range(16)],
                    lines=[[0,0,1,1,'other','0'] for _ in range(16)])
        data['lines'][0][4] = 'wall'
        self.assertEqual(context(data,1)[2],12)
        self.assertEqual(context(data,3)[2],0)

    def test_dropped_neighbours_and_storeys(self):
        rooms = {s:dict(floor='F01',polygon_m=[(i,0),(i+1,0),(i+1,1),(i,1)])
                 for i,s in enumerate('AB')}
        project = dict(draft={'mapping':{'X':'A','Y':'B'}},rooms=rooms)
        geometry = dict(rooms=[dict(identifier=k,faces=[]) for k in 'XY'])
        self.assertIn('contact_mismatch',audit_draft(project,geometry)['errors'])
        rooms['B']['floor']='F02'
        self.assertFalse(audit_draft(project,geometry)['errors'])


if __name__=='__main__':
    unittest.main()