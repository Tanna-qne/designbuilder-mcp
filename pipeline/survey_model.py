"""Export static multi-height CAD zones using the locally installed geometry writer."""
import json
import math
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from honeybee.room import Room
from honeybee.model import Model
from honeybee.aperture import Aperture
from honeybee.door import Door
from honeybee.boundarycondition import boundary_conditions
from ladybug_geometry.geometry3d import Point3D, Face3D, Polyface3D
from shapely.geometry import Polygon
from shapely.ops import unary_union


def project(face,ends,tolerance=.52,detailed=False):
    vs=face.geometry.boundary
    base=min(p.z for p in vs)
    a,b=[p for p in vs if abs(p.z-base)<1e-5][:2]
    dx,dy=b.x-a.x,b.y-a.y
    length=math.hypot(dx,dy)
    if length<.4:return
    dx,dy=dx/length,dy/length
    along=sorted((x-a.x)*dx+(y-a.y)*dy for x,y in ends)
    cross=[(x-a.x)*dy-(y-a.y)*dx for x,y in ends]
    width=along[1]-along[0]
    limit=max(map(abs,cross))
    if width<.35 or limit>tolerance or abs(cross[1]-cross[0])>.14*width:return
    start,end=max(.04,along[0]),min(length-.04,along[1])
    if detailed and end-start<.92*width and width<=length and width-(end-start)<.20:
        start=max(.04,min(length-.04-width,along[0]))
        end=min(length-.04,start+width)
    if end-start<.92*width:return
    return limit,start,end,[(a.x+dx*u,a.y+dy*u) for u in (start,end)],base


def place(hb,items,detailed=False):
    placed={}
    faces={f.identifier:f for r in hb.rooms for f in r.faces}
    for row in sorted(items,key=lambda x:(x["type"]=="window",-x["width"])):
        row["status"]="未匹配外墙，可能为室内或边界不足"
        interior=bool(row.get("cells")) or row["type"]=="slider"
        if interior:
            row["status"]="内门候选，未匹配共同分区面"
        tolerance=.4 if interior else .52
        if row["type"]=="gate":
            if max(row.get("jamb_m",[1]))>.45:
                row["status"]="大门缺少两侧墙端支持"
                continue
            tolerance=.8
        candidates=[]
        for r in hb.rooms:
            if r.story!=row["sheet"]:continue
            for face in r.faces:
                if row.get("host_face") and row["host_face"]!=face.identifier:continue
                if face.type.name!="Wall":continue
                if interior:
                    if face.boundary_condition.name!="Surface":continue
                    other=faces[face.boundary_condition.boundary_condition_objects[0]]
                    if other.parent.story!=r.story or face.identifier>other.identifier:continue
                elif face.boundary_condition.name!="Outdoors":continue
                if detailed and row.get("cells") and set(row["cells"])!={r.identifier,other.parent.identifier}:
                    continue
                result=project(face,row.get("fit_span",row["ends"]),tolerance,detailed)
                if result:
                    candidates.append((r.identifier,face,result))
        if len(candidates)!=1:
            if candidates:row["status"]="匹配墙不唯一"
            continue
        name,face,(offset,start,end,xy,base)=candidates[0]
        spans=placed.setdefault(face.identifier,[])
        for a,b in spans if detailed else ():
            u,v=start,end
            if abs(b-start)<.025:
                start=b+.03
            elif abs(a-end)<.025:
                end=a-.03
            if (u,v)!=(start,end):
                xy=[tuple(x+(y-x)*(t-u)/(v-u) for x,y in zip(*xy)) for t in (start,end)]
        if (detailed and end-start<.90*row['width']) or any(start<b+.025 and end>a-.025 for a,b in spans):
            row["status"]="投影重叠，需核对门窗组合"
            continue
        lo,hi={"slider":(.02,2.8),"gate":(.02,2.8),"door":(.02,2.1),"window":(.9,2.1)}[row["type"]]
        if base+hi>max(p.z for p in face.geometry.boundary)-.04:
            row["status"]="假定高度超出墙面"
            continue
        pts=[Point3D(*xy[i],base+z) for i,z in ((0,lo),(1,lo),(1,hi),(0,hi))]
        g=Face3D(pts)
        if g.normal.dot(face.geometry.normal)<0:g=Face3D(pts[::-1])
        uid="Op_"+row["id"]
        if interior:
            other=faces[face.boundary_condition.boundary_condition_objects[0]]
            # Add matching doors to both sides before restoring Surface adjacency.
            face.boundary_condition=boundary_conditions.outdoors
            other.boundary_condition=boundary_conditions.outdoors
            face.add_door(Door(uid,g))
            other.add_door(Door(uid+"_back",g.flip()))
            face.set_adjacency(other)
            row.update(peer=other.parent.identifier,peer_face=other.identifier)
        elif row["type"]=="window":face.add_aperture(Aperture(uid,g))
        else:face.add_door(Door(uid,g))
        spans.append((start,end))
        row.update(status="写入草模",model_id=uid,host=name,face=face.identifier,offset=offset,
                   model_width=end-start,xy=xy,z=[base+lo,base+hi])


def build(plan,out):
    out.mkdir()
    rooms=[]
    outlines=[]
    for r in plan["zones"]:
        pts=[Point3D(x,y,r["base"]) for x,y in r["polygon"]]
        f=Face3D(pts)
        if f.normal.z<0:f=Face3D(pts[::-1])
        volume=Polyface3D.from_offset_face(f,r["height"])
        room=Room.from_polyface3d(r["key"],volume)
        room.story=r["sheet"]
        rooms.append(room)
        outlines.append(Polygon(r["polygon"]))
    hb=Model("Survey_Draft",rooms,units="Meters",tolerance=.001,angle_tolerance=.1)
    hb.solve_adjacency(intersect=True,tolerance=.001,angle_tolerance=.1)
    place(hb,plan["items"],plan.get("detailed",False))
    hb.check_all()
    areas={}
    matches=[]
    for r,g in zip(hb.rooms,outlines):
        if abs(g.area-r.floor_area)>.002:raise ValueError("房间面积改变 "+r.identifier)
        for f in r.faces:
            pair=f.type.name+"-"+f.boundary_condition.name
            areas[pair]=areas.get(pair,0)+f.area
            if pair=="Floor-Surface":
                matches.append([r.identifier,f.boundary_condition.boundary_condition_objects[-1],f.area])
    expected=unary_union(outlines).area
    if abs(expected-areas.get("RoofCeiling-Outdoors",0))>.01 or areas.get("Floor-Outdoors",0)>.01:
        raise ValueError("层间接触面未配对 "+str(areas)+" expected "+str(expected))
    if plan.get("detailed"):
        for room in hb.rooms:
            exterior=any(f.type.name=="Wall" and f.boundary_condition.name=="Outdoors" for f in room.faces)
            room.display_name=room.identifier+(" Perimeter" if exterior else " Core")
    if not plan.get("geometry_only"):
        import massing
        massing.model_to_dsbxml_file(hb,str(out/"Survey.xml"))
    for name,data in (("geometry",hb.to_dict()),("openings",plan["items"]),("checks",dict(areas=areas,matched=matches,roof=expected))):
        (out/(name+".json")).write_text(json.dumps(data,ensure_ascii=False),encoding="utf8")


if __name__=="__main__":
    build(json.loads(Path(sys.argv[1]).read_text(encoding="utf8")),Path(sys.argv[2]))
