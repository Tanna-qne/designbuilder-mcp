"""Locate swing doors and glazed spans from drawing evidence, then match model walls."""
import json
import math
import re
from collections import defaultdict
from itertools import pairwise


def symbols(entities, roles, levels, scale, default_floor):
    """Convert WCS modelspace or transformed block geometry into metric candidates."""
    arcs, lines = [], defaultdict(list)

    def point(p):
        return (float(p[0])*scale, float(p[1])*scale)

    def visit(items, parent="0", inherited="", floor="", handles=(), stack=()):
        for e in items:
            layer=parent if e.dxf.layer=="0" else e.dxf.layer
            role=roles.get(layer,"") or inherited
            story=levels.get(layer,"") or floor
            source=getattr(e,"source_of_copy",None)
            handle=e.dxf.handle or (source.dxf.handle if source is not None else None)
            trail=handles+((handle,) if handle else ())
            kind=e.dxftype()
            if kind=="INSERT":
                name=e.dxf.name
                if len(stack)>=12 or name in stack:
                    continue
                if not role and re.search(r"DOOR|PUERTA|WINDOW|VENTANA|GLAZ",name,re.I):
                    role="door" if re.search(r"DOOR|PUERTA",name,re.I) else "bridge"
                if role or not stack:
                    for ref in e.multi_insert() if e.mcount>1 else [e]:
                        visit(ref.virtual_entities(),layer,role,story,trail,stack+(name,))
                continue
            if role not in ("door","bridge"):
                continue
            story=story or default_floor
            if kind=="ARC":
                angle=(e.dxf.end_angle-e.dxf.start_angle)%360
                if not 75<=angle<=105 or not .52<=e.dxf.radius*scale<=1.65:
                    continue
                center=point(e.ocs().to_wcs(e.dxf.center))
                arcs.append((story,center,[point(e.start_point),point(e.end_point)],trail))
            elif role=="bridge" and not re.search("HEADER|OPENING",layer,re.I):
                if kind=="LINE":
                    pts=[point(e.dxf.start),point(e.dxf.end)]
                elif kind=="LWPOLYLINE" and not e.has_arc:
                    pts=[point(p) for p in e.vertices_in_wcs()]
                    if e.closed:
                        pts+=pts[:1]
                else:
                    continue
                for a,b in pairwise(pts):
                    if .40<=math.dist(a,b)<=6:
                        if max(abs(a[0]-b[0]),abs(a[1]-b[1]))==abs(a[0]-b[0]):
                            reverse=a[0]>b[0]
                        else:
                            reverse=a[1]>b[1]
                        lines[story].append((b,a,trail) if reverse else (a,b,trail))

    visit(entities)
    rows=[]
    def add(story,kind,spans,handles,reason):
        rows.append(dict(id=f"C{len(rows)+1:05}",sheet=story,type=kind,ends=spans[0],
                         choices=spans,handles=sorted(set(handles)),width=math.dist(*spans[0]),
                         evidence=reason,status="未匹配同層牆面"))
    seen=set()
    for story,center,ends,trail in arcs:
        key=(story,center,*sorted(ends))
        if key in seen:
            continue
        seen.add(key)
        add(story,"door",[[center,p] for p in ends],trail,"門扇弧及兩個半徑方向")
    for story,segments in lines.items():
        groups=defaultdict(list)
        for a,b,trail in segments:
            w=math.dist(a,b)
            u=tuple((j-i)/w for i,j in zip(a,b))
            # End stations along the span remain the same across frame lines.
            key=(round(math.atan2(u[1],u[0]),4),round(sum(i*j for i,j in zip(a,u)),2),
                 round(sum(i*j for i,j in zip(b,u)),2))
            groups[key].append((u[0]*a[1]-u[1]*a[0],a,b,trail))
        for group in groups.values():
            bands=[]
            for s in sorted(group):
                if not bands or s[0]-bands[-1][0][0]>.47:
                    bands.append([])
                bands[-1].append(s)
            for band in bands:
                x,y=band[0],band[-1]
                if y[0]-x[0]<.012:
                    continue
                ends=[tuple((a+b)/2 for a,b in zip(x[i],y[i])) for i in (1,2)]
                add(story,"window",[ends],[h for s in band for h in s[3]],"同跨平行窗框線")
    return rows


def assign(hb, rows):
    from survey_model import project, place
    by_floor=defaultdict(list)
    for room in hb.rooms:
        for face in room.faces:
            bc=face.boundary_condition
            if face.type.name!="Wall" or bc.name not in ("Outdoors","Surface"):
                continue
            if bc.name=="Surface" and face.identifier>bc.boundary_condition_objects[0]:
                continue
            by_floor[room.story].append(face)
    matched=[]
    for row in rows:
        found=[]
        for face in by_floor[row["sheet"]]:
            bc=face.boundary_condition
            if row["type"]=="window" and bc.name!="Outdoors":
                continue
            for ends in row["choices"]:
                result=project(face,ends,.31,True)
                # A frame outline may create a wall face a few centimetres shorter
                # than its own outside span. Preserve the jamb clearance and record
                # the resulting clear width, without resizing any door.
                if not result and row["type"]=="window":
                    a,b=ends
                    width=math.dist(a,b)
                    trim=min(.03,width*.035)
                    reduced=[[x+(y-x)*trim/width for x,y in zip(p,q)] for p,q in ((a,b),(b,a))]
                    result=project(face,reduced,.31,True)
                    if result and result[2]-result[1]>=.90*width:
                        ends=reduced
                    else:
                        result=None
                if result:
                    found.append((face,ends))
        if len(found)!=1:
            if found:
                row["status"]="牆面或開門方向不唯一"
            continue
        face,span=found[0]
        row["ends"]=span if row["type"]=="door" else row["ends"]
        row["fit_span"]=span
        if face.boundary_condition.name=="Surface":
            row["cells"]=[face.parent.identifier,face.boundary_condition.boundary_condition_objects[-1]]
        row["host_face"]=face.identifier
        matched.append(row)
    place(hb,matched,True)
    hb.check_all()


def apply(project, path):
    from honeybee.model import Model
    rows=project.get("cad_openings",[])
    if not rows:
        return
    hb=Model.from_dict(json.loads(path.read_text(encoding="utf8")))
    try:
        assign(hb,rows)
    except (AssertionError,ValueError,KeyError,IndexError,RuntimeError) as exc:
        for row in rows:
            for key in ("host","model_id","peer","face","xy","z","model_width","offset","peer_face"):
                row.pop(key,None)
            row["status"]="三維開口校驗未過，整批回退"
        project["issues"].append(["CAD","開口回退，保留原草模。"+str(exc)[:230]])
        return
    path.write_text(json.dumps(hb.to_dict(),ensure_ascii=False),encoding="utf8")
    sync_zones(hb,path.with_name("zones.json"))


def sync_zones(hb,path):
    """Refresh the auxiliary zone table after adding openings to the extruded model."""
    zones=json.loads(path.read_text(encoding="utf8"))
    rooms={r.display_name:r for r in hb.rooms}
    for z in zones:
        room=rooms[z["name"]]
        z.update(windows=len(room.apertures),doors=len(room.doors))
    path.write_text(json.dumps(zones,ensure_ascii=False,indent=1),encoding="utf8")


def report(project, folder):
    rows=project.get("cad_openings",[])
    if not rows:
        return
    from survey import opening_table
    opening_table(folder,rows)
    count=sum("model_id" in r for r in rows)
    project["issues"].append(["CAD",f"共 {len(rows)} 個開口候選，放置 {count} 個。窗高程 0.9–2.1 m，門 0.02–2.1 m，均為假設。"])
