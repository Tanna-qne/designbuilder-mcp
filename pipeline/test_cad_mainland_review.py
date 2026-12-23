import unittest
import ezdxf
import cad_mainland_review as cn


class MainlandReviewTests(unittest.TestCase):
    def test_caption_and_area_discard_index_and_roof(self):
        rows = [('二层平面图',10,100,2,'TEXT'),('本层建筑面积：',10,97,1,'TEXT'),
                ('200.8',17,97,1,'TEXT'),('屋顶平面图',0,1100,2,'TEXT'),
                ('三层平面图',0,1200,1,'TEXT'),('卫生间平面图',0,1220,1,'TEXT')]
        result = cn.views(rows)
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]['reported_area'],200.8)
        self.assertFalse(cn.views(rows+[('10.2',14,97,1,'TEXT')]))

    def test_clusters_not_storeys(self):
        tags = [('男寝室',x,y,350,'PUB_TEXT') for x in (0,3600,7200) for y in (0,50000)]
        tags.append(('宿舍施工图设计说明',0,14000,500,'TEXT'))
        groups=cn.clusters(tags,.001)
        self.assertEqual([g['tag_count'] for g in groups],[3,3])
        self.assertTrue(all(g['title']=='樓層待核' for g in groups))
        self.assertEqual(cn.clean('门  厅'),'门厅')
        self.assertFalse(cn.ROOM.fullmatch('庭院上空'))

    def test_door_block_overrides_window_layer_and_columns_are_optional(self):
        doc=ezdxf.new()
        block=doc.blocks.new('$DorLib2D$00000001')
        block.add_arc((0,0),900,0,90)
        block.add_line((0,0),(0,900))
        m=doc.modelspace()
        for x in (1000,80000):
            m.add_blockref(block.name,(x,500),dxfattribs={'layer':'WINDOW'})
        m.add_line((500,500),(500,1200),dxfattribs={'layer':'COLUMN'})
        args=m,[],(0,0,5000,5000),.001
        data=cn.extract(*args)
        self.assertTrue(data['review_only'])
        self.assertEqual(data['counts']['door_blocks'],1)
        self.assertEqual(len(data['arcs']),1)
        self.assertEqual(len(cn.extract(*args,columns=False)['lines']),1)
        self.assertEqual(cn.opening('$WINLIB2D$01'),'window')

    def test_mixed_layer_requires_exact_opt_in_and_skips_blocks(self):
        doc=ezdxf.new()
        m=doc.modelspace()
        name='0-墙体-新建-尺寸'
        for layer in (name, name+'2', 'DIM'):
            m.add_line((10,10),(10,800),dxfattribs={'layer':layer})
        block=doc.blocks.new('annotation')
        block.add_line((0,0),(80,0))
        m.add_blockref(block.name,(20,20),dxfattribs={'layer':name})
        args=m,[],(0,0,1000,1000),.001
        self.assertEqual(cn.extract(*args)['lines'],[])
        data=cn.extract(*args,mixed_wall_layers=[name])
        self.assertEqual(data['counts'],{'wall_segments':1})
        self.assertEqual(data['lines'][0][-1],name)

    def test_fragment_screen_never_certifies(self):
        floor=dict(rooms=7,islands=7,contacts=0,area=4.78)
        self.assertEqual(cn.assess_gross_fragments(dict(floors={'A':floor})),
                         'isolated_small_fragments')
        floor.update(contacts=3)
        self.assertEqual(cn.assess_gross_fragments(dict(floors={'A':floor})),'unverified')
