"""Shared project state for preprocessing, decisions and existing-result review."""
import csv
import hashlib
import json
from pathlib import Path
import shutil
import sys

import facade
from intake import unique, compare, geometry
from intervals import convert
from prep_io import read_csv, save, number

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"offline_review"))
STEPS={
    "model/changes.csv":"old.csv old.dxf old.json new.csv new.dxf new.json",
    "model/wwr.csv":"walls.csv north.txt",
    "model/zones.csv":"zones.csv",
    "model/report.html":"layers.csv profiles.csv calendar.csv",
    "model/fresh_air.csv":"air.csv",
    "review/建筑能耗复核.xlsx":"rooms.csv weather.csv hourly.csv limits.json",
    "loads/peaks.csv":"cooling.csv heating.csv",
    "review/room_review.xlsx":"oa.csv lpd.csv decisions.xlsx rules.json",
    "project.json":"year.txt settings.json DEMO.txt assignments.json",
}
KNOWN={s:k for k,v in STEPS.items() for s in v.split()}
HEAD=["文件","结构","记录数","处理模块","输出","状态","说明"]


def contents(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def working_csv(path, fields, records):
    # Only in the private staging directory. The public writers escape Excel formulas.
    with path.open("w",encoding="utf-8-sig",newline="") as stream:
        writer=csv.writer(stream)
        writer.writerow(fields)
        writer.writerows(records)


def stage(source, src, out, data, decisions=None):
    src.mkdir()
    cfg=contents(source/"settings.json") if (source/"settings.json").is_file() else {}
    allowed={"project","version","ez","columns","dxf","gbxml","remember","build_geometry","single_floor","draft_height_m","survey_rooms","activity_preview","cad_package"}
    if not isinstance(cfg,dict) or set(cfg)-allowed or any(
            not isinstance(cfg.get(k,{}),dict) for k in ("columns","dxf","single_floor")):
        raise ValueError("settings.json 未识别的选项")
    if any(type(cfg[k]) is not bool for k in ("gbxml","remember","build_geometry","survey_rooms","activity_preview","cad_package") if k in cfg):
        raise ValueError("settings.json 开关应为 true 或 false")
    project=data["project"]=dict(schema=1, project=cfg.get("project",source.name), files={},
        rooms={},area_audit=[],unmatched=[],issues=[],conversions=[],units="m",settings=cfg)
    files=project["files"]
    inputs=sorted(p for p in source.iterdir() if p.is_file())
    if (source/"dashboard.html").exists() or (source/"manifest.csv").exists():
        raise ValueError("请选原始输入，不能把上次输出当成项目")
    if decisions:
        if any(f.name=="decisions.xlsx" for f in inputs):
            raise ValueError("复核表冲突，请仅指定一份")
        inputs.append(Path(decisions).resolve(strict=True))
    year=None
    if (source/"year.txt").is_file():
        year=number((source/"year.txt").read_text(encoding="utf-8-sig").strip(),"年份",
                    integer=True,positive=True,high=9998)
    project["year"]=year
    drawings=[]
    for path in inputs:
        key="decisions.xlsx" if decisions and path==inputs[-1] else path.name
        if path.is_symlink():
            raise ValueError(path.name+" 不接受符号链接")
        ext=path.suffix.lower()
        if ext==".xml" and path.name.lower().endswith(".dsb.xml"):
            if list(src.glob("*.dsb.xml")):
                raise ValueError("重复 dsbXML")
            shutil.copyfile(path,src/key)
        elif key in ("office-readback.csv","floor-readback.csv") or (
                key not in KNOWN and ext in (".json",".hbjson",".dxf",".dwg")):
            if ext==".csv" and any(s.endswith("-readback.csv") for s in files):
                raise ValueError("逐层汇总重复")
            shutil.copyfile(path,src/key)
            if ext!=".csv":
                drawings.append(src/key)
            files[key]=[ext,None,"输入识别","","未识别","结构未匹配"]
        elif key in KNOWN:
            n=1
            if key in ("hourly.csv","heating.csv","cooling.csv"):
                n=convert(path,src/key,cfg.get("columns",{}).get(key,{}),year,project)
            else:
                shutil.copyfile(path,src/key)
                if ext==".csv":
                    with path.open(encoding="utf-8-sig",newline="") as f:
                        n=sum(1 for _ in csv.reader(f))-1
            output=KNOWN[key]
            files[key]=[ext,n,output.split("/")[0],output,"完成",""]
        else:
            files[key]=[ext,None,"输入识别","","未识别","不支持的文件，请核对来源和格式"]
            project["issues"].append([key,"未识别，请检查输入格式"])
    if sum(p.suffix.lower() in (".dxf",".dwg") for p in drawings)>1:
        raise ValueError("多份 DXF 需先按楼层对齐")
    if cfg.get("dxf",{}).get("profile")!="dwglab_AB" and any(p.suffix.lower() in (".dxf",".dwg") for p in drawings) and len(drawings)>1:
        raise ValueError("DXF 与其他几何并存，请核对输入版本后分别处理")
    model=out/"model"
    if not drawings:
        drawings=[p for p in src.glob("new.*") if p.suffix in (".json",".dxf")
                  and (p.suffix==".dxf" or all("polygon_m" in r for r in contents(p).get("rooms",[])))]
    geometry(src,model,project,drawings,cfg.get("dxf",{}))
    ordinary="cad" in project and "survey" not in project
    if cfg.get("cad_package") and "cad" not in project:
        raise ValueError("cad_package 需要 CAD 图纸")
    if cfg.get("activity_preview") and not (ordinary or cfg.get("survey_rooms")):
        raise ValueError("activity_preview 需要普通 CAD 或 survey_rooms")
    if cfg.get("cad_package") or (ordinary and cfg.get("activity_preview")):
        from cad_review import hint
        project["cad_review"]=True
        for room in project["rooms"].values():
            room["cad_hint"]=hint(room)
    if cfg.get("survey_rooms") and ("survey" not in project or "draft_height_m" not in cfg):
        raise ValueError("survey_rooms 需要带十字定位点的测绘图和 draft_height_m")
    if "draft_height_m" in cfg:
        if "single_floor" in cfg or project.get("hb_source") or not project.get("cad"):
            raise ValueError("draft_height_m 仅用于普通 CAD 图，不能叠加已有模型或其他拉伸选项")
        import cad_auto
        cad_auto.draft(project,model,number(cfg["draft_height_m"],"草模层高",positive=True))
    if "single_floor" in cfg:
        single_floor(model,project,cfg["single_floor"])
    for path in src.glob("*.dsb.xml"):
        import boundary
        boundary.run(path,src,model,project)
        data["log"].append(["原生核对","dsbXML 构造及可用的墙厚核对数据见 project.json"])
    if project["unmatched"]:
        project["issues"].append(["DXF",f'未分配图块 {len(project["unmatched"])} 个'])
    if project.get("candidate_segments"):
        data["log"].append(["几何提取",f'{len(project["rooms"])} 个房间，按层生成 {project["candidate_segments"]} 段候选外墙'])
    if project["area_audit"]:
        data["log"].append(["面积核对","逐层对比见 model/area.csv"])
    if project.get("zone_map"):
        data["log"].append(["热区映射","已读取句柄，未据此推测房间关系"])
    if project["conversions"]:
        save(out/"conversions.csv",["文件","原列","原单位","目标","目标单位","系数","分钟","时间"],project["conversions"])
    if "rooms.csv" in files:
        design=read_csv(src/"rooms.csv",["room_id","name","area_m2"])
        present={c for c in ("cooling_kw","heating_kw") if c in design[0]}
        if len(present)==1:
            raise ValueError("rooms.csv 设计负荷列不完整，请核对 cooling_kw 和 heating_kw")
        if not present:
            files["rooms.csv"][3]="review/room_review.xlsx"
            project["list_only"]=True
    if "new.csv" in files:
        ids=[r.get("room_id") for r in read_csv(src/"new.csv",["name"])]
        revision=any(k.startswith("old.") for k in files)
        if all(ids) and len(ids)==len(set(ids)):
            merge_list(project,src/"new.csv")
            files["new.csv"][2:4]=["房间清单及分区","model/zones.csv"]
            if revision:
                files["new.csv"][-1]="另用于版本比对 model/changes.csv"
        elif revision:
            files["new.csv"][2]="版本比对"
            files["new.csv"][-1]="缺全局唯一编号，仅用于版本比对"
            if not (project["rooms"] or "rooms.csv" in files or "zones.csv" in files) and any(
                    key in files for key in ("cooling.csv","heating.csv")):
                raise ValueError("new.csv 缺全局唯一 room_id，无法核对冷热负荷，请提供房间清单")
            data["log"].append(["版本比对","new.csv 无全局唯一编号，未用于分区"])
        else:
            raise ValueError("单独的 new.csv 用于分区，需要全局唯一 room_id")
    for key in ("zones.csv","rooms.csv"):
        if key in files:
            merge_list(project,src/key)
    rooms=project["rooms"]
    if "assignments.json" in files:
        assignments=contents(src/"assignments.json")
        files["assignments.json"][1]=len(assignments)
        compare(assignments,rooms,"assignments.json","房间")
        for uid,use in assignments.items():
            if rooms[uid].get("use",use)!=use:
                raise ValueError(uid+" 用途冲突")
            rooms[uid]["use"]=use
    if rooms:
        data["log"].append(["项目数据",f"{len(rooms)} 个稳定编号，见 project.json"])
        room_review(src,out,project,data["history_dir"])
        if cfg.get("activity_preview") and not project.get("cad_review"):
            import survey_activity
            survey_activity.export(project,out,ROOT)
            data["log"].append(["用途与负荷试算","review/activity.html · 仅供核查，未写回模型"])
        for r in rooms.values():
            rec=r.get("review",{})
            r["effective_area_m2"]=rec.get("area_m2",r.get("area_m2"))
            r["effective_use"]=rec.get("space_type") or r.get("space_type") or r.get("use")
        fields="room_id name area_m2 floor space_type system schedule adjacent exposure".split()
        working_csv(src/"zones.csv",fields,([r["effective_use"] if k=="space_type" else
             r["effective_area_m2"] if k=="area_m2" else r.get(k) for k in fields] for r in rooms.values()))
        if "rooms.csv" in files and not project.get("list_only"):
            for row in design:
                row["area_m2"]=rooms[row["room_id"]]["effective_area_m2"]
            working_csv(src/"rooms.csv",list(design[0]),(row.values() for row in design))
        if "air.csv" in files:
            air_from_review(src,rooms,project)
        data["log"].append(["房间复核","确认值传入参数表、分区及适用的面积和新风计算"])
    elif any(k in files for k in ("decisions.xlsx","oa.csv","lpd.csv","rules.json")):
        raise ValueError("缺少与复核资料对应的房间清单或几何")
    if project.get("hb_source") and "walls.csv" not in files:
        edges=[[f"E{n}_{j}",uid,*v] for n,(uid,r) in enumerate(rooms.items()) for j,v in enumerate(r["walls"])]
        if edges:
            import math
            gross=math.fsum(math.hypot(e[4]-e[2],e[5]-e[3])*e[6] for e in edges)
            glass=math.fsum(e[-1] for e in edges)
            project["facade_totals"]=[gross,glass,glass/gross]
            if project.get("draft"):
                project.pop("facade_totals")
                data["log"].append(["草模外墙","仅核对候选开口，未确定立面尺寸" if "survey" in project or project.get("cad_openings") else "未推断开窗，不计算窗墙比"])
            else:
                data["log"].append(["全楼窗墙比",f"模型开口 {glass:.2f} m² / 毛外墙 {gross:.2f} m² = {glass/gross:.2%}"])
            save(model/"hb_walls.csv",facade.FACES,edges)
            if project.get("draft"):
                pass
            elif "north.txt" in files:
                save(src/"walls.csv",facade.FACES,edges)
            else:
                project["issues"].append(["外墙","有外墙及窗面积，缺 north.txt 确认真北，暂停分向窗墙比"])
    if project.get("candidate_segments") and not (src/"walls.csv").exists() and not project.get("hb_source"):
        project["issues"].append(["几何","需确认候选外墙、墙高、开口和真北"])
    if project["issues"]:
        data["log"].append(["待复核","未识别、缺项或边界冲突见 issues.csv"])
    if not files:
        raise ValueError("未发现支持的输入文件")
    return project


def merge_list(project,path):
    rows=unique(read_csv(path,["room_id","name"]),"room_id",path.name)
    rooms=project["rooms"]
    if rooms:
        compare(rooms,rows," / ".join(project.get("room_lists",[])) or "已有几何",path.name)
    project.setdefault("room_lists",[]).append(path.name)
    for uid,r in rows.items():
        rec=rooms.setdefault(uid,dict(room_id=uid,local_id=uid,sources=[]))
        for k,v in r.items():
            if v=="":
                continue
            if k in {"sources","review","confirmed","walls","polygon_m","holes_m","net_m2","model_area_m2","area_source"}:
                raise ValueError(path.name+" 不能覆盖几何或复核字段 "+k)
            if k=="area_m2":
                v=number(v,uid+" 面积",positive=True)
                if rec.get("area_source")=="轮廓暂用":
                    rec.pop(k,None)
                if k in rec and abs(float(rec[k])-v)<.001:
                    continue
                rec["area_source"]=path.name
            if rec.get(k) not in (None,"") and str(rec[k])!=str(v):
                if k=="adjacent" and set(rec[k].split("|"))==set(v.split("|")):
                    continue
                raise ValueError(f"{path.name} {uid} {k} 与已有记录冲突")
            rec[k]=v
        rec["sources"].append(path.name)


def air_from_review(src,rooms,project):
    """Explicit single-room design cases only. Never sum terminal flows into AHU intake."""
    import airloads
    rows=read_csv(src/"air.csv",airloads.INPUT[:-1])
    if "room_id" not in rows[0]:
        return
    for i,row in enumerate(rows,2):
        uid=row["room_id"]
        if not uid:
            continue
        if row.get("outdoor_m3_h"):
            raise ValueError(f"air.csv 第 {i} 行 room_id 与手填新风量冲突")
        if uid not in rooms:
            raise ValueError(f"air.csv 第 {i} 行未知房号 {uid}")
        rate=rooms[uid].get("review",{}).get("voz_l_s")
        if rate is None:
            project["issues"].append([uid,"air.csv 新风工况缺房间新风量，暂停该表计算"])
            (src/"air.csv").unlink()
            return
        row["outdoor_m3_h"]=rate*3.6
        project.setdefault("air_links",[]).append([row["case"],uid,rate,rate*3.6])
    working_csv(src/"air.csv",airloads.INPUT,([r.get(k) for k in airloads.INPUT] for r in rows))


def load_links(src,project,systems):
    rooms=project["rooms"]
    zones={}
    for uid,r in rooms.items():
        zid=r.get("zone_id") or uid
        zones.setdefault(zid,set()).add(uid)
    handles=project.get("zone_map",{})
    zone_names={str(v["zone"]) for v in handles.values()}
    if handles and len(zone_names)!=len(handles):
        raise ValueError("热区映射存在重名，请提供唯一全局编号")
    if handles and rooms:
        compare(zones,zone_names,"房间的热区","句柄映射")
        for token,handle in handles.items():
            for uid in zones[handle["zone"]]:
                if rooms[uid].get("floor") and rooms[uid]["floor"]!=handle["block"]:
                    raise ValueError(f"句柄 {token} {uid} 楼层冲突")
                rooms[uid]["zone_handle"]=token
    selected=dict(systems)
    previous=None
    for name in ("cooling.csv","heating.csv"):
        if not (src/name).exists():
            continue
        with (src/name).open(encoding="utf-8-sig",newline="") as f:
            header=next(csv.reader(f))[1:]
        ids=set(header)
        if len(ids)!=len(header):
            raise ValueError(name+" 重复 ID")
        if rooms:
            if ids==zones.keys():
                by_zone={}
                for zid,group in zones.items():
                    codes={systems.get(uid,"") for uid in group}
                    if len(codes)>1:
                        raise ValueError(f"热区 {zid} 跨空调系统，无法唯一匹配")
                    by_zone[zid]=codes.pop()
                if ids==rooms.keys():
                    conflicts=sorted(k for k in ids if by_zone[k]!=systems.get(k,""))
                    if conflicts:
                        raise ValueError(f"{name} 房间与热区编号存在歧义，系统归属不同 {conflicts}，请区分编号")
                selected=by_zone
            else:
                if ids!=rooms.keys():
                    sources=" / ".join(project.get("room_lists",[])) or "项目房间"
                    def delta(label,keys):
                        return f"{label} 缺 {sorted(keys-ids)}，多 {sorted(ids-keys)}"
                    detail=delta("按房间",rooms.keys())
                    if zones.keys()!=rooms.keys():
                        detail+="；"+delta("按热区",zones.keys())
                    raise ValueError(f"{name} 与 {sources} 编号冲突，{detail}")
        elif handles:
            compare(zone_names,ids,"热区映射",name)
        if previous is not None:
            compare(previous,ids,"cooling.csv",name)
        previous=ids
    return selected


def room_review(src,out,project,history_dir):
    from engine import Project, digest
    from exchange import read_edits, export

    rooms=project["rooms"]
    cfg=project["settings"]
    issues=project["issues"]
    ordered=[]
    for uid,r in sorted(rooms.items()):
        if not r.get("area_m2"):
            issues.append([uid,"缺面积，照明及新风待确认"])
            continue
        fields=["floor","system","schedule"]
        missing=[k for k in fields if not r.get(k)]
        if missing:
            issues.append([uid,"缺少 "+" / ".join(missing)])
        ordered.append(r.copy())
    if not ordered:
        if (src/"decisions.xlsx").exists():
            raise ValueError("无原始房间，不能套用复核表")
        return
    review_dir=out/"review"
    review_dir.mkdir(exist_ok=True)
    tables=ROOT/"lighting_oa"/"tables"
    lpd=src/"lpd.csv" if (src/"lpd.csv").exists() else tables/"lpd_90_1.csv"
    oa=src/"oa.csv" if (src/"oa.csv").exists() else tables/"oa_62_1.csv"
    if lpd.parent==tables or oa.parent==tables:
        issues.append(["参数","缺项目照明或新风参数表，保留缺值，不使用示例系数"])
    if "ez" not in cfg:
        issues.append(["新风","Ez 暂取 1，需核对送风效率"])
    memory=cfg.get("remember") is True
    engine=Project(history_dir,project["project"],str(cfg.get("version","local-v1")),
                   lpd,oa,number(cfg.get("ez",1),"Ez",positive=True),
                   src/"rules.json" if (src/"rules.json").exists() else None,memory)
    # Same project and drawing version must be present on the second pass.
    digest_inputs={k:hashlib.sha256((src/k).read_bytes()).hexdigest() for k in project["files"]
                   if (src/k).is_file() and k!="decisions.xlsx"}
    project["fingerprint"]=digest(digest_inputs)
    for r in ordered:
        r["source_version"]=project["fingerprint"]
    edits,learn={},set()
    if (src/"decisions.xlsx").exists():
        edits,learn=read_edits(engine,src/"decisions.xlsx",ordered)
    rows=engine.run(ordered,edits)
    native=[]
    for i,(r,result) in enumerate(zip(ordered,rows),1):
        uid=r["room_id"]
        rec=rooms[uid]
        rec["confirmed"]=edits.get(i,{})
        rec["review"]=result
        if not result["space_type"] and rec.get("use"):
            hint={"辦公":["Office - enclosed","Office - open plan"],"走廊":["Corridor"],
                  "會議":["Conference/meeting"],"機房":["Electrical/mechanical"],
                  "樓梯":["Stairwell"],"儲藏":["Storage"],"廁所":["Restroom"],
                  "大廳":["Lobby"],"接待":["Lobby"]}.get(rec["use"],[])
            result["candidates"]=" / ".join(c for c in hint if c in engine.light) or result["candidates"]
        if "cad_hint" in rec and not result["space_type"]:
            suggestions=[c for c in rec["cad_hint"]["templates"] if c in engine.light]
            if suggestions:
                result["candidates"]=" / ".join(suggestions)
        if result["review"]:
            issues.append([uid,result["review"]])
        if rec.get("area_source")=="轮廓暂用" and "area_m2" not in rec["confirmed"]:
            issues.append([uid,"按轮廓面积初核，待确认净面积"])
        if rec.get("net_m2") is not None:
            attrs=project["native"][rec["zone_id"]]["attrs"]
            def val(k):
                return None if attrs.get(k) in ("",None) else number(attrs[k],uid+k)
            density,per_person,per_area,lpd_db=map(val,("OccupancyValue","MinFreshAir",
                                               "MinFreshAirPerArea","FluorescentLightingValue"))
            area=rec["net_m2"]
            people=density*area if density is not None else None
            fresh=(people*per_person+area*per_area if None not in (people,per_person,per_area)
                   else None)
            power=(area*lpd_db if lpd_db is not None and attrs.get("FluorescentLightingOn")=="1"
                   and "Watts per m2" in attrs.get("FluorescentLightingUnits","") else None)
            native.append([uid,area,density,people,per_person,per_area,fresh,lpd_db,power,
                           attrs.get("OccupancySchedule"),attrs.get("FluorescentLightingSchedule")])
    export(engine,review_dir/"room_review.xlsx",Path(project["project"]),ordered,
           rows,edits,project["unmatched"])
    if native:
        save(review_dir/"native_inputs.csv",["ID","净面积 m²","人/m²","模板人数","L/s 人","L/s m²",
             "按两项相加估算 L/s","照明 W/m²","模板照明 W","人員作息","照明作息"],native)
        issues.append(["DB","模板值仅供对照，未当作设计人数、实装功率或系统进风量"])
    if memory and learn:
        project["_save_choices"]=(engine,ordered,rows,learn)


def single_floor(model,project,settings):
    """Extrude an explicitly approved indoor plan; do not infer height or window ratio."""
    from review import run_dxf
    from intake import honeybee
    rooms=project["rooms"]
    if (not project["settings"].get("gbxml") or set(settings)!={"height_m","wwr"}
        or not rooms or project.get("hb_source") or len({r["floor"] for r in rooms.values()})!=1
        or not all("polygon_m" in r for r in rooms.values())):
        raise ValueError("single_floor 需一层室内轮廓、gbxml、height_m 和 wwr，不能叠加 HBJSON")
    height=number(settings["height_m"],"层高",positive=True)
    wwr=number(settings["wwr"],"窗墙比",high=1)
    plan=model/"indoor.json"
    plan.write_text(json.dumps({"rooms":[dict(r,name=k) for k,r in rooms.items()]},
                    ensure_ascii=False),encoding="utf8")
    run_dxf("rooms_to_gbxml.py",plan,"--height",height,"--wwr",wwr,"--name","geometry",
            "--out",model,"--uses","generic","--outdoor","(?!)","--unconditioned","(?!)")
    hb=contents(model/"geometry.hbjson")
    for r in hb["rooms"]:
        r["story"]=rooms[r["display_name"]]["floor"]
    converted=unique(honeybee(hb),"name","单层导出")
    compare(rooms,converted,"室内轮廓","单层导出")
    for uid,r in converted.items():
        rooms[uid].update(hb_id=r["hb_id"],walls=r["walls"],windows=r["windows"],
                          wall_exposure="外区" if r["walls"] else "内区",height_m=height)
    project["hb_source"]="geometry.hbjson"
    project["issues"].append(["单层导出","按指定层高和窗墙比拉伸全部室内房间，通用占位模板和自动开窗需复核"])


def package_geometry(src,model,project):
    if not project["settings"].get("gbxml"):
        return
    if not project.get("hb_source"):
        project["issues"].append(["gbXML","缺含标高、墙体和开口的 HBJSON，未导出"])
        return
    from honeybee.model import Model
    from honeybee_openstudio.writer import model_to_gbxml
    from xml.etree import ElementTree as ET
    from review import run_dxf
    single="single_floor" in project["settings"]
    base=model if project["settings"].get("build_geometry") or single or project.get("draft") else src
    hb=Model.from_dict(contents(base/project["hb_source"]))
    hb.check_all()
    xml=(model/"geometry.xml").read_text(encoding="utf8") if single else model_to_gbxml(hb)
    root=ET.fromstring(xml)
    spaces=root.findall(".//{*}Space")
    ids={s.get("id") for s in spaces}
    # gbXML NCNames cannot start with a digit. The translator adds id_ for those.
    id_map={r.identifier:("id_" if r.identifier[0].isdigit() else "")+r.identifier+"_Space"
            for r in hb.rooms}
    expected=set(id_map.values())
    if len(expected)!=len(hb.rooms):
        raise ValueError("gbXML 空间编号转换后冲突")
    for r in project["rooms"].values():
        r["gbxml_id"]=id_map[r["hb_id"]]
    extra=ids-expected
    if len(ids)!=len(spaces):
        raise ValueError("gbXML 空间 ID 重复")
    if extra=={"Detached_Shades"}:
        linked=[s for s in root.findall(".//{*}Surface") if any(
            a.get("spaceIdRef")=="Detached_Shades" for a in s.findall("{*}AdjacentSpaceId"))]
        if not linked or any(s.get("surfaceType")!="Shade" for s in linked):
            raise ValueError("遮阳容器关联到了非遮阳表面")
        ids.remove("Detached_Shades")
    compare(ids,expected,"gbXML","HBJSON")
    count=len(hb.apertures)+len(hb.doors)
    if "survey" in project or project.get("cad_openings"):
        import partitions
        rows=project["survey"]["openings"] if "survey" in project else project["cad_openings"]
        xml,count=partitions.check_openings(root,xml,rows,id_map,count)
    if len(ids)!=len(project["rooms"]) or len(root.findall(".//{*}Opening"))!=count:
        raise ValueError("gbXML 空间或开口数量不符")
    path=model/"geometry.xml"
    path.write_text(xml,encoding="utf8")
    run_dxf("check_gbxml.py",path)
    project["export"]=dict(spaces=len(ids),openings=count,
                           shades=len(hb.shades),extra=sorted(extra),file="model/geometry.xml",
                           scope=("已核对内外墙开口，双面内门计一次，垂直尺寸为假设" if "survey" in project or project.get("cad_openings") else
                                  "仅为无开窗草模，层高为假设值，未写回原生模型" if project.get("draft") else
                                  "几何和原有开口。复核参数另存，未写回原生模型"))


def finish(src,out,data,history_dir):
    project=data["project"]
    rooms=project["rooms"]
    if project.get("cad_review"):
        from cad_exchange import export
        export(project,out)
        data["log"].append(["逐室建模","rooms.html · 闭合边界、用途线索与编号映射"])
    pending=project.pop("_save_choices",None)
    issues=project["issues"]
    files=project["files"]
    if rooms:
        fields=["space_type","oa_type","area_m2","people","allowance_w","installed_w","voz_l_s"]
        save(out/"parameters.csv",["room_id","zone_id","hb_id","gbxml_id","floor","use","group","wall_exposure","suggestion","system","schedule",*fields],
             ([uid,r.get("zone_id"),r.get("hb_id"),r.get("gbxml_id"),r.get("floor"),r.get("use"),r.get("group"),r.get("wall_exposure"),
               r.get("suggestion"),r.get("system"),r.get("schedule"),
               *[r.get("review",{}).get(k) for k in fields]] for uid,r in rooms.items()))
    if project.get("export"):
        data["log"].append(["gbXML",project["export"]["scope"]])
    for file,entry in files.items():
        if entry[4]=="完成" and entry[3]!="project.json" and not (out/entry[3]).is_file():
            entry[4:]=["已跳过","未进入对应阶段，核对关联输入"]
            issues.append([file,entry[-1]])
    if not any(v[4]=="完成" for v in files.values()):
        raise ValueError("未发现支持的输入文件。"+str(issues))
    coverage=[]
    for title,path,needs in [
        ("通用 CAD 房间复核","rooms.html","cad_package 与普通 CAD"),
        ("GEM 离线校验","model/geometry.gem","有效草模与 honeybee-iesve"),
        ("逐室用途及负荷试算","review/activity.html","activity_preview 及测绘房间"),
        ("热区建议","model/zones.csv","房间或几何"),("照明与新风复核","review/room_review.xlsx","面积、照明及新风参数"),
        ("原生参数对照","review/native_inputs.csv","逐区回读"),("墙厚核对","model/boundary_rooms.csv","dsbXML、HBJSON 和逐区回读"),
        ("围护结构","model/u_values.csv","layers.csv 或构造及材料库"),("分向窗墙比","model/wwr.csv","外墙、开口及真北"),
        ("新风工况","model/fresh_air.csv","air.csv 和工况风量"),("时刻表","model/schedule.csv","profiles.csv 和 year.txt"),
        ("gbXML","model/geometry.xml","开启导出和完整几何"),("结果表","review/建筑能耗复核.xlsx","已有逐时数据或设计表"),
        ("冷热峰值","loads/peaks.csv","已有逐时冷热表")]:
        ready=(out/path).is_file()
        coverage.append([title,"已输出" if ready else "未提供或已跳过",path if ready else needs])
    project["coverage"]=coverage
    save(out/"coverage.csv",["模块","状态","输出或所需条件"],coverage)
    project["status"]="待复核" if issues else "完成"
    save(out/"issues.csv",["来源或编号","复核事项"],issues)
    save(out/"manifest.csv",HEAD,([key,*v] for key,v in files.items()))
    data["scope"]=project["status"]+" · "+data["scope"]
    data["log"].append(["输入清单",f"{len(files)} 份输入，{len(issues)} 个复核项。未执行模拟"])
    project["stages"]=data["log"]
    (out/"project.json").write_text(json.dumps(project,indent=1,ensure_ascii=False,allow_nan=False),encoding="utf8")

    if pending:
        engine,ordered,rows,learn=pending
        history_dir.mkdir(exist_ok=True)
        engine.save_choices(ordered,rows,learn)