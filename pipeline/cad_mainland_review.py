"""Review only: split stacked mainland plan titles before expanding CAD blocks."""
import re
from math import dist, isfinite
from collections import Counter
from pathlib import Path

import flow  # Initialize project imports.
import cad_auto
import cad_spatial_review as spatial
from cad_edge_review import additional_lines


TITLE = re.compile(r'^(?:第?[一二三四五六七八九十百0-9首底负地下]+[层楼]|[BFL]?\d+F)(?:建筑)?平面(?:布置)?图$')
ROOM = re.compile(r'^(?:[东西南北大小男女新老主副公共无障碍]*'
                  r'(?:办公(?:室|区)?|洽谈室|楼梯间?|会议室|茶水间|卫生间|男卫|女卫|寝室|宿舍|'
                  r'实验室|教室|储藏室|资料室?|配电室|管理室|收发室|电梯间|前室|门厅|走廊|走道|'
                  r'四人间|高中男宿舍|高中女宿舍|初中男宿舍|初中女宿舍|教师宿舍|初中普通教室|高中普通教室|行政办公室|走班教室|器材室|报告厅|社团活动室|双人间|淋浴间|厨房|餐厅|库房|值班室|设备间|办公室|多功能教室|宿管室|合班教室|'
                  r'仪器室|档案室|图书阅览室|教导处办公室|语音室|音乐教室|机房|书画室|舞蹈室|电教室|乐器库|广播室|卫生室|水房|'
                  r'普通教室|教师办公室|备课室|风机房|水泵房|保洁间|盥洗室|更衣室|活动室|阳台|储物间|班级))\d*$')


def clean(s):
    return re.sub(r'\s+', '',cad_auto.clean(s))


def opening(name):
    tag = name.upper()
    if 'DORLIB2D' in tag or 'DOOR' in tag:
        return 'door'
    if 'WINLIB2D' in tag or '$TCHSYS$WIN2D' in tag:
        return 'window'
    return ''


def texts(model):
    for e in model:
        if e.dxftype() not in ('TEXT','MTEXT'):
            continue
        name=clean(e.plain_text())
        if not name or len(name)>35:
            continue
        point=e.dxf.insert
        h=e.dxf.height if e.dxftype()=='TEXT' else e.dxf.char_height
        yield name,point.x,point.y,h,e.dxf.layer


def views(labels):
    """Recognize caption + area callout. Exclude title-block, schedule and detail text."""
    result=[]
    for title,x,y,h,layer in labels:
        if not TITLE.fullmatch(title) or h<=0:
            continue
        markers=[(a,b) for s,a,b,_,_ in labels if s.rstrip(':：')=='本层建筑面积'
                 and abs(a-x)<4*h and 0<y-b<4*h]
        if len(markers)!=1:
            continue
        a,b=markers[0]
        areas=[float(s) for s,u,v,_,_ in labels if a<u<a+10*h and abs(v-b)<.4*h
               and re.fullmatch(r'\d{1,6}(?:\.\d+)?',s)]
        if len(areas)!=1 or not 0<areas[0]:
            continue
        # Inspection window above the caption, clipped at the next sheet.
        bounds=[x-75*h,y,x+75*h,y+82*h]
        result.append(dict(title=title,reported_area=areas[0],bounds=bounds))
    for r in result:
        x,y,u,v=r['bounds']
        r['bounds'][3]=min([v]+[s['bounds'][1] for s in result
                                if s['bounds'][1]>y and s['bounds'][0]<u and s['bounds'][2]>x])
    return result


def anonymous_glazing(lines, evidence, scale):
    """Recognize exploded orthogonal windows on layer 0 only at two wall jambs."""
    def axis_key(line):
        x,y,u,v = (round(t*scale,3) for t in line[:4])
        if y == v and x != u:
            return (0,min(x,u),max(x,u),y)
        if x == u and y != v:
            return (1,min(y,v),max(y,v),x)

    jambs = set()
    for line in lines:
        if line[4]=='wall' and re.search(r'WALL|墙|牆',line[5],re.I):
            edge = axis_key(line)
            if edge and .09 <= edge[2]-edge[1] <= .65:
                jambs.add(edge)
    refs = {}
    tracks = {}
    for line in evidence or []:
        if line[5]!='0':
            continue
        edge = axis_key(line)
        if edge:
            refs[edge] = line
            ax,a,b,h = edge
            if .60 <= b-a <= 4.5:
                tracks.setdefault((ax,a,b),set()).add(h)
    confirmed = {}
    openings = 0
    for (ax,a,b),offsets in tracks.items():
        positions = sorted(offsets)
        for start in range(len(positions)-3):
            low,p,q,high = positions[start:start+4]
            depth = high-low
            if not .09 <= depth <= .65 or depth*2 >= b-a:
                continue
            if max(abs((p-low)/depth-1/3),abs((q-low)/depth-2/3))>.04:
                continue
            ends = [(1-ax,low,high,t) for t in (a,b)]
            if not all(e in refs and e in jambs for e in ends):
                continue
            for h in (low,p,q,high):
                edge = (ax,a,b,h)
                confirmed[edge] = [*refs[edge][:4],'other','window']
            openings += 1
    return list(confirmed.values()), openings


def extract(model, labels, bounds, scale, *, columns=True, mixed_wall_layers=(), auto_mixed=False):
    """Collect local wall strokes and symbols. No claims about missing or clipped lines."""
    if scale<=0 or not isfinite(scale):
        raise ValueError('Invalid candidate scale')
    x,y,u,v=bounds
    def inside(p):
        return x<=p[0]<=u and y<=p[1]<=v
    lines,arcs,names=[],[],[]
    counts=Counter()
    for s,a,b,h,layer in labels:
        if inside((a,b)) and ROOM.fullmatch(s):
            names.append([a,b,'room',s])
    def visit(e, layer, role, depth):
        typ=e.dxftype()
        if typ=='INSERT':
            if depth>=5 or not inside(e.dxf.insert):
                return
            role=opening(e.dxf.name) or role
            if role not in ('wall','door','window','bridge','column'):
                return
            counts[role+'_blocks']+=1
            for child in e.virtual_entities():
                visit(child,layer,role,depth+1)
            return
        if role not in ('wall','door','window','bridge','column'):
            return
        if role=='column' and not columns:
            return
        if typ=='ARC' and role in ('door','bridge') and inside(e.dxf.center):
            if abs((e.dxf.end_angle-e.dxf.start_angle)%360-90)<4:
                arcs.append([e.dxf.center.x,e.dxf.center.y,e.dxf.radius])
            return
        if typ=='LINE':
            pts=[e.dxf.start,e.dxf.end]
        elif typ=='LWPOLYLINE' and not e.has_arc:
            pts=list(e.vertices_in_wcs())
            if e.closed and pts:
                pts.append(pts[0])
        else:
            return
        for a,b in zip(pts,pts[1:]):
            if not (inside(a) and inside(b)) or dist(a,b)<1e-6:
                continue
            counts[role+'_segments']+=1
            if role in ('door','bridge','window'):
                kind,tag='other','door' if role=='door' else 'window'
            else:
                kind,tag='wall',layer
            lines.append([a.x,a.y,b.x,b.y,kind,tag])
    mixed = {}
    for e in model:
        layer=e.dxf.layer
        role='column' if re.fullmatch(r'COLUMN|COL|柱|结构柱|构造柱',layer,re.I) else cad_auto.role(layer)
        # Explicit diagnostic override for linework only. Never expand dimension blocks.
        if not role and layer in mixed_wall_layers and e.dxftype() in ('LINE','LWPOLYLINE'):
            role='wall'
        if (auto_mixed and not role and spatial.mixed_name(layer)
                and e.dxftype() in ('LINE','LWPOLYLINE')):
            start=len(lines)
            visit(e,layer,'wall',0)
            mixed.setdefault(layer,[]).extend(lines[start:])
            counts['wall_segments']-=len(lines)-start
            del lines[start:]
        else:
            visit(e,layer,role,0)
    evidence=[]
    for layer,rows in mixed.items():
        if not rows:
            continue
        kept,widths=spatial.paired_strokes(rows,scale)
        lines.extend(kept)
        counts['wall_segments']+=len(kept)
        evidence.append(dict(layer=layer,total=len(rows),kept=len(kept),widths=widths))
    reference=additional_lines(model,bounds)
    if auto_mixed:
        glazing,openings=anonymous_glazing(lines,reference,scale)
        if openings:
            lines.extend(glazing)
            counts['inferred_windows']=openings
            counts['window_segments']+=len(glazing)
    return dict(lines=lines,labels=names,arcs=arcs,scale=scale,counts=dict(counts),mixed=evidence,
                edge_evidence=reference,
                review_only=True,notes=['局部取樣，未確認單位與圖面範圍'],incomplete={})

def clusters(labels, scale):
    """Group nearby room tags on large sheets without inferring storey identity."""
    from shapely import STRtree
    from shapely.geometry import Point
    if not isfinite(scale) or scale<=0:
        raise ValueError('Invalid candidate scale')
    pts=[Point(x,y) for s,x,y,h,layer in labels if ROOM.fullmatch(s)]
    if not pts or len(pts)>5000:
        return []
    tree=STRtree(pts)
    todo=set(range(len(pts)))
    windows=[]
    while todo:
        i=min(todo)
        todo.remove(i)
        group=[i]
        for idx in group:
            for other in tree.query(pts[idx], predicate='dwithin',distance=15/scale):
                if other in todo:
                    todo.remove(other)
                    group.append(int(other))
        if len(group)<3:
            continue
        xx=[pts[idx].x for idx in group]
        yy=[pts[idx].y for idx in group]
        pad=8/scale
        x,y,u,v=min(xx)-pad,min(yy)-pad,max(xx)+pad,max(yy)+pad
        if (u-x)*scale>160 or (v-y)*scale>160:
            continue
        captions=[s for s,a,b,h,lay in labels if TITLE.fullmatch(s)
                  and x-20/scale<a<u+20/scale and y-25/scale<b<min(yy)]
        windows.append(dict(title=captions[0] if len(captions)==1 else '樓層待核',
                            reported_area=None,bounds=[x,y,u,v],tag_count=len(group)))
    return sorted(windows,key=lambda r:(-r['tag_count'],r['bounds'][0],r['bounds'][1]))


def assess_gross_fragments(audit):
    """Additional review flag, not a way to certify an otherwise valid building."""
    floors=list(audit.get('floors',{}).values())
    if not floors:
        return 'no_geometry'
    if all(f['rooms']==f['islands'] and f['contacts']==0 for f in floors):
        if sum(f['area'] for f in floors)<2*sum(f['rooms'] for f in floors):
            return 'isolated_small_fragments'
    return 'unverified'


def analyse(doc, scale, root, mode='caption', limit=3, columns=True, mixed_wall_layers=(), auto_mixed=False):
    from cad2graph_review import compare
    if not isfinite(scale) or scale<=0 or limit<1:
        raise ValueError('Positive scale and view limit required')
    model=doc.modelspace()
    labels=list(texts(model))
    if mode not in ('caption','cluster'):
        raise ValueError('Unknown mode')
    windows=views(labels) if mode=='caption' else clusters(labels,scale)
    out=dict(review_only=True,ready_3d=False,units_unconfirmed=True,scale=scale,
             mode=mode,mixed_wall_layers=list(mixed_wall_layers),window_count=len(windows),views=[])
    for view in windows[:limit]:
        data=extract(model,labels,view['bounds'],scale,columns=columns,
                     mixed_wall_layers=mixed_wall_layers,auto_mixed=auto_mixed)
        row=dict(view=view,counts=data['counts'],anchors=len(data['labels']),mixed=data['mixed'])
        out['views'].append(row)
        if len(data['lines'])>6000:
            row['skipped']='line_limit'
            continue
        row['report']=compare(data,scale,root,('rgp','cdt'),max_segments=1800)
        row['spatial']=spatial.review(data,scale,row['report'],view['bounds'])
    return out


if __name__=='__main__':
    import argparse
    import json
    from tempfile import TemporaryDirectory
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--scale',type=float,required=True,help='Candidate metres per drawing unit')
    parser.add_argument('--mode',choices=['caption','cluster'],default='caption')
    parser.add_argument('--limit',type=int,default=3)
    parser.add_argument('--no-columns',action='store_true')
    parser.add_argument('--mixed-wall-layer',action='append',default=[],
                        help='Review LINE and LWPOLYLINE strokes on an ignored layer by exact name')
    parser.add_argument('--auto-mixed',action='store_true',
                        help='Check contradictory wall and dimension layers for paired strokes')
    args=parser.parse_args()
    notes=[]
    with TemporaryDirectory() as tmp:
        _,doc=cad_auto.read(args.source,{},Path(tmp),notes)
        out=analyse(doc,args.scale,args.root,args.mode,args.limit,not args.no_columns,
                    mixed_wall_layers=args.mixed_wall_layer,auto_mixed=args.auto_mixed)
        out['notes']=notes
        payload=json.dumps(out,ensure_ascii=False,allow_nan=False)
    with args.output.open('x',encoding='utf8') as f:
        f.write(payload)
