import unittest
from math import cos, sin, radians

import ezdxf
from shapely.geometry import LineString, box

import cad_mainland_review as cn
import cad_edge_review as edge


class EdgeReviewTests(unittest.TestCase):
    def test_reference_layers_do_not_create_walls(self):
        doc=ezdxf.new()
        m=doc.modelspace()
        for name in ['0','STAIR','栏杆','DIM']:
            m.add_line((0,100),(500,100),dxfattribs={'layer':name})
        m.add_line((0,100),(1500,100))
        data=cn.extract(m,[],(-1,-1,1000,1000),.001)
        self.assertFalse(data['lines'])
        self.assertEqual([r[5] for r in data['edge_evidence']],['0','STAIR','栏杆'])

    def test_rotated_stairs_and_nonuniform_negative(self):
        c,s=cos(radians(22)),sin(radians(22))
        def step(d):
            return LineString([(-s*d,c*d),(1.4*c-s*d,1.4*s+c*d)])
        flights=edge.stair_flights([step(i*.28) for i in range(9)],True)
        self.assertEqual(len(flights),1)
        self.assertAlmostEqual(flights[0]['angle_deg'],22)
        self.assertEqual(flights[0]['pitch_m'],.28)
        self.assertFalse(edge.stair_flights([step(i*.50) for i in range(12)]))
        self.assertFalse(edge.stair_flights([step(i*.25) for i in range(5)]))

    def test_stair_like_lines_have_no_step_count(self):
        marks=[LineString([(x,y*.15),(x+1.4,y*.15)]) for x in [0,1.55] for y in range(8)]
        groups=edge.stair_flights(marks)
        self.assertEqual(len(groups),2)
        self.assertTrue(all(g['dense_marks'] and g['evidence']=='paired_flights' for g in groups))
        self.assertFalse(any('step_count' in g for g in groups))

    def test_closed_columns_only(self):
        symbols=[box(x,1,x+.4,1.4).boundary for x in [0,4,8]]
        posts,rows=edge.column_rows(symbols+[LineString([(3,0),(4,0)]),box(12,1,17,1.4).boundary])
        self.assertEqual(len(posts),3)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['posts'],[0,1,2])

    def test_open_walkway_requires_unblocked_doors_posts_and_outer_trace(self):
        inner=LineString([(0,0),(10,0)])
        outer=LineString([(0,2),(10,2)])
        posts,rows=edge.column_rows([box(x,2,x+.5,2.5).boundary for x in [.5,5,9]])
        groups={(0,0,1):[(x,i,[(x-.45,0),(x+.45,0)]) for i,x in enumerate([1,5,9])]}
        def run(walls=(),extra=(),reference=(outer,),cols=rows):
            return edge.galleries(groups,posts,cols,
                                  dict(walls=list(walls),rail=[],unknown=list(reference)),
                                  [inner]+list(extra),[],[])
        hit=run()
        self.assertEqual(len(hit),1)
        self.assertEqual(hit[0]['width_m'],2)
        self.assertFalse(hit[0]['verified'])
        self.assertFalse(run(cols=[]))
        self.assertFalse(run(reference=[]))
        self.assertFalse(run(walls=[outer]))
        self.assertFalse(run(extra=[LineString([(3,0),(3,2)])]))

    def test_wall_backing_needs_two_source_faces_and_excludes_steps(self):
        shell=dict(parts=[dict(ring=list(box(0,0,8,5).exterior.coords),holes=[])])
        outer=LineString([(0,0),(8,0)])
        inner=LineString([(1,.2),(7,.2)])
        self.assertFalse(edge.facade_backing(shell,[outer],[]))
        self.assertEqual(edge.facade_backing(shell,[outer,inner],[]),[[(1.,0.),(7.,0.)]])
        self.assertFalse(edge.facade_backing(shell,[outer,inner],[dict(treads=[list(inner.coords)])]))
        self.assertFalse(edge.facade_backing(shell,[outer,LineString([(1,-.2),(7,-.2)])],[]))
