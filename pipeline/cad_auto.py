"""Evidence-based plan intake. No drawing names, supplier presets or coordinates."""
from collections import defaultdict
import json
import math
import os
from pathlib import Path
import re
from cad_detail_layers import FURNITURE_DETAIL, DIMENSION_DETAIL
import subprocess
import sys
from unicodedata import normalize

import revisions
from prep_io import number, save


def clean(value):
    text=normalize("NFKC", value.replace(r"\U+00B2","²")).strip()
    return " ".join(text.split())


def level(layer):
    match=re.search(r"(?:^|[-_ ])(?:F|L|LEVEL)[-_ ]?(\d{1,3})(?:$|[-_ ])|(\d{1,3})(?:階|层|層|F\b)",layer.upper())
    return f'F{int(match[1] or match[2]):02}' if match else ""


def role(layer):
    name=re.sub(r"^\d+\s*[.)：:]\s*","",clean(layer).upper())
    # Discipline numbers sometimes abut the architectural layer name.
    name=re.sub(r"^\d+(?=(?:WALLS?|WAENDE|WÄNDE|WAND|MUROS?|MURS?|PAREDES?)(?:$|[-_ ]))","",name)
    if re.match(r"^(M|P|E|Q)[-_]",name):
        return ""
    if re.search(FURNITURE_DETAIL, name) or re.search(DIMENSION_DETAIL, name):
        return ""
    if re.search(r"DIM|PATT|HATCH|FURN|GRID|TITLE|尺寸|家具|寸法|ハッチ|SCHRAFFUR",name):
        return ""
    if re.search(r"部屋名|房间名|房間名|室名|ROOM.?NAME|IDENT|IDEN|(?:^|[-_ ])(?:ANNO|TEXT|NOTE|LABEL|TAG|TEXTOS?|ARNAME)(?:$|[-_ ])|名称|名稱",name):
        return "label"
    if re.search(r"間取り|房间|房間|空间|空間|面積|面积|(?:^|[-_ ])(?:ROOMS?|AREAS?|SPACES?|RM|ZONES?)(?:$|[-_ ])",name):
        return "space"
    if re.search(r"(?:^|[-_ ])(?:WALLS?|ARWALL|MUROS?|CUTLINE|PARTITIONS?|MURS?|WAND|WÄNDE|WAENDE|PAREDES?|STENI|MUREN)(?:$|[-_ ])|墙|牆|壁",name):
        return "wall"
    if re.search(r"OPENING|GLAZ|HEADER|WINDOW|FENSTER|JANELA|(?:^|[-_ ])RAMEN(?:$|[-_ ])|(?:^|[-_ ])WIND(?:$|[-_ ])|VENTANAS?|门窗|門窗|建具|窗",name):
        return "bridge"
    if re.search(r"DOOR|PUERTA|(?:^|[-_ ])(?:PORTAS?|DEUREN|TÜREN|TUEREN)(?:$|[-_ ])|门|門",name):
        return "door"
    return ""


def annotation(t):
    m=re.fullmatch(r"(?:[SA]\s*[:=]\s*)?(\d+(?:[.,]\d+)?)\s*(M\^?2|SF|FT2|SQ\.?\s*FT|畳|帖|平米)",clean(t).upper())
    if not m:
        return None
    v=float(m[1].replace(",","."))
    if m[2] in ("畳","帖"):
        return ("mat",v)
    return ("m2",v*(.09290304 if 'F' in m[2] else 1))


def read(path,config,dest,notes):
    import ezdxf
    if path.suffix.lower()==".dwg":
        exe=os.environ.get("DBMCP_DWG2DXF")
        if not exe or not Path(exe).is_absolute() or not Path(exe).is_file():
            raise ValueError("DWG 需要已配置的本机 DBMCP_DWG2DXF，或先转成 DXF")
        converted=dest/"converted.dxf"
        try:
            run=subprocess.run([exe,"-o",converted,path.resolve()],cwd=dest,capture_output=True,timeout=90,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired as exc:
            raise ValueError("DWG 转换超时，需先离线另存 DXF") from exc
        if run.returncode or not converted.is_file():
            raise ValueError("DWG 转换失败，请核对版本或另存 DXF")
        if run.stderr.strip():
            notes.append("DWG 转换器有诊断信息，需核对是否漏读")
            (dest/"conversion.txt").write_bytes(run.stderr)
        path=converted
    doc=ezdxf.readfile(path,encoding=config.get("encoding"))
    if not config.get("encoding") and doc.dxfversion<"AC1021":
        layers=[x.dxf.name for x in doc.layers]
        if not any(map(role,layers)) and any(not t.isascii() for t in layers):
            trials=[]
            for encoding in ("cp932","gbk","big5"):
                try:
                    alternative=ezdxf.readfile(path,encoding=encoding)
                    hits={role(e.dxf.name) for e in alternative.layers}-{""}
                    trials.append((len(hits),alternative))
                except (UnicodeError,ValueError):
                    continue
            trials.sort(key=lambda x:-x[0])
            if trials and trials[0][0]>=2 and (len(trials)==1 or trials[0][0]>trials[1][0]):
                doc=trials[0][1]
                notes.append(f"图层语义推断编码 {doc.encoding}，需核对文字")
    return path,doc


def choose_scale(units,config,polys,notes):
    from dxf_fixtures import UNITS
    if "scale" in config:
        return number(config["scale"],"dxf.scale",positive=True),"manual"
    default=UNITS.get(units)
    samples=[(poly.area,a[0]) for _,_,poly,_,a in polys if len(a)==1 and a[0][1]>0]
    # Tatami is regional. Use only a broad magnitude check, never a fixed conversion.
    def agrees(scale):
        return sum((1.1<=area*scale**2/v<=2.2 if unit=="mat" else
                    abs(area*scale**2-v)<=max(.025,.025*v)) for area,(unit,v) in samples)
    if len(samples)>=3:
        possible=[k for k in (.001,.01,.0254,.3048,1) if agrees(k)>=.8*len(samples)]
        if len(possible)==1:
            value=possible[0]
            if default!=value:
                notes.append(f"单位冲突或缺失，{agrees(value)}/{len(samples)} 项面积标注支持 {value:g} m/单位，仅作草模")
            return value,"annotations" if value!=default else "header+annotations"
        if default and agrees(default)<len(samples)/2:
            raise ValueError("图面面积与单位不符，请核对已知尺寸并明确 dxf.scale")
    if not default:
        raise ValueError("无可靠单位依据，请核对已知尺寸并明确 dxf.scale（米/单位）")
    return default,"header"


def polygons(doc,roles,notes,unclosed=None,levels=None):
    from shapely.geometry import Polygon,Point
    labels=defaultdict(list)
    shapes=[]
    pending=[]
    for e in doc.modelspace():
        layer=e.dxf.layer
        kind=roles.get(layer)
        floor=levels[layer] if levels is not None else level(layer)
        if kind in ("space","label") and e.dxftype() in ("TEXT","MTEXT"):
            text=clean(e.plain_text())
            if text:
                labels[floor].append((text,Point(*tuple(e.dxf.insert)[:2])))
        if kind!="space" or e.dxftype() not in ("LWPOLYLINE","POLYLINE"):
            continue
        if e.dxftype()=="LWPOLYLINE":
            closed=e.closed
            coords=[tuple(p) for p in e.get_points("xy")]
            arc=e.has_arc
        else:
            closed=e.is_closed
            coords=[tuple(v.dxf.location)[:2] for v in e.vertices]
            arc=any(v.dxf.get("bulge",0) for v in e.vertices)
        if not closed and len(coords)>=2 and coords[0]!=coords[-1]:
            pending.append((floor,layer,e.dxf.handle,coords))
            continue
        if len(coords)<3:
            continue
        if arc or tuple(e.dxf.extrusion)!=(0,0,1):
            raise ValueError(f"{layer} 含曲边或倾斜轮廓，请另存平面直线边界")
        g=Polygon(coords)
        if not g.is_valid or g.is_empty:
            raise ValueError(f"{layer} 闭合轮廓无效，实体 {e.dxf.handle}")
        shapes.append((floor,e.dxf.handle,g))
    rows=[]
    if unclosed is not None:
        # Read all labels first. The envelope is a search box only, never a room.
        for floor,layer,handle,coords in pending:
            xs,ys=zip(*coords)
            bounds=min(xs),min(ys),max(xs),max(ys)
            hints=list(dict.fromkeys(t for t,p in labels[floor]
                        if bounds[0]<=p.x<=bounds[2] and bounds[1]<=p.y<=bounds[3]))
            unclosed.append(dict(floor=floor,layer=layer,handle=handle,
                                 gap=math.dist(coords[0],coords[-1]),hints=hints))
    for floor,handle,g in shapes:
        strings=[s for s,p in labels[floor] if g.contains(p)]
        names=list(dict.fromkeys(t for t in strings if not annotation(t)))
        areas=[annotation(t) for t in strings if annotation(t)]
        rows.append((floor,handle,g,names,areas))
    return rows


def boundary_rooms(rows,scale,notes,omitted):
    from shapely.affinity import scale as resize
    from shapely.ops import unary_union
    from shapely import set_precision
    from shapely.geometry import Polygon
    floors=defaultdict(list)
    for f,tag,g,names,areas in rows:
        p=resize(g,xfact=scale,yfact=scale,origin=(0,0))
        floors[f].append((tag,p,names,areas))
    rooms=[]
    for f,items in sorted(floors.items()):
        indoor=[]
        for tag,p,names,areas in items:
            reason=None
            label=" / ".join(names)
            if re.search(r"吹抜|中空|挑空|VOID|OPEN TO BELOW|バルコニー|ポーチ|露台|阳台|陽台|BALCONY|PORCH|TERRACE",label,re.I):
                reason="挑空或室外，核对其他同区标注"
            elif not names and not areas and any(t[2] for t in items):
                contacts=sum(q.boundary.intersection(p.boundary).length>.15 for _,q,l,_ in items if l and q!=p)
                if contacts<2:
                    reason="无标签且缺少室内相邻证据"
            if reason:
                omitted.append([f,tag,label,round(p.area,4),reason])
                continue
            indoor.append((tag,p,names,areas))
        if not indoor:
            raise ValueError(f"{f} 未找到可核对的室内轮廓")
        ps=[x[1] for x in indoor]
        if math.fsum(g.area for g in ps)-unary_union(ps).area>1e-5:
            raise ValueError(f"{f} 同层房间轮廓相互重叠，请核对套图或楼层编号")
        # Pair narrow gaps only on axis-aligned plans. Keep source polygons separately.
        align={}
        if all(all(x==u or y==v for (x,y),(u,v) in zip(p.exterior.coords,list(p.exterior.coords)[1:])) for p in ps):
            for axis in (0,1):
                coords=sorted({round(xy[axis],6) for p in ps for xy in p.exterior.coords})
                for i,(a,b) in enumerate(zip(coords,coords[1:])):
                    if not .055<=b-a<=.25 or (i and a-coords[i-1]<.26) or (i+2<len(coords) and coords[i+2]-b<.26):
                        continue
                    pairs=[]
                    for j,g in enumerate(ps):
                        pts=list(g.exterior.coords)
                        pairs.extend((j,x[axis],sorted([x[1-axis],y[1-axis]])) for x,y in zip(pts,pts[1:])
                                     if x[axis]==y[axis] and round(x[axis],6) in (a,b))
                    for j,x,r in pairs:
                        for k,y,s in pairs:
                            if j!=k and x<y and min(r[1],s[1])-max(r[0],s[0])>.45 and ps[j].distance(ps[k])>=b-a-1e-6:
                                align[axis,j,round(x,6)]=align[axis,k,round(y,6)]=(a+b)/2
        if align:
            notes.append(f"{f} 正交平面按窄缝中线配对，需确认墙厚和真实间隙")
        for i,(tag,g,names,areas) in enumerate(indoor):
            points=[tuple(align.get((k,i,round(v,6)),v) for k,v in enumerate(pt)) for pt in list(g.exterior.coords)[:-1]]
            model=set_precision(Polygon(points),.00001)
            if model.is_empty or model.geom_type!="Polygon" or not model.is_valid or not model.buffer(.0001).covers(g):
                raise ValueError(f"{tag} 墙缝配对后几何无效")
            name=" / ".join(names) or "Room_"+tag
            vals=[v for unit,v in areas if unit=="m2"]
            rooms.append(dict(room_id="H"+tag,floor=f,name=name,labels=names,polygon_m=list(model.exterior.coords)[:-1],
                              area_m2=round(g.area,5),source_polygon_m=list(g.exterior.coords)[:-1],cad_area_labels=vals))
    return rooms


def load(path,dest,project,config):
    if not set(config)<={"layer_roles","layer_floors","wall","bridge","label","scale","encoding","close","min_area","wall_max","simplify_m"}:
        raise ValueError("请核对 dxf 配置中的未知选项")
    sys.path.insert(0,str(revisions.DXF))
    notes=[]
    omitted=[]
    drawing=dest/"drawing"
    drawing.mkdir(exist_ok=True)
    source,doc=read(path,config,drawing,notes)
    import cad_proxy_check
    proxy = cad_proxy_check.inspect(doc)
    if proxy['state'] != 'no_wall_proxy_detected':
        message = cad_proxy_check.guidance(proxy)
        if proxy['blocked'] and not any(config.get(k) for k in ('wall','layer_roles')):
            raise cad_proxy_check.MissingWallGeometry(message)
        notes.append(message)
    if not config:
        texts=[clean(e.plain_text()).lower() for e in doc.modelspace()
               if e.dxftype() in ("TEXT","MTEXT")]
        if texts.count("match point")>=2:
            import survey
            return survey.takeoff(doc,dest,project)
    roles={}
    from cad_layers import category_map, wall_rooms, discover, names_on_mixed_layer, mixed_rooms, label_layers
    from cad_text import parts
    discover(doc,roles,notes)
    levels=category_map(doc,config,roles,notes)
    layers=defaultdict(list)
    for layer,key in roles.items():
        if key:
            layers[key].append(layer)
    unclosed=[]
    rows=polygons(doc,roles,notes,unclosed,levels) if not set(config)&{"wall","bridge","label"} else []
    proof = None
    try:
        scale,basis=choose_scale(doc.units,config,rows,notes)
    except ValueError:
        if unclosed or "scale" in config:
            raise
        from cad_net_check import inspect, OPEN_SPACE
        from dxf_fixtures import UNITS
        scale = UNITS.get(doc.units)
        proof = inspect(doc,roles,rows,scale)
        if not proof:
            raise
        basis = "header+centreline+net"
        proof["excluded"] = [tag for _,tag,_,names,_ in rows if OPEN_SPACE.search(names[0])]
        for f,tag,g,names,_ in rows:
            if tag in proof["excluded"]:
                omitted.append([f,tag,names[0],round(g.area*scale**2,4),"開放車棚待核，不計入室內"])
        rows = [row for row in rows if row[1] not in proof["excluded"]]
        if len(rows)<2:
            raise
        (drawing/"centreline_check.json").write_text(json.dumps(proof,ensure_ascii=False,indent=1),"utf8")
        notes.append("牆中線成環與逐室淨面積核對通過。草模採中線面積，虛擬邊界待核，不作實體牆依據。")
    direct=len(rows)>=2 or (len(rows)==1 and (len(rows[0][3])==1 or not layers["wall"]))
    if direct and len(rows)>1 and any(len(r[3])>4 for r in rows):
        raise ValueError("房间层单一轮廓包含过多名称，可能为楼层外框，请核对")
    if direct:
        represented={f for f,*_ in rows}
        if len(represented)>1 and "" in represented:
            raise ValueError("部分房间缺少楼层，请指定 layer_floors")
        missing={levels[v] for v in layers["wall"] if levels[v]}-represented
        if missing:
            raise ValueError("房间轮廓未覆盖墙线楼层 "+str(sorted(missing)))
        rooms=boundary_rooms(rows,scale,notes,omitted)
        obj={"rooms":rooms,"scale":scale}
        notes.append("采用房间层闭合线，净面积、墙中线及图块归属需复核")
        if not any(r["labels"] for r in rooms):
            notes.append("仅识别无标注轮廓，无法确认是否覆盖整层")
        from block_hints import rules, assign
        from shapely.geometry import Polygon
        mappings=rules(revisions.DXF/"block_rules.json")
        for f in {r["floor"] for r in rooms}:
            group=[r for r in rooms if r["floor"]==f]
            hints=[]
            for e in doc.modelspace().query("INSERT"):
                if levels[e.dxf.layer]!=f:
                    continue
                match=next(((kind,w) for pattern,kind,w in mappings if pattern.search(e.dxf.name)),None)
                if match:
                    hints.append(dict(kind=match[0],watts=match[1],block=e.dxf.name,layer=e.dxf.layer,
                                      x_m=e.dxf.insert.x*scale,y_m=e.dxf.insert.y*scale))
            obj.setdefault("unassigned_blocks",[]).extend(assign(hints,[Polygon(r["source_polygon_m"]) for r in group],group,1))
    else:
        settings=dict(config,scale=scale)
        if not set(config)&{"label","layer_roles"}:
            label_layers(doc,roles,layers,levels,notes)
        mixed=None
        if not set(config)&{"wall","bridge","label","layer_roles","layer_floors"}:
            mixed=names_on_mixed_layer(doc,roles)
            if not layers["wall"] and not mixed:
                raise ValueError("未找到可分辨的牆線圖層，請核對用途與比例。圖層 "+", ".join(list(roles)[:12]))
            for name in layers["space"]:
                if any(e.dxf.layer==name and e.dxftype() in ("TEXT","MTEXT") for e in doc.modelspace()):
                    layers["label"].append(name)
        if layers["wall"] and not set(config)&{"wall","bridge","label"}:
            settings["exact_layers"]={k:layers[k][:] for k in ("wall","bridge","label")}
            if not any(re.search("HEADER|OPENING",v,re.I) for v in layers["bridge"]):
                settings["exact_layers"]["bridge"].extend(layers["door"])
        for key in ("wall","bridge","label"):
            values=list(layers[key])
            if key=="bridge" and not any(re.search("HEADER|OPENING",v,re.I) for v in values):
                values.extend(layers["door"])
            if values and not any("," in v for v in values):
                settings.setdefault(key,",".join(values))
        settings["manual_keys"]=list(config)
        if "layer_roles" in config and not layers["wall"] and "wall" not in config:
            raise ValueError("未识别墙线，请核对 layer_roles")
        titles=[clean(e.plain_text()) for e in doc.modelspace() if e.dxftype() in ("TEXT","MTEXT") and
                re.fullmatch(r"(?:GROUND|FIRST|SECOND|THIRD|BASEMENT|[0-9]+(?:ST|ND|RD|TH)?) FLOOR",clean(e.plain_text()),re.I)]
        if len(set(titles))>1:
            raise ValueError("同图多张平面，请分开并对齐楼层后再建模 "+str(titles))
        if mixed:
            obj=mixed_rooms(source,drawing,settings,mixed,notes)
            layers["wall"].append(mixed)
            layers["label"].append(mixed)
        else:
            obj=wall_rooms(source,drawing,settings,layers,levels,notes)
        rooms=obj["rooms"]
        for i,r in enumerate(rooms,1):
            original=r["labels"]
            raw=[clean(t) for label in original for t in parts(label)]
            if original!=raw:
                r["cad_raw_labels"]=original
            r["labels"]=[s for s in raw if not re.fullmatch(r"(?:[DW]-\d{2,4}|[±+]\d+[.,]\d+)",s,re.I)]
            if not r["labels"]:
                r["name"]="Room_"+str(i)
            r["cad_area_labels"]=[annotation(t)[1] for t in r["labels"] if annotation(t) and annotation(t)[0]=="m2"]
            r["labels"]=list(dict.fromkeys(t for t in r["labels"] if not annotation(t)))
            if r["labels"]:
                r["name"]=" / ".join(r["labels"])
            elif r["cad_area_labels"]:
                r["name"]="Room_"+str(i)
        notes.append("散线墙围合，核对门窗封口、合并空间和未闭合区域")
    if proof:
        verified = {"H"+r["handle"]:r for r in proof["rooms"]}
        for room in rooms:
            room["net_area_m2"] = verified[room["room_id"]]["net_m2"]
    if not direct and "label" not in config:
        found={clean(t) for r in rooms for t in r["labels"]}
        for e in doc.modelspace():
            if e.dxftype() not in ("TEXT","MTEXT") or roles.get(e.dxf.layer)!="label":
                continue
            for t in parts(e.plain_text()):
                if not annotation(t) and t not in found and len(t)<45 and not t.replace(".","").isdigit():
                    notes.append("未匹配文字 "+t)
        if len([s for s in notes if s.startswith("未匹配文字 ")])>=2:
            notes.insert(0,"部分文字未落入房間，可能漏間，禁止把合計當整層面積。")
    for r in rooms:
        if len(r["labels"])!=1:
            notes.append(r["name"]+" 需核对房名或开放式分区")
        values=r["cad_area_labels"]
        if values and abs(sum(values)-r.get("net_area_m2",r["area_m2"]))>max(.03,sum(values)*.02):
            notes.append(f'{r["name"]} 标注合计 {sum(values):.2f} ㎡，图形 {r["area_m2"]:.2f} ㎡，需核对口径')
    omitted=[[*row,"",""] for row in omitted]
    for item in unclosed:
        label=" / ".join(item["hints"])
        gap=item["gap_mm"]=item.pop("gap")*scale*1000
        reason=item["reason"]="房间轮廓未闭合"
        omitted.append([item["floor"],item["handle"],label,"",reason,item["layer"],gap])
        notes.append(f'面积不完整 · {item["floor"] or "楼层未知"} · {item["layer"]} · 图元 {item["handle"]} · '
                     f'{reason} · 端点间隙 {gap:.6g} mm · 范围内文字待核 {label or "无"}')
    if omitted:
        notes.append(f"共 {len(omitted)} 个轮廓未计入，请核对 model/excluded.csv")
    save(dest/"excluded.csv",["楼层","图元","标签","面积 m²","排除原因","图层","端点间隙 mm"],omitted)
    save(dest/"cad_check.csv",["楼层","房名","围合 m²","图面标注 m²","实体"],
         ([r.get("floor"),r["name"],r["area_m2"],sum(r["cad_area_labels"]) or "",r.get("room_id")] for r in rooms))
    if project.get("settings",{}).get("cad_package") or project.get("settings",{}).get("activity_preview"):
        from cad_openings import symbols
        floors={r.get("floor") or "F01" for r in rooms}
        project["cad_openings"]=symbols(doc.modelspace(),roles,levels,scale,
                                        next(iter(floors)) if len(floors)==1 else "")
        if proof:
            from cad_net_check import constrain_openings
            constrain_openings(proof,project["cad_openings"])
    project["cad"]=dict(method="closed" if direct else obj.get("reconstruction", "walls"),scale=scale,units=doc.units,
                        basis=basis,encoding=doc.encoding,layers=dict(layers),layer_floors=levels,omitted=len(omitted),unclosed=unclosed,notes=notes)
    project["issues"].extend([path.name,n] for n in notes)
    (drawing/"rooms.json").write_text(json.dumps(obj,ensure_ascii=False,indent=1),encoding="utf8")
    return obj


def draft(project,model,height):
    """Optional uniform extrusion for geometry review only. Keep 2D data if rejected."""
    from intake import honeybee, unique, compare
    from shapely.geometry import Polygon
    import tempfile
    if "survey" in project:
        import survey
        return survey.export(project,model,height)
    if project.get("cad", {}).get("method") == "net_faces":
        project["issues"].append(["CAD", "僅有牆面淨輪廓，須核對共牆和門窗後再生成熱區草模"])
        return
    floors=defaultdict(list)
    lookup={}
    for i,(uid,r) in enumerate(project["rooms"].items(),1):
        if r.get("holes_m"):
            project["issues"].append([uid,"单室含内洞，停止草模，保留二维轮廓"])
            return
        key=f"CAD_{i:04}"
        lookup[key]=uid
        floors[r["floor"] or "F01"].append(dict(name=key,polygon=r["polygon_m"],source=uid))
    if len(floors)>1 and sorted(floors)!=[f"F{i+1:02}" for i in range(len(floors))]:
        project["issues"].append(["CAD","楼层不连续或标高不明，暂停叠层"])
        return
    portable=project["settings"].get("activity_preview",False) or project["settings"].get("cad_package",False)
    if len(floors)>1:
        from shapely.ops import unary_union
        outlines=[unary_union([Polygon(r["polygon"]) for r in floors[k]]) for k in sorted(floors)]
        if any(a.intersection(b).area < .01 for a,b in zip(outlines,outlines[1:])):
            project["issues"].append(["CAD","相邻楼层无重叠，请对齐坐标后再叠层"])
            return
    plan=dict(name="CAD_Draft",unfenestrated_draft=True,geometry_only=portable,floors=[
        dict(label=f,level=i*height,height=height,rooms=group)
        for i,(f,group) in enumerate(sorted(floors.items()))])
    path=model/"draft_input.json"
    path.write_text(json.dumps(plan,ensure_ascii=False),encoding="utf8")
    with tempfile.TemporaryDirectory(dir=model) as tmp:
        output=Path(tmp)/"draft"
        proc=subprocess.run([sys.executable if portable else os.environ.get("DBMCP_MODELER_PYTHON") or sys.executable,
            Path(__file__).resolve().parents[1]/"cad_zones.py",path,output],capture_output=True,
            encoding="utf8",errors="replace")
        if proc.returncode:
            project["issues"].append(["草模","三维校验失败，保留二维，详见 model/draft_error.txt"])
            (model/"draft_error.txt").write_text(proc.stderr[-2500:],encoding="utf8")
            return
        if portable and project.get("cad_openings"):
            import cad_openings
            cad_openings.apply(project, output/"geometry.json")
        hb=json.loads((output/"geometry.json").read_text(encoding="utf8"))
        mapped=unique(honeybee(hb),"name","HBJSON")
        compare(mapped,lookup,"HBJSON","CAD")
        for key,r in mapped.items():
            item=project["rooms"][lookup[key]]
            unmatched=Polygon(r["polygon"],r["holes_m"]).symmetric_difference(Polygon(item["polygon_m"])).area
            if unmatched>.002:
                project["issues"].append([key,f"三维轮廓不符 {unmatched:.5f} ㎡，只保留二维"])
                return
        for key,r in mapped.items():
            item=project["rooms"][lookup[key]]
            item.update(hb_id=r["hb_id"],walls=r["walls"],height_m=height,level_m=next(f["level"] for f in plan["floors"] if f["label"]==r["block"]),
                        wall_exposure="外区" if r["walls"] else "内区")
        output.rename(model/"draft")
    project["hb_source"]="draft/geometry.json"
    project["draft"]=dict(height_m=height,floors=len(floors),mapping=lookup)
    project["issues"].append(["草模",f"层高假定 {height} m，仅几何核对，未配置设备，未写入正式模型"])