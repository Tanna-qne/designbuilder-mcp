"""Normalize known local geometry and read-back formats without starting a solver."""
from collections import defaultdict
from pathlib import Path
import json
import math
import re

from prep_io import number, read_csv, save
import facade
import revisions


def unique(rows, key, source):
    by_id = {}
    for i, r in enumerate(rows, 1):
        uid = str(r.get(key) or "").strip()
        if not uid or uid in by_id:
            raise ValueError(f"{source} 第 {i} 条 {key} 缺失或重复 {uid}，请核对全局编号")
        by_id[uid] = r
    return by_id


def compare(left, right, a, b):
    x, y = set(left)-set(right), set(right)-set(left)
    if x or y:
        raise ValueError(f"编号冲突，核对映射。仅 {a} 有 {sorted(x)}，仅 {b} 有 {sorted(y)}")


def identify(obj):
    if isinstance(obj, dict):
        if obj.get("type") == "Model" and obj.get("rooms"):
            return "HBJSON"
        if obj.get("floors"):
            return "layout"
        if obj.get("rooms"):
            return "rooms"
        if obj and all(isinstance(v,dict) and "zone" in v and "block" in v for v in obj.values()):
            return "handles"
    if isinstance(obj,list) and obj and all(isinstance(v,dict) for v in obj):
        if all("zone" in v and "attrs" in v for v in obj):
            return "readback"
        if all("block" in v and "polygon" in v for v in obj):
            return "zones"
    return None


def face_area(face):
    pts = face["geometry"]["boundary"]
    return math.sqrt(sum(sum(a[i]*b[i-1]-a[i-1]*b[i] for a,b in
                             zip(pts,pts[1:]+pts[:1]))**2 for i in range(3))) / 2


def honeybee(model):
    if model.get("units") != "Meters":
        raise ValueError("HBJSON 需要明确的 Meters 坐标单位")
    for room in model["rooms"]:
        floors = [f for f in room["faces"] if f["face_type"]=="Floor"]
        from shapely.geometry import Polygon
        from shapely.ops import unary_union
        parts = [f["geometry"] for f in floors]
        levels = {round(v[2],5) for g in parts for v in g["boundary"]}
        base = unary_union([Polygon([v[:2] for v in g["boundary"]],
                          [[v[:2] for v in ring] for ring in g.get("holes") or []]) for g in parts])
        if len(levels)!=1 or base.geom_type!="Polygon":
            raise ValueError("HBJSON 楼板标高或多块轮廓需复核 "+room["identifier"])
        walls, count = [], 0
        for f in room["faces"]:
            if f["face_type"]!="Wall" or f["boundary_condition"]["type"]!="Outdoors":
                continue
            vs = f["geometry"]["boundary"]
            bottom = min(v[2] for v in vs)
            ends = [v[:2] for v in vs if abs(v[2]-bottom)<.0001]
            if len(ends)!=2:
                raise ValueError("异形外墙需人工确认 "+room["identifier"])
            a,b=ends
            nx,ny = f["geometry"]["plane"]["n"][:2]
            if (b[1]-a[1])*nx-(b[0]-a[0])*ny < 0:
                a,b=b,a
            windows = f.get("apertures",[])
            count += len(windows)
            walls.append([*a,*b,face_area(f)/math.dist(a,b),sum(map(face_area,windows))])
        yield dict(name=room.get("display_name") or room["identifier"], block=room["story"],
                   polygon=list(base.exterior.coords)[:-1], hb_id=room["identifier"],
                   holes_m=[list(r.coords)[:-1] for r in base.interiors],
                   walls=walls, windows=count)


def normalize(kind, obj, source):
    from shapely.geometry import Polygon
    if kind=="layout":
        floors=unique(obj["floors"],"label",source)
        if any(not f["rooms"] for f in floors.values()):
            raise ValueError(source+" 空楼层")
        records=[dict(r,block=key,height_m=f.get("height"),level_m=f.get("level"))
                 for key,f in floors.items() for r in f["rooms"]]
    elif kind=="HBJSON":
        records=list(honeybee(obj))
    elif kind=="rooms":
        records=obj["rooms"]
    else:
        records=obj
    rows=[]
    for n,r in enumerate(records,1):
        label=f"{source} 第 {n} 条 "
        floor=str(r.get("block") or r.get("floor") or "").strip()
        if not floor and kind!="rooms":
            raise ValueError(label+"缺楼层")
        name=str(r.get("name","")).strip()
        if not name:
            raise ValueError(label+"缺名称")
        local=str(r.get("room_id") or "").strip()
        uid=str(r.get("global_id") or (f"{floor}/{local}" if local and floor else local)
                or (name if kind!="rooms" else f"R{n:03}"))
        if not local and not r.get("global_id") and floor:
            uid=name if name.startswith(floor+" ") else floor+"/"+name
        poly=r.get("polygon",r.get("polygon_m"))
        if not poly:
            raise ValueError(label+"缺轮廓 polygon_m")
        g=Polygon(poly,r.get("holes_m") or [])
        if g.is_empty or not g.is_valid or g.area<=0:
            raise ValueError(label+"无效轮廓")
        area=number(r.get("area_m2",g.area),label+"面积",positive=True)
        if "area" in r and abs(number(r["area"],label+"轮廓",positive=True)-g.area)>.01:
            raise ValueError(label+"轮廓与 area 不一致")
        row=dict(r,room_id=uid,local_id=local or name, floor=floor,name=name,
                 polygon_m=poly,model_area_m2=g.area,area_m2=area,
                 area_source="原表" if "area_m2" in r else "轮廓暂用", sources=[source])
        row.pop("polygon",None)
        rows.append(row)
    return unique(rows,"room_id",source)


def merge_geometry(documents, project):
    from shapely.geometry import Polygon
    rooms=project["rooms"]
    for name,kind,obj in documents:
        incoming=normalize(kind,obj,name)
        if not rooms:
            rooms.update(incoming)
            continue
        compare(rooms,incoming,"已有几何",name)
        for uid,r in incoming.items():
            old=rooms[uid]
            a,b=[Polygon(v["polygon_m"],v.get("holes_m") or []) for v in (old,r)]
            if a.symmetric_difference(b).area>.002:
                raise ValueError(f"{name} {uid} 轮廓冲突")
            for k,v in r.items():
                if k in ("sources","polygon_m","holes_m","model_area_m2","area_source","area_m2"):
                    continue
                if k in old and old[k]!=v:
                    raise ValueError(f"{name} {uid} {k} 冲突")
                old[k]=v
            if r["area_source"]=="原表":
                if old["area_source"]=="原表" and abs(old["area_m2"]-r["area_m2"])>.001:
                    raise ValueError(f"{name} {uid} 面积冲突")
                old.update(area_source="原表",area_m2=r["area_m2"])
            old["sources"].append(name)


def candidates(project, dest):
    rows=list(project["rooms"].values())
    floors=defaultdict(list)
    for r in rows:
        floors[r["floor"]].append(r)
    segments, zones=[], []
    for rooms in floors.values():
        from shapely.geometry import Polygon
        group=[]
        for r in rooms:
            g=Polygon(r["polygon_m"],r.get("holes_m") or [])
            group.append(dict({"space_type":"","system":""}, **r, _poly=g))
        edges, suggestions=facade.segments(group)
        for edge in edges:
            edge[0]=f"W{len(segments)+1:05}"
            edge[6]=project["rooms"][edge[1]].get("height_m") or ""
            segments.append(edge)
        zones.extend(suggestions)
        for row in suggestions:
            project["rooms"][row[0]]["adjacent"]=row[-2]
    save(dest/"walls_candidate.csv",facade.FACES,segments)
    save(dest/"zones_candidate.csv","room_id name area_m2 floor space_type system schedule adjacent exposure".split(),zones)
    project["candidate_segments"]=len(segments)


def readback(project, raw, totals, handles):
    rooms=project["rooms"]
    if handles:
        project["zone_map"]=handles
    if raw:
        by_zone=unique(raw,"zone","readback")
        project["native"]=by_zone
        if not rooms:
            for key,r in by_zone.items():
                rooms[key]=dict(room_id=key,name=key,local_id=key,floor=r["block"],sources=["readback"])
        groups=defaultdict(list)
        for uid,r in rooms.items():
            groups[r.get("zone_id") or uid].append(uid)
        compare(groups,by_zone,"模型热区","readback")
        for key,rec in by_zone.items():
            net=number(rec.get("area"),key+" 回读面积",positive=True)
            for uid in groups[key]:
                r=rooms[uid]
                if r["floor"]!=rec["block"]:
                    raise ValueError(f"{key} 回读楼层冲突")
                if len(groups[key])==1:
                    r.update(net_m2=net,zone_id=key)
                    if r.get("area_source")!="原表":
                        r.update(area_m2=net,area_source="DB回读")
                    r["schedule"]=rec["attrs"].get("OccupancySchedule","")
                else:
                    project["issues"].append([uid,"共享热区，未分摊净面积或负荷"])
    if totals:
        floors=unique(totals,"floor","office-readback.csv")
        if rooms:
            compare(floors,{r["floor"] for r in rooms.values()},"逐层回读","几何")
        for floor,s in floors.items():
            group=[r for r in rooms.values() if r["floor"]==floor]
            a=number(s["outline_m2"],floor+" 轮廓",positive=True)
            b=number(s["db_zone_m2"],floor+" 回读",positive=True)
            if group:
                ids={r.get("zone_id") or r["room_id"] for r in group}
                if len(ids)!=number(s["zones"],floor+" 分区数",positive=True,integer=True):
                    raise ValueError(f"{floor} 热区数量冲突")
                if all("model_area_m2" in r for r in group) and abs(sum(r["model_area_m2"] for r in group)-a)>.01:
                    raise ValueError(f"{floor} 轮廓面积与汇总冲突")
                if project.get("hb_source") and s.get("xml_windows") and sum(r["windows"] for r in group)!=number(s["xml_windows"],floor+" 窗数",integer=True):
                    raise ValueError(f"{floor} 开窗数量与汇总冲突")
                if raw and abs(sum(float(by_zone[k]["area"]) for k in ids)-b)>.01:
                    raise ValueError(f"{floor} 回读面积与汇总冲突")
            project["area_audit"].append([floor,a,b,a-b,(a-b)/a])
            if abs(a-b)>.01:
                project["issues"].append([floor,f"轮廓与回读差 {a-b:.3f} m²，查边界和墙厚"])


def geometry(src, dest, project, files, config):
    documents=[]
    other={}
    for path in files:
        if path.suffix.lower()==".dxf" and config.get("profile")=="dwglab_AB":
            import sys
            sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"dxf_import"))
            from dwglab_office import takeoff
            obj=takeoff(path)
            kind="layout"
            project["issues"].append([path.name,"专用规则按剖面采用米，原 DWG 单位标记为英寸，需确认"])
            project["dxf_profile"]={k:obj[k] for k in ("origin","section_levels","reference","source_units","assumed_unit")}
            (dest/"layout_from_dxf.json").write_text(json.dumps(obj,ensure_ascii=False),encoding="utf8")
        elif path.suffix.lower()==".dxf":
            revisions.load(path,dest/"drawing",config)
            obj=json.loads((dest/"drawing/rooms.json").read_text(encoding="utf-8-sig"))
            kind="rooms"
        else:
            obj=json.loads(path.read_text(encoding="utf-8-sig"))
            kind=identify(obj)
        if not kind:
            project["issues"].append([path.name,"未识别结构，检查楼层、轮廓或热区字段"])
            continue
        if kind=="HBJSON" and "hb_source" in project:
            raise ValueError(f"{path.name} 重复 HBJSON，请只保留一个版本")
        if kind in ("handles","readback"):
            if kind in other:
                raise ValueError(f"{path.name} 多份 {kind} 映射")
            other[kind]=obj
            size=len(obj)
        else:
            documents.append((path.name,kind,obj))
            size=(sum(len(f["rooms"]) for f in obj["floors"]) if kind=="layout"
                  else len(obj) if kind=="zones" else len(obj["rooms"]))
            if kind=="rooms":
                project["unmatched"].extend(obj.get("unassigned_blocks",[]))
            if kind=="HBJSON":
                project["hb_source"]=path.name
        project["files"][path.name]=[kind,size,"几何 / 编号校验","project.json","完成",""]
    if project["settings"].get("build_geometry"):
        if config.get("profile")!="dwglab_AB" or not (dest/"layout_from_dxf.json").exists() or len(documents)!=1:
            raise ValueError("build_geometry 仅适用于单独提供的 dwglab_AB 图纸")
        import os, sys, subprocess
        # The geometry writer sets APPDATA. Keep it isolated from subsequent projects.
        proc=subprocess.run([os.environ.get("DBMCP_MODELER_PYTHON") or sys.executable,
                             Path(__file__).resolve().parents[1]/"cad_zones.py",
                             dest/"layout_from_dxf.json",dest/"cad"],capture_output=True,
                            encoding="utf8",errors="replace")
        if proc.returncode:
            raise ValueError("CAD 几何转换失败 "+proc.stderr[-1200:])
        hb=dest/"cad"/"geometry.json"
        documents.append(("cad/geometry.json","HBJSON",json.loads(hb.read_text(encoding="utf8"))))
        project["hb_source"]="cad/geometry.json"
        project["issues"].append(["CAD","按专用规则重建。窗墙比、分区和用途均为建模假设，需复核"])
    if documents:
        merge_geometry(documents,project)
        candidates(project,dest)
        for r in project["rooms"].values():
            if "walls" in r:
                r["wall_exposure"]="外区" if r["walls"] else "内区"
                if not r["walls"]:
                    r["exposure"]="内区"
    totals=[]
    for path in src.glob("*.csv"):
        if path.name in ("office-readback.csv","floor-readback.csv"):
            totals=read_csv(path,["floor","zones","outline_m2","db_zone_m2"])
            project["files"][path.name]=["floor totals",len(totals),"逐层核对","model/area.csv","完成",""]
    readback(project,other.get("readback"),totals,other.get("handles"))
    if totals:
        save(dest/"area.csv",["楼层","轮廓 m²","回读 m²","差额 m²","比例"],project["area_audit"])
