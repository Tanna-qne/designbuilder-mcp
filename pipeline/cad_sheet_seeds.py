"""Local, title-hidden review samples. No record is approved for training automatically."""
import hashlib
import re
from pathlib import Path

def make(doc, report, output, group, source_id):
    from PIL import Image,ImageDraw
    if not re.fullmatch(r'[a-zA-Z0-9_-]+',source_id):
        raise ValueError('Expected a local source ID')
    scale=report['scale']
    if report['compatibility']['blocked']:
        return []
    out=Path(output)
    out.mkdir(exist_ok=True,parents=True)
    strokes=[]
    for e in doc.modelspace():
        if e.dxftype()=='LINE':
            pts=[e.dxf.start,e.dxf.end]
        elif e.dxftype()=='LWPOLYLINE' and not e.has_arc:
            pts=list(e.vertices_in_wcs())
            if e.closed and pts:
                pts.append(pts[0])
        else:
            continue
        strokes.extend((a.x,a.y,b.x,b.y) for a,b in zip(pts,pts[1:]))
    rows=[]
    seen=set()
    crops=[]
    for v in report['views']:
        if 'file' in v:
            crops.append(('floor',v['bounds'],v['title'],'room_anchors'))
    for t in report['titles']:
        if t['stamp'] or t.get('crowded'):
            continue
        if t['kind'] not in ('variant','elevation','section','detail','ceiling','roof','site','schedule'):
            continue
        if not .22<=t['height']*scale<=2:
            continue
        w=min(48/scale,max(10/scale,60*t['height']))
        x,y=t['x'],t['y']
        crops.append((t['kind'],[x-w,y,x+w,y+w],t['title'],'caption_only'))
    counts={}
    for kind,bounds,title,rule in crops:
        if counts.get(kind,0)>=5:
            continue
        x,y,u,v=bounds
        if not x<u or not y<v:
            continue
        s=min(918/(u-x),426/(v-y))
        def xy(a,b):return (round(480+s*(a-(x+u)/2)),round(240-s*(b-(y+v)/2)))
        img=Image.new('L',(960,480),255)
        draw=ImageDraw.Draw(img)
        n=0
        for a,b,c,d in strokes:
            if x<=a<=u and x<=c<=u and y<=b<=v and y<=d<=v:
                draw.line([xy(a,b),xy(c,d)],fill=25)
                n+=1
        if n<30:
            continue
        digest=hashlib.sha256(img.tobytes()).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        name=source_id+'-'+digest[:14]+'.png'
        img.save(out/name)
        counts[kind]=counts.get(kind,0)+1
        rows.append(dict(image=name,source=source_id,project_group=group,sha256_pixels=digest,
                         bounds=bounds,proposal=kind,reason=rule,caption=title,approved=False,
                         split='review_only',task='view_type',geometry='visible straight strokes only'))
    return rows
