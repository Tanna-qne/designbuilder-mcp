import re
import struct
from shapely.geometry import LineString, Point, box

import cad_inbox as inbox
import cad_sheet_review as sheet
import cad_t3_text as t3
import cad_spatial_review as spatial


def test_dynamic_text_class_and_layer():
    text = '教室'.encode('gbk')
    def bits(value):
        return '00'+format(int.from_bytes(struct.pack('<d',value),'big'),'064b')
    raw = int(bits(8650)+bits(-3000)+'0000',2).to_bytes(17,'big')
    h = '17C000905'+text.hex()+'00'+raw.hex()
    payload = dict(CLASSES=[dict(dxfname='TCH_TEXT',number=731)],
                   OBJECTS=[dict(object='LAYER',name='房间',handle=[0,1,32]),
                            dict(type=731,entmode=2,layer=[32],unknown_bits=h),
                            dict(type=231,entmode=2,layer=[32],unknown_bits=h)])
    assert list(t3.candidates(payload))==[('教室',8650,-3000,'房间')]
    assert t3.decode_text(h[:-2]) is None
    assert t3.decode_text('0000') is None


def test_only_unique_exact_placeholders():
    m = ('??',300,200,3,'room')
    source = ('教室',300.001,200,'ROOM')
    allowed = re.compile('教室')
    def match(labels, candidates):
        return t3.match(labels,candidates,allowed)
    assert match([m],[source])=={0:'教室'}
    assert not match([m,m],[source])
    assert not match([m],[source,source])
    assert not match([m],[('教室',301,200,'ROOM')])
    assert not match([m],[('教室',300,200,'other')])
    assert not match([('走廊',*m[1:]),('???',*m[1:])],[source])


def test_late_sibling_and_copy(tmp_path):
    cfg=dict(root=str(tmp_path))
    pairs=[]
    def worker(source,dest,cfg):
        peer=t3.original_path(source)
        if source.stem.endswith('_T3'):
            pairs.append(peer.read_bytes() if peer else None)
        page=dest/'index.html'
        page.write_text('ok')
        return dict(status='ok',detail='ok',page=str(page))
    box=inbox.Inbox(cfg,worker)
    (tmp_path/'方案_T3.dwg').write_bytes(b'export')
    box.scan(0)
    box.scan(6)
    assert pairs==[None]
    (tmp_path/'方案.dwg').write_bytes(b'original')
    for t in (8,14,20,26):
        box.scan(t)
    assert pairs==[None,b'original']
    (tmp_path/'方案.dwg').write_bytes(b'updated drawing')
    for t in (30,36,42,48):
        box.scan(t)
    assert pairs[-1]==b'updated drawing'


def test_stamp_conflicts_are_held():
    t=('一层平面图',24000,1200,300,'图戳-总信息')
    labels=[('教室',x,4000,300,'0') for x in (5000,10000,15000)]
    def views(texts,frames):
        result=sheet.locate(texts,frames,.001)
        sheet.stamp_views(result,texts,frames,.001)
        return result['views']
    frame=[(0,0,30000,14000)]
    assert views([t]+labels,frame)[0]['source']=='frame_stamp'
    assert not views([t]+labels[:2],frame)
    assert not views([t,t]+labels,frame)
    assert not views([t,('立面图',2000,2000,300,'0')]+labels,frame)
    assert not views([t,('一层平面图',5000,16200,300,'图签')]+labels,
                     frame+[(0,15000,30000,29000)])


def test_double_door_needs_two_consistent_leaves():
    def cuts(lines):
        return spatial.paired_leaves(dict(lines=lines),dict(scale=1,angle=0),
                                     {(0,0):[(-2,0),(1.5,4)]})
    a=(0,0,0,.73,'other','door')
    b=(1.5,0,1.5,.73,'other','door')
    assert len(cuts([a,b]))==1
    assert not cuts([a])
    assert not cuts([a,(*b[:-1],'window')])
    assert not cuts([a,(1.5,0,1.5,-.73,'other','door')])
    assert not cuts([a,(1.5,0,1.5,.55,'other','door')])


def test_faces_must_be_closed_single_named_and_disjoint():
    p=Point(2,2)
    opening=LineString([(0,0),(1,0)])
    support=[LineString([(1,0),(4,0),(4,3),(0,3),(0,0)])]
    def run(names,used=(),door=(opening,)):
        return spatial.recover_faces(used,{1},names,support,[],list(door))
    assert run([(p,'教室')])[0]['area']==12
    assert not run([(p,'教室')],door=())
    assert not run([(p,'教室'),(Point(1,1),'办公室')])
    assert not run([(p,'教室')],[dict(id=1,ring=list(box(.5,.5,1,1).exterior.coords))])
    assert not run([(Point(4,1),'门厅')])
