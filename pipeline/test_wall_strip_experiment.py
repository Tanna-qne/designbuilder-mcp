import unittest
from PIL import Image
from wall_strip_clutter import clutter
from wall_strip_experiment import score, bisect_threshold


class WallExperiment(unittest.TestCase):
    def test_calibration_only(self):
        for invalid in [[],[dict(split='val',label=i,z=i) for i in (0,1)],
                        [dict(split='cal',label=0,z=1)],
                        [dict(split='cal',label=i,z=float('nan')) for i in (0,1)]]:
            with self.assertRaises(ValueError):
                bisect_threshold(invalid)

    def test_balance(self):
        rows = [dict(split='cal',label=int(i>=8),z=i/10) for i in range(16)]
        threshold,trace = bisect_threshold(rows)
        self.assertEqual(score(rows,threshold)['correct'],16)
        self.assertLessEqual(len(trace),5)
        for a,b in zip(trace,trace[1:]):
            self.assertLess(b['high']-b['low'],a['high']-a['low'])
        for r in rows:
            r['z'] = 0
        self.assertEqual(score(rows,bisect_threshold(rows)[0])['correct'],8)

    def test_synthetic_markers(self):
        im = Image.new('RGB',(336,168),'white')
        for kind in ('dimension','furniture'):
            for variant in (0,1):
                out = clutter(im,kind,False,'same',variant)
                self.assertNotEqual(out.getpixel((165,84)),(255,255,255))
                self.assertEqual(out.tobytes(),clutter(im,kind,False,'same',variant).tobytes())
                self.assertEqual(out.crop((0,0,28,168)).tobytes(),im.crop((0,0,28,168)).tobytes())
        self.assertEqual(im.tobytes(),clutter(im,'clean',True,'sample',0).tobytes())

    def test_fusion_is_label_free(self):
        from wall_strip_apply import decision
        from wall_strip_fusion import evidence
        from PIL import ImageDraw
        im = Image.new('L',(336,168),255)
        self.assertEqual(evidence(im),0)
        ImageDraw.Draw(im).rectangle((30,74,306,94),fill=0)
        self.assertEqual(evidence(im),1)
        self.assertFalse(decision(0,0,.75,0)['wall_candidate'])
        self.assertTrue(decision(0,1,.75,0)['wall_candidate'])
        self.assertFalse(decision(0,1,0,0)['wall_candidate'])
        with self.assertRaises(ValueError):
            decision(0,.2,2,0)