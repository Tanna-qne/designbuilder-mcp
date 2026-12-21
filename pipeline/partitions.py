"""Evidence from both sides of wall lines. Cells are probes, not net floor areas."""
import math
from shapely import affinity
from shapely.geometry import Point,LineString
from shapely.ops import unary_union


def sliding(sheet):
    """A named sliding door must coincide with a gap between two long wall runs."""
    for text,pt in sheet.get("labels",[]):
        if text!="sliding door":
            continue
        runs=[]
        for k,h,g in sheet["group"]:
            if k!="cutline":
                continue
            for a,b in zip(g.coords,list(g.coords)[1:]):
                a,b=sorted([a,b])
                if b[0]-a[0]>.85 and abs(a[1]-b[1])<.07*(b[0]-a[0]) and abs(a[1]-pt.y)<1.25:
                    runs.append((a,b,h))
        pairs=[]
        for a,b,h in runs:
            for c,d,j in runs:
                gap=LineString([b,c])
                if (h==j or not 1.5<c[0]-b[0]<5 or abs(c[1]-b[1])>.18
                        or not b[0]-1.6<pt.x<c[0]+.5):
                    continue
                if any(min(q[0],c[0])-max(p[0],b[0])>.5 and abs(p[1]-b[1])<.22 for p,q,_ in runs):
                    continue
                pairs.append((gap.centroid.distance(pt),[h,j],gap))
        if pairs:
            _,ids,g=min(pairs,key=lambda r:r[0])
            yield "slider",ids,g,"sliding door 标注及两端墙线缺口"


def probes(seg,polys):
    a,b=seg.coords
    dx,dy=(b[0]-a[0])/seg.length,(b[1]-a[1])/seg.length
    x,y=seg.centroid.coords[0]
    def side(sign):
        for dist in (.23,.35,.48,.62,.8):
            pt=Point(x-dy*sign*dist,y+dx*sign*dist)
            for i,p in enumerate(polys):
                if p.contains(pt):
                    return i
    return side(-1),side(1)


def detect(key,extent,lines,items):
    walls=[(h,LineString(pts)) for kind,h,pts in lines if kind=="cutline"]
    obstacles=unary_union([LineString(pts) for _,_,pts in lines]+[LineString(o["ends"]) for o in items])
    def regions(d):
        diff=extent.difference(obstacles.buffer(d,quad_segs=2))
        return sorted((p for p in getattr(diff,"geoms",[diff]) if p.area>.7),key=lambda p:-p.area)
    small,large=regions(.10),regions(.16)
    mapping=[]
    for p in large:
        parent=next((i for i,q in enumerate(small) if q.covers(p.representative_point())),None)
        mapping.append(parent)
    def separate(seg):
        a,b=probes(seg,large)
        if a is None or b is None or a==b or mapping[a] is None or mapping[b] is None or mapping[a]==mapping[b]:
            return []
        if probes(seg,small)!=(mapping[a],mapping[b]):
            return []
        return [f"{key}_C{i+1:02}" for i in (a,b)]
    for o in items:
        g=LineString(o["ends"])
        if o["type"] in ("door","slider"):
            o["cells"]=separate(g)
        if o["type"]=="gate":
            # Measure support at each end independently of the projected model wall.
            o["jamb_m"]=[min(Point(pt).distance(w) for _,w in walls) for pt in g.coords]
    # Report actual CAD faces. Never count both sides as two distinct physical walls.
    faces=[]
    for h,g in walls:
        for i,(a,b) in enumerate(zip(g.coords,list(g.coords)[1:])):
            seg=LineString([a,b])
            if seg.length<.65:
                continue
            samples=[]
            for frac in (.2,.5,.8):
                pt=seg.interpolate(frac,normalized=True)
                shift=pt.x-seg.centroid.x,pt.y-seg.centroid.y
                samples.append(separate(affinity.translate(seg,*shift)))
            if samples[1] and samples.count(samples[1])>=2:
                faces.append(dict(sheet=key,handle=h,index=i,ends=[a,b],cells=samples[1],length=seg.length))
    return faces



def check_openings(root,xml,rows,id_map,face_count):
    """Each shared door has two Honeybee faces and one gbXML opening."""
    import re
    expected={o["model_id"]:o for o in rows if o.get("model_id")}
    if len(expected)+sum("peer" in row for row in expected.values())!=face_count:
        raise ValueError("HBJSON 门窗面数与匹配清单不一致")
    seen=set()
    for wall in root.findall(".//{*}Surface"):
        adjacent={t.get("spaceIdRef") for t in wall.findall("{*}AdjacentSpaceId")}
        for elem in wall.findall("{*}Opening"):
            raw=elem.get("id","")
            key=raw.removesuffix("_back")
            if key in seen or key not in expected:
                raise ValueError("gbXML 开口编号重复或未知 "+raw)
            row=expected[key]
            rooms={id_map[row[k]] for k in ("host","peer") if k in row}
            if adjacent!=rooms:
                raise ValueError("gbXML 开口相邻空间错误 "+raw)
            if row["type"]=="slider":
                tag=r'(<Opening\b(?=[^>]*\bid="'+re.escape(raw)+r'")[^>]*\bopeningType=")NonSlidingDoor"'
                xml,n=re.subn(tag,r'\1SlidingDoor"',xml)
                if n!=1 and elem.get("openingType")!="SlidingDoor":
                    raise ValueError("gbXML 推拉门类型不符 "+raw)
            seen.add(key)
    if seen!=expected.keys():
        raise ValueError("gbXML 缺开口 "+str(sorted(expected.keys()-seen)))
    return xml,len(seen)