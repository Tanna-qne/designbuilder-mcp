import os
from pathlib import Path
import sys
import tempfile
import unittest

from shapely.geometry import Polygon

from cad_room_graph import check_view
from cad2graph_review import additions, compare, extractor
from test_cad_room_graph import paired_rooms


class ComparisonTests(unittest.TestCase):
    def test_only_review_and_never_draft(self):
        data = paired_rooms()
        views = compare(data,1,None,engines=())['views']
        control = views['edge']['trials']['baseline']
        self.assertEqual(control['rooms'][0]['unsupported_m'],0)
        self.assertEqual(control['named'],2)
        self.assertEqual(len(control['passage_candidates']),1)
        with self.assertRaisesRegex(ValueError,'Comparison geometry'):
            check_view(data,control)
        self.assertEqual(check_view(data,dict(control,review_only=False))['calibration']['state'],'header')

    def test_no_opening_does_not_erase_diagnostic(self):
        data = paired_rooms()
        data['lines'] = [xy[:4]+['other','0'] for xy in data['lines']]
        data['lines'].append([4,1.5,4,2.4,'other','0'])
        data['arcs'] = []
        view = compare(data,1,None,engines=())['views']['edge']['trials']['baseline']
        self.assertFalse(view['rooms'])
        self.assertEqual(view['single_label_faces'],2)
        self.assertEqual(len(view['held_for_review']),2)
        self.assertFalse(view['passage_candidates'])

    def test_incomplete_and_bad_scale(self):
        for v in (-1,0,float('nan'),float('inf')):
            with self.assertRaises(ValueError):
                compare(paired_rooms(),v,None)
        with self.assertRaises(ValueError):
            compare(dict(paired_rooms(),incomplete={'arc':1}),1,None)
        self.assertEqual(compare(paired_rooms(),1,None,max_segments=2)['views']['edge']['skipped'],
                         'segment_limit')

    def test_reject_modified_external_code_before_execution(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder)/'src'/'spatial'
            p.mkdir(parents=True)
            (p/'domain.py').write_text('raise RuntimeError()')
            with self.assertRaisesRegex(ValueError,'Unexpected CAD2Graph'):
                extractor(folder,'rgp')


@unittest.skipUnless(os.getenv('CAD2GRAPH_ROOT'),'Requires pinned external CAD2Graph checkout')
class ExternalComparisonTests(unittest.TestCase):
    root = os.getenv('CAD2GRAPH_ROOT')

    def test_real_extractors(self):
        import importlib.util
        kinds = ('rgp','cdt') if importlib.util.find_spec('triangle') else ('rgp',)
        for scale in [1,.001]:
            data = paired_rooms()
            data['scale'] = scale
            data['lines'] = [[v/scale for v in line[:4]]+line[4:] for line in data['lines']]
            data['labels'] = [(x/scale,y/scale,k,t) for x,y,k,t in data['labels']]
            data['arcs'] = [(x/scale,y/scale,r/scale) for x,y,r in data['arcs']]
            views = compare(data,scale,self.root,kinds)['views']['edge']['trials']
            for engine in kinds:
                r = views[engine+'_same']
                self.assertEqual((len(r['rooms']),r['named']),(2,2))
                self.assertEqual(len(r['passage_candidates']),1)
                self.assertEqual(sum(Polygon(p['ring']).area for p in r['rooms']),32)
                self.assertFalse(r['ready_3d'])
        self.assertFalse(any(m.startswith('_cad2graph_') and 'classifiers' in m for m in sys.modules))

    def test_unsupported_gap_is_not_a_door(self):
        data = dict(paired_rooms(),arcs=[])
        results = compare(data,1,self.root)['views']['edge']['trials']
        self.assertEqual(results['baseline']['conflicts'],1)
        self.assertEqual(results['rgp_same']['conflicts'],1)
        auto = results['rgp_auto']
        self.assertEqual(auto['named'],2)
        self.assertFalse(auto['passage_candidates'])
        self.assertTrue(all(.85<r['unsupported_m']<.91 for r in auto['rooms']))

    def test_supplement_flags_overlap_and_keeps_both_sides(self):
        data = dict(paired_rooms(),arcs=[])
        result = compare(data,1,self.root)
        partial = [[(0,0),(4.1,0),(4.1,4),(0,4)]]
        report = additions(data,result,partial)
        self.assertEqual(report['prior_labels'],[0])
        self.assertEqual(report['gained'],[1])
        self.assertEqual(report['lost'],[])
        self.assertEqual(report['proposals'][0]['overlap_m2'],.4)
        self.assertIn('unsupported_boundary',report['proposals'][0]['flags'])
        self.assertIn('overlaps_existing',report['proposals'][0]['flags'])
        self.assertFalse(report['ready_3d'])

    def test_glazing_is_not_a_door(self):
        data = dict(paired_rooms(),arcs=[])
        data['lines'].append([4,1.5,4,2.4,'other','window'])
        for result in compare(data,1,self.root)['views']['edge']['trials'].values():
            self.assertFalse(result['passage_candidates'])
