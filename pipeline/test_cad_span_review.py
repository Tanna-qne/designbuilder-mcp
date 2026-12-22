import importlib.util
import math
import os
import unittest

from shapely import STRtree
from shapely.geometry import LineString

from cad_span_review import span_evidence, supplement
from test_cad_room_graph import paired_rooms


def swing():
    pts = [(.9*math.cos(i*math.pi/24),.9*math.sin(i*math.pi/24)) for i in range(13)]
    return [LineString(pair) for pair in zip(pts,pts[1:])] + [LineString([(0,0),(0,.9)])]


class SpanTests(unittest.TestCase):
    def test_chords_require_leaf_and_sweep(self):
        gap = [(.015,0),(.885,0)]
        parts = swing()
        for lines in (parts[:-1],parts[:3]*8+parts[-1:],parts[-1:]):
            self.assertEqual(span_evidence(gap,STRtree(lines)), 'unknown')
        self.assertEqual(span_evidence(gap[::-1],STRtree(parts)), 'segmented_swing')

    def test_distinct_parallel_bands_not_duplicates(self):
        gap = [(0,0),(0,1)]
        line = LineString(gap)
        self.assertEqual(span_evidence(gap,STRtree([line]*6)),'unknown')
        second = LineString([(.12,0),(.12,.94)])
        self.assertEqual(span_evidence(gap,STRtree([line,second])),'parallel_strokes')
        self.assertEqual(span_evidence([(0,0),(.5,.5),(0,1)],STRtree([line,second])),'unknown')

    def test_evidence_does_not_add_rooms_or_turn_into_passages(self):
        data = paired_rooms()
        data['arcs'] = []
        for line in swing():
            (x,y),(u,v) = line.coords
            data['lines'].append([x,y,u,v,'other','0'])
        ring = [(0,0),(.9,0),(.9,3),(0,3),(0,0)]
        room = dict(id=1,ring=ring,holes=[],labels=['Office'],
                    unsupported_spans=[[(.015,0),(.885,0)]])
        ref = dict(scale=1,angle=0,method='edge',rooms=[],topology={'overlaps':[]})
        other = dict(ref,rooms=[room],named=1)
        report = supplement(data,ref,other)
        self.assertFalse(report['ready_3d'])
        self.assertTrue(report['proposals'][0]['backed'])
        self.assertEqual(ref['rooms'],[])
        self.assertFalse(supplement(data,other,other)['proposals'])
        self.assertNotIn('backed',room)
        with self.assertRaises(ValueError):
            supplement(data,dict(ref,scale=.001),other)
        for line in data['lines'][8:]:
            line[4]='furniture'
        self.assertFalse(supplement(data,ref,other)['proposals'][0]['backed'])

    @unittest.skipUnless(os.getenv('CAD2GRAPH_ROOT') and importlib.util.find_spec('triangle'),
                         'Requires CAD2Graph and triangle')
    def test_paired_cdt_rgp(self):
        from cad2graph_review import compare
        a = compare(paired_rooms(),1,os.environ['CAD2GRAPH_ROOT'],('rgp','cdt'))
        edge = a['views']['edge']
        self.assertEqual(edge['supplement']['proposals'],[])
        self.assertEqual(len(edge['trials']['cdt_auto']['passage_candidates']),1)
        self.assertFalse(edge['supplement']['ready_3d'])
