"""Geometry-first fallback must never turn specialist sheets into stacked floors."""
import ezdxf
import cad_sheet_review as sheet
from cad_inbox import summarize


def add_region(doc, dx=0, caption='', names=3, opening=True, layer='WALL'):
    m = doc.modelspace()
    for i in range(13):
        for a,b in [((i,0),(i,12)), ((0,i),(12,i))]:
            m.add_line((a[0]+dx,a[1]),(b[0]+dx,b[1]),dxfattribs={'layer':layer})
    if opening:
        for y in (0,.1,.2,.3):
            m.add_line((dx+2,y),(dx+3,y),dxfattribs={'layer':'WINDOW'})
    for i in range(names):
        m.add_text('教室',dxfattribs={'insert':(dx+i*3+1.5,5.5),'height':.3})
    if caption:
        m.add_text(caption,dxfattribs={'insert':(dx+4,-5),'height':.6})


def test_sparse_caption_recovers_named_view(tmp_path):
    doc = ezdxf.new()
    add_region(doc,caption='二层平面图',names=1)
    report = sheet.inspect_sheet(doc,1,tmp_path)
    view, = report['views']
    assert view['floor']=='二层' and view['source']=='wall_group'
    assert (tmp_path/view['file']).exists()
    assert not report['underlays'] and not report['ready_3d']


def test_unknown_and_discipline_kept_independent(tmp_path):
    doc = ezdxf.new()
    add_region(doc)
    add_region(doc,50,'二层采暖平面图')
    add_region(doc,100,'二层采暖平面图')
    report = sheet.inspect_sheet(doc,1,tmp_path)
    assert not report['views']
    bases = report['underlays']
    assert sum('file' in v for v in bases)==2
    assert sum(v.get('skipped')=='duplicate_geometry' for v in bases)==1
    assert not any('registration' in v or 'floor' in v for v in bases)
    assert summarize(report)[0]=='已提取局部底圖'


def test_exclusions(tmp_path):
    for options in [dict(caption='二层拆除平面图'),dict(caption='屋面平面图'),
                    dict(opening=False),dict(layer='DIM'),dict(names=0)]:
        doc = ezdxf.new()
        add_region(doc,**options)
        report = sheet.inspect_sheet(doc,1,tmp_path)
        assert not any('file' in v for v in report['views']+report['underlays'])


def test_frame_title_is_context_only(tmp_path):
    doc = ezdxf.new()
    add_region(doc)
    m=doc.modelspace()
    m.add_lwpolyline([(-10,-40),(30,-40),(30,20),(-10,20)],close=True,
                     dxfattribs={'layer':'BORDER'})
    m.add_text('七层弱电平面图', dxfattribs={'insert':(21,-39),'height':.5})
    result=sheet.inspect_sheet(doc,1,tmp_path)
    v,=result['underlays']
    assert v['kind']=='frame_context' and v['title']=='七层弱电平面图'
    assert 'file' in v and not result['views']
