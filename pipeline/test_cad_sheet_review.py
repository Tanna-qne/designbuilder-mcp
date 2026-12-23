from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace

import ezdxf
import cad_sheet_review as s
import cad_sheet_seeds as seeds
import cad_proxy_check as proxy


class SheetTests(unittest.TestCase):
    def test_empty_proxy_and_misleading_ordinary_strokes(self):
        def obj(typ,layer):
            return SimpleNamespace(dxf=SimpleNamespace(layer=layer),dxftype=lambda:typ,
                                   virtual_entities=lambda:iter(()))
        entities=[obj('ACAD_PROXY_ENTITY','WALL') for _ in range(3)]
        entities+=[obj('ACAD_PROXY_ENTITY','WINDOW'),obj('LINE','WALL')]
        r=proxy.inspect(SimpleNamespace(modelspace=lambda:entities))
        self.assertTrue(r['blocked'])
        self.assertEqual(r['counts']['missing_wall'],3)
        self.assertEqual(r['counts']['missing_opening'],1)
        self.assertIn('T3',proxy.guidance(r))

    def test_only_frame_and_clean_caption(self):
        doc=ezdxf.new()
        model=doc.modelspace()
        for inset in (0,500):
            a,b=40000-inset,24000-inset
            model.add_lwpolyline([(inset,inset),(a,inset),(a,b),(inset,b)],close=True,
                                 dxfattribs={'layer':'PUB_TITLE'})
        borders=s.frames(model)
        self.assertEqual(len(borders),1)
        labels=[('一层平面图',20000,2000,600,'PUB_TEXT'),
                ('二层平面图',21000,20200,300,'图签'),
                ('三层平面图',21500,20600,300,'图签'),
                ('四层平面图',31000,16000,400,'0'),
                ('五层平面图',31000,16600,400,'0')]
        labels += [('教室',x,9000,300,'0') for x in (5000,12000,38000)]
        views=s.locate(labels,borders,.001)['views']
        self.assertEqual([v['title'] for v in views],['一层平面图'])
        self.assertEqual(views[0]['bounds'][2],40000)

    def test_versions_are_not_repeated_storeys(self):
        for caption in ('二、三层平面图','二至六层平面图','二层改造平面图','二层天花平面图',
                        '屋面平面图','总平面图','教学楼一层平面图立面图'):
            self.assertNotEqual(s.category(caption),'floor')
        self.assertEqual(s.category('教学楼一层平面图'),'floor')
        labels=[('一层平面图',x,0,500,'TEXT') for x in (0,200000)]
        labels+=[('教室',x,10000,300,'TEXT') for x in (0,5000,10000,200000,205000,210000)]
        views=s.locate(labels,[],.001)['views']
        self.assertEqual(len(views),2)
        self.assertTrue(all(v['ambiguous'] for v in views))

    def test_registration_needs_matching_walls(self):
        def sample(offset,dx):
            return dict(labels=[[x,offset,'room','教室'] for x in (0,4,9)],
                        lines=[[x+dx,offset,x+dx,offset+3,'wall','WALL'] for x in (0,4,9,13)])
        a=sample(0,0)
        self.assertEqual(s.register(sample(-20,0),a,1)['offset_m'],[0,20])
        self.assertIsNone(s.register(sample(-20,2),a,1))

    def test_review_output_roundtrip_and_quarantine(self):
        doc=ezdxf.new()
        m=doc.modelspace()
        m.add_text('一层平面图',dxfattribs={'insert':(12000,0),'height':600})
        for x in (7000,12000,17000):
            m.add_text('教室',dxfattribs={'insert':(x,6000),'height':300})
        for i in range(40):
            x=6000+i*300
            m.add_line((x,3000),(x,9000),dxfattribs={'layer':'WALL'})
        with TemporaryDirectory() as tmp:
            dst=Path(tmp)
            report=s.inspect_sheet(doc,.001,dst)
            self.assertFalse(report['ready_3d'])
            copy=ezdxf.readfile(dst/report['views'][0]['file'])
            self.assertEqual(copy.units,6)
            self.assertEqual(len(copy.modelspace().query('TEXT')),3)
            rows=seeds.make(doc,report,dst,'project','test')
            self.assertEqual(len(rows),1)
            self.assertFalse(rows[0]['approved'])
            self.assertTrue((dst/rows[0]['image']).is_file())
            report['compatibility']['blocked']=True
            self.assertFalse(seeds.make(doc,report,dst,'project','test'))
