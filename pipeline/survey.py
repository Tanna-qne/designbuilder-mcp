"""Registration of side-by-side metric survey plans with labelled crosshairs."""
from collections import defaultdict
import json
import math

from shapely import affinity
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import split, unary_union
from prep_io import save
import partitions

TITLES={"ground floor":"G","first floor":"L1","mezzanine":"M"}


def line(e):
    if e.dxftype()=="LINE":
        pts=[tuple(e.dxf.start)[:2],tuple(e.dxf.end)[:2]]
    elif e.dxftype()=="LWPOLYLINE":
        pts=[tuple(p) for p in e.get_points("xy")]
        if e.closed and pts:
            pts.append(pts[0])
    else:
        return None
    return LineString(pts) if len(pts)>1 else None


def groups(items,count):
    """Separate plans only at clear gutters, never through a CAD entity."""
    result=[items]
    while len(result)<count:
        choices=[]
        for j,group in enumerate(result):
            for axis in (0,1):
                pairs=sorted(group,key=lambda row:row[2].bounds[axis])
                end=-math.inf
                for i,row in enumerate(pairs):
                    a=row[2].bounds
                    if i and a[axis]-end>1:
                        choices.append((a[axis]-end,j,i,pairs))
                    end=max(end,a[axis+2])
        if not choices:
            raise ValueError("图间没有明确空白分隔，暂停自动拆图")
        _,j,i,pairs=max(choices,key=lambda v:v[0])
        result[j:j+1]=[pairs[:i],pairs[i:]]
    return result


def crosshairs(msp,labels):
    lines=[(e,line(e)) for e in msp if e.dxftype()=="LINE"]
    found=[]
    for e in msp:
        if e.dxftype()!="CIRCLE":
            continue
        c=Point(*tuple(e.dxf.center)[:2])
        if not any(t=="match point" and p.distance(c)<2 for t,p in labels):
            continue
        axes=[g for v,g in lines if v.dxf.layer==e.dxf.layer and g.length>2*e.dxf.radius
              and g.interpolate(.5,normalized=True).distance(c)<.001]
        if len(axes)==2 and axes[0].crosses(axes[1]):
            found.append((e.dxf.handle,c))
    return found


def separate(doc):
    if doc.units!=6:
        raise ValueError("测绘匹配点路径只接受声明米制的图纸")
    msp=doc.modelspace()
    labels=[(e.plain_text().lower().strip(),Point(*tuple(e.dxf.insert)[:2]))
            for e in msp if e.dxftype() in ("TEXT","MTEXT")]
    titles=[(TITLES[t],p) for t,p in labels if t in TITLES]
    marks=crosshairs(msp,labels)
    if len(marks)!=len(titles) or {t for t,p in titles}!=set(TITLES.values()) or len(titles)!=3:
        raise ValueError("需要唯一地面层、夹层、一楼标题和各自的 match point 圆心十字")
    items=[]
    for e in msp:
        kind=e.dxf.layer.lower().split("-")[-1]
        if kind not in ("windows","doors","cutline"):
            continue
        g=line(e)
        if g is not None and g.length>.0001:
            items.append((kind,e.dxf.handle,g))
    sheets={}
    used=set()
    for group in groups(items,len(titles)):
        extent=group_bounds(group)
        title,pt=min(titles,key=lambda key:extent.distance(key[1]))
        handle,center=min(marks,key=lambda key:extent.distance(key[1]))
        if title in sheets or handle in used or extent.distance(center)>5 or extent.distance(pt)>10:
            raise ValueError("标题和十字匹配点不能唯一对应")
        sheets[title]=dict(handle=handle,center=center,extent=extent,group=group)
        used.add(handle)
    for t,p in labels:
        owner=min(sheets.values(),key=lambda s:s["extent"].distance(p))
        if owner["extent"].distance(p)<1:
            owner.setdefault("labels",[]).append((t,p))
    for e in msp:
        if e.dxftype()=="INSERT" and e.dxf.layer.lower().endswith("doors"):
            p=Point(*tuple(e.dxf.insert)[:2])
            owner=min(sheets.values(),key=lambda s:s["extent"].distance(p))
            if owner["extent"].distance(p)>.5:
                raise ValueError("门图块超出楼层范围 "+e.dxf.handle)
            owner.setdefault("inserts",[]).append(e)
    return sheets


def group_bounds(group):
    from shapely.geometry import box
    b=list(zip(*(r[2].bounds for r in group)))
    return box(min(b[0]),min(b[1]),max(b[2]),max(b[3]))


def shape(sheet,radius):
    mass=unary_union([g.buffer(radius,join_style=2,mitre_limit=1.4,quad_segs=3)
                      for k,h,g in sheet["group"]])
    candidates=[]
    for part in getattr(mass,"geoms",[mass]):
        g=Polygon(part.exterior).buffer(-radius,join_style=2).buffer(-.53,join_style=2).buffer(.53,join_style=2)
        candidates.extend(p for p in getattr(g,"geoms",[g]) if p.area>10)
    if not candidates:
        raise ValueError("测绘轮廓未闭合")
    return max(candidates,key=lambda g:g.area)


def crop_roof(sheet,p):
    """Remove a labelled open roof only along a long wall/window run."""
    for text,pt in sheet["labels"]:
        if text!="flat roof" or not p.covers(pt):
            continue
        found=[]
        for kind,h,g in sheet["group"]:
            if kind!="windows" or g.length<1.7:
                continue
            a,b=map(Point,(g.coords[0],g.coords[-1]))
            if a.distance(b)<1.65:
                continue
            dx,dy=b.x-a.x,b.y-a.y
            ray=LineString([(a.x-100*dx,a.y-100*dy),(a.x+100*dx,a.y+100*dy)])
            parts=list(split(p,ray).geoms)
            if len(parts)!=2:continue
            removed,keep=sorted(parts,key=lambda q:q.distance(pt))
            if not removed.covers(pt) or removed.area>p.area*.38:continue
            if any(removed.contains(q) for name,q in sheet["labels"] if name in ("offices","kitchen","lift")):continue
            shared=removed.boundary.intersection(keep.boundary)
            support=unary_union([v.buffer(.18) for k,_,v in sheet["group"] if k=="windows"])
            if shared.length and shared.intersection(support).length/shared.length>.4:
                found.append((shared.intersection(support).length,keep))
        if not found:raise ValueError("平屋面标注落入轮廓且无法分隔")
        p=max(found,key=lambda v:v[0])[1]
    return p


def envelope(key,sheet):
    if key=="G":
        choices=[(r,shape(sheet,r)) for r in (1.3,1.65,1.9,2.25,2.5)]
        largest=max(g.area for r,g in choices)
        radius,g=min(((r,g) for r,g in choices if g.area>.98*largest),key=lambda v:v[1].length)
    else:
        radius=.3 if key=="M" else .56
        g=shape(sheet,radius)
    g=g.simplify(.36)
    sheet["closure"]=radius
    before=g.area
    if key=="L1":
        g=crop_roof(sheet,g)
    sheet["roof_excluded"]=before-g.area
    return affinity.translate(g,*sheet["shift"])


def snap_edge(poly,support):
    """Project near-coincident endpoints to a common outside wall before stacking."""
    points=[]
    for x in list(poly.exterior.coords)[:-1]:
        p=Point(x)
        edge=support.exterior
        corner=min((Point(pt) for pt in edge.coords),key=p.distance)
        if p.distance(corner)<.35:
            p=corner
        elif p.distance(edge)<.55:
            p=edge.interpolate(edge.project(p))
        points.append((p.x,p.y))
    snapped=Polygon(points)
    if not snapped.is_valid or snapped.symmetric_difference(poly).area>poly.area*.12:
        raise ValueError("外墙接边引起过大的面积改变")
    return snapped


def spans(sheet):
    """Window strokes are often duplicated across a 0.5 m reveal. Keep one span per bay."""
    candidates=[]
    for kind,handle,g in sheet["group"]:
        if kind!="windows":continue
        for a,b in zip(g.coords,list(g.coords)[1:]):
            seg=LineString([a,b])
            if .43<=seg.length<=6:
                candidates.append((handle,seg))
    groups=[]
    for h,v in sorted(candidates,key=lambda x:-x[1].length):
        for ids,axis in groups:
            if similar(v,axis,.48):
                ids.add(h)
                break
        else:
            groups.append(({h},v))
    for ids,axis in groups:
        yield "window",sorted(ids),axis,"窗层线组"
    doors=[]
    for ref in sheet.get("inserts",[]):
        parts=list(ref.virtual_entities())
        arcs=[e for e in parts if e.dxftype()=="ARC"]
        leaves=[e for e in parts if e.dxftype()=="LWPOLYLINE"]
        if len(arcs)!=1 or not leaves:
            raise ValueError("未知门图块 "+ref.dxf.handle)
        leaf=[tuple(p)[:2] for p in leaves[0].vertices_in_wcs()]
        arc=arcs[0]
        ends=arc.vertices([arc.dxf.start_angle,arc.dxf.end_angle])
        # The arc endpoint away from the depicted open leaf is the closed position.
        end=max((tuple(p)[:2] for p in ends),key=lambda p:min(math.dist(p,q) for q in leaf))
        hinge=tuple(ref.ocs().to_wcs(ref.dxf.insert))[:2]
        axis=LineString([hinge,end])
        if not .35<axis.length<3.5 or abs(axis.length-arc.dxf.radius)>.03:
            raise ValueError("门铰点、开启弧不符 "+ref.dxf.handle)
        for ids,old in doors:
            if axis.hausdorff_distance(old)<.015:
                ids.append(ref.dxf.handle)
                break
        else:doors.append(([ref.dxf.handle],axis))
    for ids,axis in doors:yield "door",ids,axis,"门扇及开启弧"
    for kind,h,g in sheet["group"]:
        if kind=="doors":
            a,b=max(zip(g.coords,list(g.coords)[1:]),key=lambda pair:math.dist(*pair))
            if math.dist(a,b)>2.4:
                yield "gate",[h],LineString([a,b]),"长门线，疑似工业门"


    yield from partitions.sliding(sheet)


def similar(v,axis,gap):
    a,b=axis.coords
    c,d=v.coords
    if abs((b[0]-a[0])*(d[1]-c[1])-(b[1]-a[1])*(d[0]-c[0]))>.12*v.length*axis.length:
        return False
    if v.centroid.distance(axis)>gap:return False
    p,q=sorted(axis.project(Point(x)) for x in (c,d))
    return q-p>=.75*v.length

def segments(g):
    pts=list(g.exterior.coords)
    return [LineString((a,b)) for a,b in zip(pts,pts[1:])]


def hinge_lines(g):
    # Vertical slices through the two ends of a narrow link between wider volumes.
    xs=sorted({x for x,y in g.exterior.coords})
    spans=[]
    for a,b in zip(xs,xs[1:]):
        if b-a<3: continue
        x=(a+b)/2
        section=g.intersection(LineString([(x,g.bounds[1]-1),(x,g.bounds[3]+1)]))
        if .9<section.length<2.8:spans.append((a,b))
    if len(spans)!=1:return [g]
    a,b=spans[0]
    parts=[g]
    for x in (a+.10,b-.10):
        axis=LineString([(x,g.bounds[1]-1),(x,g.bounds[3]+1)])
        parts=[v for p in parts for v in split(p,axis).geoms]
    return sorted(parts,key=lambda v:v.centroid.x) if len(parts)==3 and min(v.area for v in parts)>5 else [g]


def transverse(g,s):
    """Find continuous transverse walls in a large workshop by projected line coverage."""
    from shapely.geometry import box
    runs=[]
    width=g.bounds[2]-g.bounds[0]
    for kind,tag,linework in s["group"]:
        if kind!="cutline":continue
        q=affinity.translate(linework,*s["shift"])
        for a,b in zip(q.coords,list(q.coords)[1:]):
            if abs(a[0]-b[0])>=1 and abs(a[1]-b[1])<.06*abs(a[0]-b[0]):
                runs.append(((a[1]+b[1])/2,min(a[0],b[0]),max(a[0],b[0])))
    options=[]
    for y,_,_ in runs:
        if min(y-g.bounds[1],g.bounds[3]-y)<6: continue
        support=unary_union([box(a,0,b,1) for z,a,b in runs if abs(y-z)<.55])
        if support.area>.6*width:options.append((support.area,y))
    levels=[]
    for score,y in sorted(options,reverse=True):
        if any(abs(y-other)<6 for other in levels):continue
        near=[v for _,v in g.exterior.coords if abs(v-y)<.4]
        if near:y=min(near,key=lambda z:abs(z-y))
        levels.append(y)
    parts=[g]
    for y in sorted(levels):
        axis=LineString([(g.bounds[0]-1,y),(g.bounds[2]+1,y)])
        # Continue a nearly level return wall through its actual corner.
        for a,b in zip(g.exterior.coords,list(g.exterior.coords)[1:]):
            if (min(abs(a[1]-y),abs(b[1]-y))<.001 and abs(b[0]-a[0])>8
                    and .001<abs(b[1]-a[1])<.10):
                slope=(b[1]-a[1])/(b[0]-a[0])
                start,end=sorted((a,b),key=lambda q:abs(q[1]-y))
                x=g.bounds[0]-1 if end[0]>start[0] else g.bounds[2]+1
                axis=LineString([(x,start[1]+slope*(x-start[0])),start])
                break
        divided=[q for p in parts for q in split(p,axis).geoms]
        if len(divided)==len(parts)+1 and min(p.area for p in divided)>30:parts=divided
    return sorted(parts,key=lambda v:v.centroid.y)


def mezzanine_cut(poly,ground):
    """Cross the facade along the two existing side walls, keeping their slopes."""
    pts=list(poly.exterior.coords)[:-1]
    edge=ground.exterior
    touches=[Point(p).distance(edge)<.15 for p in pts]
    if sum(touches)!=2 or not any(a and b for a,b in zip(touches,touches[1:]+touches[:1])):
        raise ValueError("夹层应有一条紧邻外墙的边，请核对配准")
    extended=[]
    for i,(x,y) in enumerate(pts):
        if touches[i]:
            a,b=pts[i-1] if not touches[i-1] else pts[(i+1)%len(pts)]
            dist=math.hypot(x-a,y-b)
            if dist<.5:
                raise ValueError("夹层侧边过短")
            x,y=x+.4*(x-a)/dist,y+.4*(y-b)/dist
        extended.append((x,y))
    cutter=Polygon(extended)
    if not cutter.is_valid:
        raise ValueError("夹层延长线交叉")
    result=ground.intersection(cutter)
    if (result.geom_type!="Polygon" or result.interiors or
            result.symmetric_difference(poly).area>.02*poly.area):
        raise ValueError("夹层外墙接边变化超过容限或不连续")
    return cutter,result


def decompose(sheets):
    for key,s in sheets.items():
        s["shift"]=(-s["center"].x,-s["center"].y)
        s["outline"]=envelope(key,s)
    ground=sheets["G"]["outline"]
    upper=snap_edge(sheets["L1"]["outline"].simplify(.81),ground)
    # A short projection at an external wall is survey/model uncertainty.
    def fit(g):
        if g.difference(ground).area>.03*g.area:
            raise ValueError("上层悬挑超出配准容差，需核对基准和旋转")
        clipped=g.intersection(ground).simplify(.001)
        if clipped.geom_type!="Polygon":raise ValueError("叠层不连续，请检查配准")
        return clipped
    upper=fit(upper)
    cutter,mezz=mezzanine_cut(sheets["M"]["outline"],ground)
    parts=transverse(ground,sheets["G"])
    runs=[(a,b) for p in parts for a,b in zip(p.exterior.coords,list(p.exterior.coords)[1:])
          if abs(a[1]-b[1])<.15 and abs(a[0]-b[0])>5]
    def align(x,y):
        levels=[a[1]+(b[1]-a[1])*(x-a[0])/(b[0]-a[0]) for a,b in runs
                if min(a[0],b[0])-.1<=x<=max(a[0],b[0])+.1]
        near=[v for v in levels if abs(v-y)<.05]
        if near and Point(x,y).distance(ground.exterior)>.01:
            return x,min(near,key=lambda v:abs(v-y))
        return x,y
    upper=Polygon([align(x,y) for x,y in upper.simplify(.02).exterior.coords])
    upper=fit(upper)
    # One tall workshop storey except directly below the inserted mezzanine.
    if mezz.intersection(upper).area<.70*mezz.area:
        raise ValueError("夹层与一楼平面明显错位")
    zones=[]
    for i,p in enumerate(parts,1):
        remainder=p.difference(cutter).simplify(.002)
        if remainder.geom_type!="Polygon" or remainder.interiors:
            raise ValueError("夹层切分后出现内洞或碎片，请人工复核")
        zones.append(("G",f"Workshop {i}",remainder,0,2))
    zones+=[("G","Under mezzanine",mezz,0,1),("M","Mezzanine",mezz,1,1)]
    for i,p in enumerate(hinge_lines(upper),1):
        zones.append(("L1",f"Upper {i}",p,2,1))
    return zones


def draw_split(target,key,s,items,faces):
    import ezdxf
    d=ezdxf.new()
    d.units=6
    model=d.modelspace()
    for layer,color in (("cutline",7),("doors",1),("windows",4),("SWING-CLOSED",2),("BASE",3)):
        d.layers.add(layer,color=color)
    for kind,_,g in s["group"]:
        model.add_lwpolyline(list(affinity.translate(g,*s["shift"]).coords),dxfattribs={"layer":kind})
    for layer,color in (("PARTITION-FACE",3),("INSIDE-DOOR",6),("GATE",5)):
        d.layers.add(layer,color=color)
    for face in faces:
        model.add_line(*face["ends"],dxfattribs={"layer":"PARTITION-FACE"})
    for row in items:
        if row.get("cells"):
            model.add_line(*row["ends"],dxfattribs={"layer":"INSIDE-DOOR"})
        elif row["type"] in ("gate","slider"):
            model.add_line(*row["ends"],dxfattribs={"layer":"GATE"})
        elif row["type"]=="door":
            model.add_line(*row["ends"],dxfattribs={"layer":"SWING-CLOSED"})
    model.add_circle((0,0),.15,dxfattribs={"layer":"BASE"})
    d.saveas(target/(key+".dxf"))


def takeoff(doc,dest,project):
    sheets=separate(doc)
    zones=decompose(sheets)
    target=dest/"survey"
    target.mkdir()
    anchors=[]
    openings=[]
    traces={}
    partitions_found=[]
    for key,s in sheets.items():
        shift=s["shift"]
        delta=[v+w for v,w in zip(shift,sheets["G"]["center"].coords[0])]
        anchors.append([key,s["handle"],-shift[0],-shift[1],*delta,s["closure"],s["roof_excluded"]])
        traces[key]=[[kind,h,list(affinity.translate(g,*shift).coords)] for kind,h,g in s["group"]]
        local=[]
        for i,(kind,ids,g,evidence) in enumerate(spans(s),1):
            local.append(dict(id=f"{key}_{i:03}",sheet=key,type=kind,handles=ids,
                      ends=list(affinity.translate(g,*shift).coords),width=g.length,evidence=evidence))
        extent=unary_union([p for floor,_,p,_,_ in zones if floor==key])
        faces=partitions.detect(key,extent,traces[key],local)
        partitions_found.extend(faces)
        draw_split(target,key,s,local,faces)
        openings.extend(local)
    detailed=project["settings"].get("survey_rooms",False) or project["settings"].get("cad_package",False)
    clues={}
    symbols={}
    if detailed:
        from survey_rooms import room_plan
        zones,clues=room_plan(zones,traces,openings,sheets)
        if project["settings"].get("activity_preview"):
            from survey_evidence import fixtures
            symbols=fixtures(doc,sheets,zones)
    rooms=[]
    for i,(floor,title,poly,z,multiplier) in enumerate(zones,1):
        rooms.append(dict(name=title,room_id=title if detailed else f"Z{i:02}",floor=floor,labels=clues.get(title,[]),polygon_m=list(poly.exterior.coords)[:-1],
                          level_factor=z,height_factor=multiplier,cad_area_labels=[]))
        if title in symbols:
            rooms[-1]["symbols"]=symbols[title]
    totals=[]
    for key,s in sheets.items():
        ps=[p for k,_,p,_,_ in zones if k==key]
        u=unary_union(ps)
        if abs(u.area-sum(p.area for p in ps))>.001:raise ValueError("同层分区重叠")
        totals.append([key,len(ps),s["outline"].area,u.area,s["outline"].symmetric_difference(u).area])
    save(target/"registration.csv",["图纸","圆心图元","原图 X","原图 Y","至地面层 ΔX","至地面层 ΔY","围合半径","排除平屋面 m²"],anchors)
    save(target/"areas.csv",["楼层","分区","简化轮廓 m²","接边后 m²","对称差 m²"],totals)
    (target/"linework.json").write_text(json.dumps(traces),encoding="utf8")
    notes=["按同方向的标记圆心作平移，未估计旋转。源图 Z 不作标高。",
           "分区为测绘轮廓简化后的大区，非逐房结果。墙线缺口和平台边界待核对。",
           "夹层只占局部，地面层其余部分跨两个高度单元。净高、窗台和门窗高度未实测。"]
    if detailed:
        notes[1]="隔墙按原图和门两侧的连通空间推断，一室一热区。未确认时不合并系统，不按房名推断设备。"
    save(target/"partitions.csv",["楼层","墙线句柄","段序","内侧 A","内侧 B","线段 m","对齐端点"],
         ([r["sheet"],r["handle"],r["index"],*r["cells"],r["length"],str(r["ends"])] for r in partitions_found))
    project["survey"]=dict(anchors=anchors,areas=totals,openings=openings,partitions=partitions_found,detailed=detailed)
    project["cad"]=dict(method="survey",scale=1,basis="header",units=6,encoding=doc.encoding,
                        layers={"墙":["cutline"],"门":["doors"],"窗":["windows"]},omitted=0,notes=notes)
    project["issues"].extend(["测绘图",t] for t in notes)
    if "draft_height_m" not in project["settings"]:
        opening_table(target,openings)
    return dict(rooms=rooms,scale=1)



def export(project,model,height):
    import os
    import subprocess
    import sys
    from pathlib import Path
    from xml.etree import ElementTree as ET
    from intake import honeybee,unique,compare
    survey=project["survey"]
    lookup={f"Zone_{i}":uid for i,uid in enumerate(project["rooms"],1)}
    if survey.get("detailed"):
        lookup={r["name"]:uid for uid,r in project["rooms"].items()}
    zones=[]
    for key,uid in lookup.items():
        r=project["rooms"][uid]
        zones.append(dict(sheet=r["floor"],key=key,polygon=r["polygon_m"],
                          base=r["level_factor"]*height,height=r["height_factor"]*height))
    portable=project["settings"].get("cad_package",False)
    src=model/"draft_input.json"
    src.write_text(json.dumps(dict(geometry_only=portable,zones=zones,items=survey["openings"],detailed=survey.get("detailed"))),encoding="utf8")
    out=model/"draft"
    proc=subprocess.run([sys.executable if portable else os.environ.get("DBMCP_MODELER_PYTHON") or sys.executable,
                         Path(__file__).with_name("survey_model.py"),src,out],
                        capture_output=True,encoding="utf8",errors="replace")
    if proc.returncode:
        raise ValueError("测绘草模校验失败 "+proc.stderr[-1350:])
    def read(name):
        return json.loads((out/(name+".json")).read_text(encoding="utf8"))
    mapped=unique(honeybee(read("geometry")),"hb_id","HBJSON")
    compare(mapped,lookup,"HBJSON","CAD")
    for zone in zones:
        key=zone["key"]
        row=project["rooms"][lookup[key]]
        hb=mapped[key]
        residual=Polygon(hb["polygon"],hb["holes_m"]).symmetric_difference(Polygon(zone["polygon"])).area
        if residual>.002 or hb["block"]!=zone["sheet"]:
            raise ValueError("三维轮廓或楼层不符 "+key)
        row.update(hb_id=key,walls=hb["walls"],height_m=zone["height"],level_m=zone["base"],
                   wall_exposure="外区" if hb["walls"] else "内区")
    items=read("openings")
    if survey.get("detailed"):
        for row in items:
            if row.get("cells") and set(row["cells"])!={row.get("host"),row.get("peer")}:
                raise ValueError("内门两侧与原图不符 "+row["id"])
        save(model/"survey"/"thermal.csv",["热区","楼层","外区或核心区","图面文字线索","轮廓面积 m²","门相连热区","内门编号"],
             ([key,r["floor"],"外区" if r["walls"] else "核心区"," / ".join(r["labels"]),r["area_m2"],
               " ".join(sorted({o["host"] if o["host"]!=key else o["peer"] for o in items if "peer" in o and key in (o["host"],o["peer"])})),
               " ".join(o["id"] for o in items if "peer" in o and key in (o["host"],o["peer"]))]
              for key,uid in lookup.items() for r in [project["rooms"][uid]]))
    placed=sum("model_id" in row for row in items)
    paired=sum("peer" in row for row in items)
    if not portable:
        dsb=ET.parse(out/"Survey.xml")
        if len(dsb.findall(".//{*}Zone"))!=len(zones) or len(dsb.findall(".//{*}Opening"))!=placed+paired:
            raise ValueError("dsbXML 热区或开口数量改变")
    survey.update(openings=items,checks=read("checks"))
    project["draft"]=dict(height_m=height,floors=len(survey["anchors"]),mapping=lookup)
    project["hb_source"]="draft/geometry.json"
    project["issues"].append(["草模",f"高度单元假定 {height:g} m。窗高程 0.9–2.1 m，门 0.02–2.1 m，大门 0.02–2.8 m。"
                              f"共 {len(items)} 个门窗候选，{placed} 个写入，其中 {paired} 个为两区共用门。"])
    opening_table(model/"survey",items)


def opening_table(target,items):
    save(target/"openings.csv",["编号","图纸","类型","图元句柄","依据","平面端点 m","图宽 m","处理","热区","墙","最大偏移 m","投影宽 m","标高 m","相邻区","内侧 A","内侧 B","距墙端 m"],
         ([r["id"],r["sheet"],r["type"]," ".join(r["handles"]),r["evidence"],str(r["ends"]),r["width"],
           r.get("status","仅二维"),r.get("host"),r.get("face"),r.get("offset"),r.get("model_width"),str(r.get("z","")),r.get("peer"),
           *(r.get("cells") or ["",""]),str(r.get("jamb_m",""))]
          for r in items))