"""Render the exact review geometry in the graph's local metre coordinates."""
from html import escape

from shapely import STRtree
from shapely.geometry import Polygon
from cad_calibration import project


def preview(path, data, trial, check):
    meta = dict(angle=trial['angle'],scale=trial['scale'])
    kept = set(check.get('retained_ids',[]))
    shapes = [(r,'base') for r in trial['rooms'] if r['id'] in kept and len(r['labels'])==1]
    shapes.extend((r,r['evidence']) for r in check.get('supplemental',[]))
    polygons = [Polygon(r['ring'],r.get('holes',[])) for r,_ in shapes]
    index = STRtree(polygons)
    markers = []
    choices = {}
    for x,y,_,name in data['labels']:
        p = project(meta,x,y)
        hits = index.query(p,predicate='within')
        key = int(hits[0]) if len(hits)==1 else None
        if key is not None:
            choices[key] = choices.get(key,0)+1
        markers.append((p,name,key))
    records = []
    for p,name,key in markers:
        status = 'review'
        if key is not None and choices[key]==1 and shapes[key][0]['labels']==[name]:
            status = shapes[key][1]
        records.append(dict(name=name,x=p.x,y=p.y,status=status))
    lines = [(project(meta,x,y),project(meta,u,v),k)
             for x,y,u,v,k,_ in data['lines']]
    points = [p for a,b,k in lines for p in (a,b)]+[p for p,_,_ in markers]
    if not points:
        return records
    x0,x1 = min(p.x for p in points),max(p.x for p in points)
    y0,y1 = min(p.y for p in points),max(p.y for p in points)
    unit = min(1210/max(1,x1-x0),700/max(1,y1-y0))
    def xy(x,y):
        return (x-x0)*unit+34,(y1-y)*unit+24
    w,h = (x1-x0)*unit+68,(y1-y0)*unit+48
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:.2f} {h:.2f}">']
    accepted = {k for (_,_,k),row in zip(markers,records) if row['status']!='review'}
    for j,(r,method) in enumerate(shapes):
        if j not in accepted:
            continue
        color = '#bee8d9' if method=='base' else '#ffdf98'
        rings = [r['ring'],*r.get('holes',[])]
        d = ' '.join('M'+' L'.join('%.2f,%.2f'%xy(x,y) for x,y in ring)+' Z' for ring in rings)
        svg.append(f'<path fill="{color}" fill-rule="evenodd" d="{d}"/>')
    for a,b,k in lines:
        color = '#163749' if k=='wall' else '#4381ab'
        svg.append('<path stroke="%s" fill="none" d="M%.2f %.2f L%.2f %.2f"/>'%
                   (color,*xy(a.x,a.y),*xy(b.x,b.y)))
    for row in records:
        x,y = xy(row['x'],row['y'])
        color = '#ad310c' if row['status']=='review' else '#123849'
        size = 13 if len(row['name'])<=3 else 10
        svg.append(f'<text x="{x:.2f}" y="{y:.2f}" text-anchor="middle" font-size="{size}" '
                   f'fill="{color}" stroke="white" stroke-width="2" paint-order="stroke">'
                   f'{escape(row["name"])}</text>')
    path.write_text(''.join(svg)+'</svg>',encoding='utf8')
    return records
