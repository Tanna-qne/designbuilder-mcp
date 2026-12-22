import unittest
from PIL import Image,ImageDraw
from cad_rescue import category
from wall_strip_transfer_data import family, proposals
from wall_strip_bands import profiles,support
from wall_strip_transfer import calibrate


class Continuation(unittest.TestCase):
    def test_detail_layer(self):
        from cad_auto import role
        for name in ['Stühle_MT','Stuhl','Tische Gross','Einrichtung','ARQ_Mobiliário']:
            self.assertEqual(category(name),'furniture')
            self.assertEqual(role(name+'-Wall'),'')
        for name in ['Wand-Bemaßung','Plan#Massketten Innen','Bemassung_D','寸法']:
            self.assertEqual(category(name),'annotation')
            self.assertEqual(role(name),'')
        for name in ['Aufzugsschacht','Treppenstuhlwerk','Mobilwand','A-WALL','A-Tischlerei']:
            self.assertEqual(category(name),'other')

    def test_pairs_not_single_wall_edges(self):
        lines = [(0,y,5,y,'other','Wall') for y in (0,.2)]
        proposals_found = list(proposals(lines))
        self.assertEqual(len(proposals_found),1)
        self.assertAlmostEqual(proposals_found[0][-2],.1)
        self.assertIsNone(family('Walls and Doors'))
        self.assertFalse(list(proposals(lines[:1])))

    def test_thin_stroke(self):
        im = Image.new('L',(336,168),255)
        draw = ImageDraw.Draw(im)
        draw.line((28,84,307,84),fill=0,width=3)
        self.assertEqual(support(profiles(im),3,82),0)
        draw.rectangle((28,68,307,100),fill=0)
        self.assertEqual(support(profiles(im),3,82),1)
        im = Image.new('L',(336,168),255)
        for y in (21,147):
            ImageDraw.Draw(im).line((28,y,307,y),fill=0)
        self.assertEqual(support(profiles(im),3,82),1)

    def test_weight_search_does_not_use_validation(self):
        rows = [dict(split='cal',label=i,coverage=i,z=0.,kind=k,style=s,original=False)
                for i in [0,1] for k,s in [('clean','line'),('furniture','solid')]]
        policy = calibrate(rows)
        self.assertTrue(0<policy['alpha']<=1)
        self.assertGreaterEqual(len(policy['grid']),6)
        rows[0]['split'] = 'val'
        with self.assertRaises(ValueError):
            calibrate(rows)

    def test_distinct_nested_instances(self):
        import ezdxf
        import tempfile
        from pathlib import Path
        from cad_rescue import extract
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)/'nested.dxf'
            doc = ezdxf.new('R2010')
            seat = doc.blocks.new('Seat')
            seat.add_line((0,0),(1,0))
            seat.add_line((0,1),(1,1))
            row = doc.blocks.new('Row')
            row.add_blockref('Seat',(0,0))
            for x in (0,4):
                doc.modelspace().add_blockref('Row',(x,0))
            doc.modelspace().add_line((8,0),(9,0))
            doc.saveas(path)
            original = extract(path)
            traced = extract(path,trace_blocks=True)
            self.assertNotIn('line_owners',original)
            self.assertEqual(traced['lines'],original['lines'])
            self.assertEqual(traced['line_owners'],[1,1,3,3,None])
            self.assertEqual([b['parent'] for b in traced['instances']],[None,0,None,2])