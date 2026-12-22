import unittest
import numpy as np
from cad_vector_exchange import clip,encode,window,target_indices
from cad_vector_context import infer


class VectorTests(unittest.TestCase):
    def test_clip(self):
        self.assertEqual(clip((-10,5),(150,5)),[[0,5],[140,5]])
        self.assertIsNone(clip((-1,5),(-1,88)))
        self.assertIsNone(clip((1,160),(12,149)))

    def test_sampling(self):
        seg = np.asarray([[[0.,2.],[3.,2.]],[[3.,2.],[3.,7.]]])
        s,c = encode(seg,[1,2])
        self.assertEqual(s['args'][0],[0,2,1,2,2,2,3,2])
        self.assertEqual(s['semanticIds'],[35,35])
        self.assertEqual(s['layerIds'],[1,2])
        np.testing.assert_allclose(c['coords'][0],[0,2])
        np.testing.assert_allclose(c['coords'][c['elementIds']==1][0],[3,2])
        self.assertTrue((c['instanceIds']==-1).all())

    def test_owner_alignment_and_anonymity(self):
        data = dict(lines=[(1,0,1,12,'wall','secret'),(2,0,2,12,'wall','secret'),
                           (0,5,10,5,'mep','other')])
        r = dict(layer='secret',span=(0,12,1.5),vertical=True,method='parallel')
        ids = target_indices(data['lines'],r)
        self.assertEqual(ids,[0,1])
        for shift in (-.18,.18):
            seg,layers,meta = window(data,r,ids,shift)
            self.assertEqual([meta['source'][j] for j in meta['target']],ids)
            sparse,dense = encode(seg,layers)
            self.assertNotIn('secret',str(sparse))
            self.assertEqual(len(sparse['layerIds']),len(seg))
            self.assertTrue((dense['coords']>=0).all() and (dense['coords']<=140).all())

    def test_structure_without_names(self):
        lines = [[0,0,10,0],[0,1,10,1],[0,0,0,9],[10,1,10,8]]
        w = (lines,[1]*4,[0,1],[0]*4)
        self.assertLess(infer([w])[0],infer([w],use_blocks=False)[0])
        self.assertEqual(infer([w])[0],infer([w,w])[0])

    def test_merge_disagreement(self):
        from cad_vector_merge import summarize
        self.assertEqual(summarize([[32,32],[32,32]]),'wall')
        self.assertEqual(summarize([[32,12],[32,32]]),'review')
        self.assertEqual(summarize([[12,13],[12,13]]),'furniture')
        self.assertEqual(summarize([[35],[35]]),'background')
        with self.assertRaises(ValueError):
            summarize([[36],[36]])