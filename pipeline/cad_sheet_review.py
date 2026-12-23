"""Split architectural views for local review, preserving source coordinates and uncertainty."""
from collections import Counter, defaultdict
from html import escape
import json
from math import isfinite
from pathlib import Path
import re
import tempfile

import flow  # Initialize project imports.
import cad_auto
import cad_underlays as underlays
import cad_t3_text
import cad_mainland_review as cn
import cad_proxy_check as proxy

PLAN = re.compile(r'^(?P<prefix>.{0,16}?)(?P<floor>地下[一二三四五六七八九0-9]+层|[首底一二三四五六七八九十百0-9]+[层楼]|B?\d+F)(?:建筑)?平面(?:布置)?图$', re.I)
FRAME = re.compile(r'图框|圖框|图签|图戳|TITLE|BORDER',re.I)
TYPES = [('site',r'总平面|總平面'),('ceiling',r'天[花棚]|吊顶'),('roof',r'屋面|屋顶'),
         ('detail',r'详图|大样|节点图'),('section',r'剖面图'),('elevation',r'立面图'),
         ('schedule',r'图纸目录|设计说明|门窗表')]


def frames(model):
    """Deduplicate inner and outer rectangular borders, including block graphics."""
    boxes = set()
    def collect(e, inherited=False):
        if e.dxftype()!='LWPOLYLINE' or len(e) not in (4,5) or e.has_arc:
            return
        if not inherited and not FRAME.search(e.dxf.layer):
            return
        pts = [(round(p.x,3),round(p.y,3)) for p in e.vertices_in_wcs()]
        if not e.closed and pts[0]!=pts[-1]:
            return
        xs,ys = map(set,zip(*pts))
        if len(xs)!=2 or len(ys)!=2 or len(set(pts))!=4:
            return
        if any(a!=x and b!=y for (a,b),(x,y) in zip(pts,pts[1:])):
            return
        w,h=max(xs)-min(xs),max(ys)-min(ys)
        if min(w,h)>0 and 1.12<=max(w,h)/min(w,h)<=4:
            boxes.add((min(xs),min(ys),max(xs),max(ys)))
    for e in model:
        if e.dxftype()=='INSERT' and FRAME.search(e.dxf.name+' '+e.dxf.layer):
            for child in e.virtual_entities():
                collect(child, True)
        else:
            collect(e)
    keep=[]
    for x,y,u,v in sorted(boxes,key=lambda b:(-(b[2]-b[0])*(b[3]-b[1]),b)):
        if any(a<=x and b<=y and u<=c and v<=d and
               (u-x)*(v-y)>.72*(c-a)*(d-b) for a,b,c,d in keep):
            continue
        keep.append((x,y,u,v))
    return sorted(keep,key=lambda b:(b[0],-b[3]))


def category(name):
    for key,pattern in TYPES:
        if re.search(pattern,name):
            return key
    if re.search('拆除|改造|原始|现状|装饰|装修|消防|给排水|配电|照明|空调|采暖|结构|至|[、~～]',name):
        return 'variant' if '平面' in name else None
    if PLAN.fullmatch(name):
        return 'floor'
    if name.endswith('平面图'):
        return 'other_plan'
    return None


BUILDING = re.compile(
    r'^(?:第)?([A-Z]?\d{1,3}[A-Z]?|[A-Z]|[一二三四五六七八九十]+)'
    r'(?:[#＃]|号楼|号|栋|幢|座)(宿舍楼?|教学楼|综合楼|办公楼|公寓楼?|住宅楼?|楼)?$',re.I)


def building_stamps(labels,borders):
    """One explicit building identifier in a frame's lower right title block."""
    hits=defaultdict(set)
    for text,x,y,h,_ in labels:
        found=BUILDING.fullmatch(text)
        if not found:
            continue
        for i,(a,b,c,d) in enumerate(borders):
            if a+.72*(c-a)<x<c and b<y<b+.18*(d-b) and 0<h<.018*(d-b):
                hits[i].add(found[1].upper())
    return hits


def name_views(views,buildings):
    """Unknown or conflicting identities never rescue a repeated storey."""
    for v in views:
        ids=buildings.get(v['frame'],set())
        if len(ids)==1:
            v['building']=next(iter(ids))
        v['ambiguous']=len(ids)>1
    for v in views:
        a,b,c,d=v['bounds']
        for w in views:
            if w is v:
                continue
            x,y,u,z=w['bounds']
            overlap=min(c,u)>max(a,x) and min(d,z)>max(b,y)
            duplicate=v['floor']==w['floor'] and (
                not v.get('building') or v['building']==w.get('building'))
            if duplicate or overlap:
                v['ambiguous']=True
                break


def locate(labels, borders, scale):
    """Match room anchors to the nearest plausible caption below, never a sheet stamp."""
    if not isfinite(scale) or scale<=0:
        raise ValueError('Positive metres per unit required')
    def frame(x,y):
        hits=[i for i,(a,b,c,d) in enumerate(borders) if a<=x<=c and b<=y<=d]
        return hits[0] if len(hits)==1 else None

    titles=[]
    names=[]
    for s,x,y,h,layer in labels:
        if cn.ROOM.fullmatch(s):
            names.append((x,y,s,frame(x,y)))
        kind=category(s)
        if kind:
            titles.append(dict(title=s,kind=kind,x=x,y=y,height=h,layer=layer,
                               frame=frame(x,y),stamp=bool(FRAME.search(layer))))
    # Short vertical runs of nearly coincident titles are usually schedules.
    possible=[t for t in titles if not t['stamp'] and t['kind'] in ('floor','variant','other_plan')
              and .16<=t['height']*scale<=3]
    if len(possible)>1000 or len(names)>10000:
        return dict(titles=titles,views=[],skipped='excessive_annotations')
    for t in possible:
        t['crowded']=any(t is not q and abs(t['x']-q['x'])*scale<7
                         and abs(t['y']-q['y'])*scale<3 for q in possible)
    groups=defaultdict(list)
    for x,y,s,f in names:
        candidates=[]
        for i,t in enumerate(possible):
            dx,dy=abs(x-t['x'])*scale,(y-t['y'])*scale
            if t['crowded'] or dx>65 or not .6<dy<45:
                continue
            if f is not None and t['frame'] is not None and f!=t['frame']:
                continue
            candidates.append((dy+.22*dx,i))
        candidates.sort()
        if not candidates or (len(candidates)>1 and candidates[1][0]-candidates[0][0]<.4):
            continue
        groups[candidates[0][1]].append((x,y,s))
    views=[]
    for i,group in sorted(groups.items()):
        t=possible[i]
        t['anchors']=len(group)
        if len(group)<3 or t['kind']!='floor':
            continue
        pad=8/scale
        xs,ys,_=zip(*group)
        bounds=[min(xs)-pad,max(min(ys)-pad,t['y']),max(xs)+pad,max(ys)+pad]
        if t['frame'] is not None:
            a,b,c,d=borders[t['frame']]
            bounds=[max(bounds[0],a),max(bounds[1],b),min(bounds[2],c),min(bounds[3],d)]
        if any(not (bounds[0]<=x<=bounds[2] and bounds[1]<=y<=bounds[3]) for x,y,_ in group):
            continue
        views.append(dict(title=t['title'],bounds=bounds,frame=t['frame'],anchors=len(group),
                          caption=[t['x'],t['y']],floor=PLAN.fullmatch(t['title'])['floor']))
    name_views(views,building_stamps(labels,borders))
    return dict(titles=titles,views=sorted(views,key=lambda v:(round(v['caption'][0]*scale/10),-v['caption'][1])))


def stamp_views(result, labels, borders, scale):
    """Allow one bottom-strip floor stamp in an otherwise unclaimed frame."""
    if result.get('skipped'):
        return
    titles = result['titles']
    views = result['views']
    stamped = [t for t in titles if t['stamp'] and t['kind']=='floor' and t['frame'] is not None]
    if len(stamped)>100:
        return
    for t in stamped:
        number = t['frame']
        a,b,c,d = borders[number]
        if t['y']>b+.20*(d-b) or not .10 <= t['height']*scale <= 2:
            continue
        if sum(q['frame']==number for q in titles)!=1:
            continue
        floor = PLAN.fullmatch(t['title'])['floor']
        if sum(PLAN.fullmatch(q['title'])['floor']==floor for q in stamped)>1:
            continue
        if any(v['floor']==floor or (min(c,v['bounds'][2])>max(a,v['bounds'][0])
               and min(d,v['bounds'][3])>max(b,v['bounds'][1])) for v in views):
            continue
        pts = [(x,y) for name,x,y,_,_ in labels if a<x<c and b<y<d and cn.ROOM.fullmatch(name)]
        if len(set(pts))<3 or any(y<=t['y'] for x,y in pts):
            continue
        views.append(dict(title=t['title'],bounds=list(borders[number]),frame=number,
                          anchors=len(pts),caption=[t['x'],t['y']],floor=floor,
                          ambiguous=False,source='frame_stamp'))


def register(data, reference, scale):
    """Estimate a translation from room names and verify it against wall endpoints."""
    def anchors(row):
        return [(x*scale,y*scale,s) for x,y,_,s in row['labels']]
    def vertices(row):
        return {(round(p*scale,2),round(q*scale,2)) for x,y,u,v,k,_ in row['lines']
                if k=='wall' for p,q in ((x,y),(u,v))}
    a,b=anchors(data),anchors(reference)
    if not a or not b or len(a)*len(b)>40000:
        return None
    votes=Counter((round(u-x,3),round(v-y,3)) for x,y,s in a for u,v,z in b if z==s)
    left,right=vertices(data),vertices(reference)
    if not left or not right:
        return None
    proposals=[]
    for (dx,dy),n in votes.most_common(12):
        if n<3:
            continue
        shifted={(round(x+dx,2),round(y+dy,2)) for x,y in left}
        fraction=len(shifted & right)/max(len(right),len(left))
        if fraction>=.45:
            proposals.append((fraction,n,dx,dy))
    proposals.sort(reverse=True)
    if not proposals or (len(proposals)>1 and proposals[0][0]-proposals[1][0]<.05):
        return None
    fraction,n,dx,dy=proposals[0]
    return dict(offset_m=[dx,dy],votes=n,wall_match=round(fraction,3),verified=False)

def write_view(path, data, offset):
    """A working copy of extracted strokes, not a complete copy of the design."""
    import ezdxf
    from cad_edge_review import COLUMN
    doc=ezdxf.new('R2010',units=6)
    model=doc.modelspace()
    for name,color in (('WALL',7),('DOOR',3),('WINDOW',5),('ROOM_TEXT',2),('COLUMN',6)):
        doc.layers.add(name,color=color)
    def point(x,y):
        return (x*data['scale']+offset[0],y*data['scale']+offset[1])
    for x,y,u,v,kind,tag in data['lines']:
        role='WALL' if kind=='wall' else tag.upper()
        if COLUMN.fullmatch(tag):
            role='COLUMN'
        model.add_line(point(x,y),point(u,v),dxfattribs={'layer':role})
    for x,y,_,s in data['labels']:
        model.add_text(s,dxfattribs={'insert':point(x,y),'height':.25,'layer':'ROOM_TEXT'})
    doc.saveas(path)


def inspect_sheet(doc, scale, output, root=None, original=None):
    """Index the entire sheet. Local geometry recovery is optional and never certifies a floor."""
    import cad2graph_review as cg
    model=doc.modelspace()
    labels=list(cn.texts(model))
    borders=frames(model)
    info=proxy.inspect(doc)
    recovery = (cad_t3_text.recover(labels,original,cn.ROOM,scale)
                if original and not info['blocked'] else dict(status='not_paired',restored=0))
    result=locate(labels,borders,scale)
    result['text_recovery'] = recovery
    stamp_views(result,labels,borders,scale)
    result.update(review_only=True,ready_3d=False,scale=scale,frames=borders,compatibility=info)
    if info['blocked']:
        result['skipped']=proxy.guidance(info)
        return result
    result['underlays'] = []
    if not result['views'] and not result.get('skipped'):
        for candidate in underlays.proposed(model, labels, result, scale):
            if candidate['kind'] == 'floor':
                candidate['floor'] = PLAN.fullmatch(candidate['title'])['floor']
                result['views'].append(candidate)
            else:
                result['underlays'].append(candidate)
    name_views(result['views'],building_stamps(labels,borders))
    references={}
    multi=any(v.get('building') for v in result['views'])
    copies = {}
    prior_bases = []
    for num,v in enumerate(result['views'] + result['underlays'],1):
        if v.get('ambiguous') or num>40:
            v['skipped']='ambiguous' if v['ambiguous'] else 'limit'
            continue
        data=cn.extract(model,labels,v['bounds'],scale,auto_mixed=True)
        v['counts']=data['counts']
        if (len(data['labels'])!=v['anchors'] or data['counts'].get('wall_segments',0)<8
                or len(data['lines'])>6000):
            v['skipped']='crop_or_geometry'
            continue
        detached = 'floor' not in v
        if v.get('source') == 'wall_group' and not underlays.corroborated(data):
            v['skipped']='missing_wall_or_opening_support'
            continue
        if detached:
            # Unidentified / multidisciplinary regions are never used for registration.
            transform = None
            identity = (v['title'], v['frame'], underlays.signature(data))
            if identity in copies:
                v.update(skipped='duplicate_geometry', same_as=copies[identity])
                continue
            copies[identity] = num
            # Flag close templates for review. Similar floors need not be duplicates.
            for index, previous in prior_bases:
                overlap = register(data,previous,scale)
                if overlap and overlap['wall_match'] >= .90:
                    v['similar_base'] = dict(index=index,wall_match=overlap['wall_match'])
                    break
            prior_bases.append((result['underlays'].index(v)+1, data))
        else:
            # A translation from a different building is not a storey registration.
            group=v.get('building') or (f'unassigned-{num}' if multi else 'single')
            reference=references.get(group)
            if reference is None:
                references[group]=(data,num)
                transform=dict(offset_m=[0.,0.],reference=num,verified=False)
            else:
                transform=register(data,reference[0],scale)
                if transform:
                    transform['reference']=reference[1]
            v['registration']=transform
        offset=transform['offset_m'] if transform else [0.,0.]
        stem = ('base' if detached else 'view') + f'-{num:02d}'
        v['file']=stem+'.dxf'
        write_view(output/v['file'],data,offset)
        if root:
            report=cg.compare(data,scale,root,('rgp',),max_segments=1800)
            trial=report['views']['edge'].get('trials',{}).get('rgp_auto')
            if trial is not None:
                check=cn.spatial.review(data,scale,report,v['bounds'])
                v['single_label']=trial['named']
                from cad_room_preview import preview
                v['image']=stem+'.svg'
                reviewed=preview(output/v['image'],data,trial,check)
                check['label_review']=reviewed
                v['supplemental']=sum(m['status'] in ('paired_leaf','supported_face') for m in reviewed)
                v['supported']=sum(m['status']!='review' for m in reviewed)
                v['pending']=[m['name'] for m in reviewed if m['status']=='review']
                v['analysis']=stem+'.json'
                (output/v['analysis']).write_text(json.dumps(dict(view=v,data=data,trial=trial,
                    spatial=check),ensure_ascii=False,allow_nan=False),encoding='utf8')
    return result


def run(path, dest, scale, root=None):
    path=Path(path)
    if not path.is_file() or path.suffix.lower() not in ('.dwg','.dxf'):
        raise ValueError('Select one DWG or DXF')
    if not scale or not isfinite(scale) or scale<=0:
        raise ValueError('Supply a checked --scale in metres per drawing unit')
    notes=[]
    dest=Path(dest)
    dest.mkdir(exist_ok=True,parents=True)
    with tempfile.TemporaryDirectory() as tmp:
        _,doc=cad_auto.read(path,{},Path(tmp),notes)
        out=Path(tempfile.mkdtemp(prefix='sheets-',dir=dest))
        report=inspect_sheet(doc,scale,out,root,cad_t3_text.original_path(path))
    report['notes']=notes
    (out/'sheets.json').write_text(json.dumps(report,ensure_ascii=False,allow_nan=False,indent=1),encoding='utf8')
    rows=[]
    gallery=[]
    extra = report.get('underlays', [])
    for v in report['views'] + extra:
        title=escape((v['building']+' 號樓 · ' if v.get('building') else '') + v['title'])
        if 'floor' not in v:
            title = '底圖 ' + str(extra.index(v)+1) + ' · ' + title
            if v.get('similar_base'):
                title += f"（與底圖 {v['similar_base']['index']} 牆線相似）"
        inferred=v.get('counts',{}).get('inferred_windows',0)
        if v.get('image'):
            pending='、'.join(v['pending']) or '無'
            gallery.append(f"<h3>{title}</h3><p>待核房名　{escape(pending)}</p>"
                           f"<img style='width:100%;max-width:1500px' src='{v['image']}' alt='平面初篩'>"
                           f"<p><a href='{v['analysis']}'>本層分析紀錄</a></p>")
        link=f'<a href="{v["file"]}">DXF</a>' if 'file' in v else escape(v.get('skipped','待核'))
        reg=v.get('registration') or {}
        match=f"{reg['wall_match']:.1%}" if 'wall_match' in reg else ('基準' if reg else '未對齊')
        method='圖簽' if v.get('source')=='frame_stamp' else '圖名'
        if v.get('source') == 'wall_group':
            method = '牆線分區'
        rows.append(f"<tr><td>{title}（{method}）</td><td>{inferred}</td><td>{v['anchors']}</td><td>{match}</td>"
                    f"<td>{v.get('single_label','—')}</td><td>{v.get('supplemental','—')}</td><td>{v.get('supported','—')}</td><td>{link}</td></tr>")
    (out/'index.html').write_text(
        '<!doctype html><meta charset="utf-8"><title>CAD 樓層複核</title>'
        '<style>body{font:17px/1.7 sans-serif;color:#17384a;margin:5%}td,th{padding:8px 15px;border-bottom:1px solid #ccd}</style>'
        f"<h1>{escape(path.stem)} · 樓層複核</h1><p>{escape(report.get('skipped',''))}</p>"
        f"<p>圖框 {len(report['frames'])} 個，樓層候選 {len(report['views'])} 張，獨立底圖輸出 {sum('file' in v for v in extra)} 張。<a href='sheets.json'>檢查紀錄</a></p>"
        '<p>獨立底圖僅供核對，可能來自機電圖或同層不同版本，不予疊樓或累計面積。</p>'
        f"<p>從原圖配回 {report['text_recovery']['restored']} 個房名標籤（全圖）。"
        '初篩合計只計有單一房名且邊界有依據的候選。補回的空間另存於分析紀錄，未更改原始輪廓。</p>'
        '<p>DXF 只含選區內提取的直線、房名及候選平移，單位為米。可能漏掉曲線、樓梯及外牆。'
        '端點重合率不等於準確率。未驗收層高、朝向或完整性。</p>'
        '<table><tr><th>圖名</th><th>推測窗組</th><th>房名</th><th>端點重合</th><th>原始單房名區</th><th>補回</th><th>初篩合計</th><th>複核</th></tr>'
        +''.join(rows)+'</table><p>綠色為原有候選，黃色為牆線和門洞補回的候選。紅字待查。'
        '只核對可辨認的房名，未覆蓋所有樓梯、走廊與無名空間。</p>'+''.join(gallery),encoding='utf8')
    return out/'index.html'
