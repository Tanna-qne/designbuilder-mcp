"""Layer assignment and per-floor extraction for drawings without survey marks."""
from collections import defaultdict
import json
import re


def category_map(doc, config, roles, notes):
    """Use explicit layer aliases first. Infer closed rooms only with independent text evidence."""
    from shapely.geometry import Point, Polygon
    from shapely.ops import unary_union
    from cad_auto import clean, annotation, level

    aliases = config.get("layer_roles", {})
    floors = config.get("layer_floors", {})
    if not isinstance(aliases, dict) or not isinstance(floors, dict):
        raise ValueError("layer_roles / layer_floors 需要图层名映射")
    for layer, kind in aliases.items():
        if layer not in roles or kind not in ("space", "wall", "bridge", "door", "label", "ignore"):
            raise ValueError("未知图层或类型 "+layer)
        roles[layer] = "" if kind == "ignore" else kind
    for layer, f in floors.items():
        if layer not in roles or not isinstance(f,str) or not re.fullmatch(r"F[0-9]{2,3}", f):
            raise ValueError("层号需要 F01 等格式，核对图层 "+layer)
    levels = {layer: floors.get(layer,level(layer)) for layer in roles}
    if any(config.get(k) for k in ("wall","bridge","label")) or "space" in roles.values():
        return levels
    # No bare rectangles or furniture-only layers. Require at least two distinct
    # named non-overlapping regions and agreement with the same annotation layer.
    shapes, labels = defaultdict(list), defaultdict(list)
    for e in doc.modelspace():
        layer = e.dxf.layer
        kind = roles[layer]
        if layer in aliases and not kind:
            continue
        if not kind and re.search(r"DIM|HATCH|FURN|GRID|TITLE|PATT|家具|尺寸|軸網|轴网",layer,re.I):
            continue
        if e.dxftype() in ("TEXT","MTEXT") and kind in ("","label"):
            s = clean(e.plain_text())
            if s and len(s)<=48 and not annotation(s) and any(c.isalpha() for c in s):
                labels[layer].append((s,Point(*tuple(e.dxf.insert)[:2])))
        elif not kind and e.dxftype()=="LWPOLYLINE" and e.closed and not e.has_arc and len(e)>=3:
            g = Polygon(e.get_points("xy"))
            if g.is_valid and g.area>0:
                shapes[layer].append(g)
    matches=defaultdict(list)
    for layer, polys in shapes.items():
        if not 2<=len(polys)<=2000:
            continue
        if unary_union(polys).area < sum(p.area for p in polys)*.999999:
            continue
        for text, points in labels.items():
            if levels[layer]!=levels[text]:
                continue
            hits=[{s for s,pt in points if p.contains(pt)} for p in polys]
            if sum(len(h)==1 for h in hits)>=.8*len(polys) and len(set().union(*hits))>=2:
                matches[levels[layer]].append((layer,text))
    for f, pairs in matches.items():
        if len(pairs)>1:
            raise ValueError("多组疑似房间图层，请指定 dxf.layer_roles "+str(pairs))
        layer,text=pairs[0]
        roles[text]="label"
        roles[layer]="space"
        notes.append(f"按多间独立闭合线及室内文字推断 {layer} / {text}，需复核")
    return levels


def discover(doc, roles, notes):
    """Read only layers actually referenced through INSERTs, including layer 0 inheritance."""
    from cad_auto import role
    visited=set()
    def scan(items,parent,depth):
        for e in items:
            layer=parent if e.dxf.layer=="0" else e.dxf.layer
            if layer not in roles:
                roles[layer]=role(layer)
            if e.dxftype()!="INSERT" or depth>=12:
                continue
            key=(e.dxf.name,layer)
            if key in visited:
                continue
            visited.add(key)
            block=e.block()
            if block is not None:
                scan(block,layer,depth+1)
    scan(doc.modelspace(),"0",0)
    if len(doc.modelspace())==1 and visited:
        notes.append("整張圖位於圖塊內，按插入變換展開牆線。")


def label_layers(doc,roles,layers,levels,notes):
    """Require independent room-name evidence before accepting an unmarked label layer."""
    from cad_review import hint
    from cad_text import parts
    evidence=defaultdict(set)
    if not layers["wall"]:
        return
    for e in doc.modelspace():
        layer=e.dxf.layer
        if e.dxftype() not in ("TEXT","MTEXT") or roles.get(layer) not in ("","wall"):
            continue
        if re.search("FURN|DIM|TITLE|HATCH|ELEC|SYMBOL|LEGEND|家具|尺寸",layer,re.I):
            continue
        text=parts(e.plain_text())
        if len(text)==1 and hint({"labels":text})["use"]:
            evidence[layer].add(text[0].casefold())
    for layer,labels in evidence.items():
        if len(labels)>=3 and levels[layer] in {levels[l] for l in layers["wall"]}:
            layers["label"].append(layer)
            notes.append(f"依 {len(labels)} 個相異房名補入文字圖層 {layer}，需核對")


def names_on_mixed_layer(doc, roles):
    """Avoid treating title blocks, unlabelled line soups or electrical tags as rooms."""
    from cad_review import hint
    if any(k in roles.values() for k in ("wall","space")):
        return None
    names=defaultdict(set)
    counts=defaultdict(int)
    for e in doc.modelspace():
        layer=e.dxf.layer
        if roles.get(layer):
            continue
        if e.dxftype() in ("TEXT","MTEXT"):
            label=e.plain_text()
            if hint({"labels":[label]})["use"]:
                names[layer].add(tuple(hint({"labels":[label]})["labels"]))
        if e.dxftype() in ("LINE","LWPOLYLINE","POLYLINE"):
            counts[layer]+=1
    matches=[k for k,v in names.items() if len(v)>=3 and 10<=counts[k]<=6000]
    return matches[0] if len(matches)==1 else None


def mixed_rooms(source,drawing,settings,layer,notes):
    import revisions
    from cad_review import hint
    from tempfile import TemporaryDirectory
    best=None
    attempts=[]
    radii=[settings["close"]] if "close" in settings else [r/settings["scale"] for r in (.5,.7,.9,1.1)]
    for radius in radii:
        chosen={"wall":[layer],"label":[layer],"bridge":[]}
        with TemporaryDirectory(dir=drawing) as work:
            from pathlib import Path
            tmp=Path(work)
            try:
                revisions.load(source,tmp,dict(settings,close=radius,exact_layers=chosen))
            except ValueError:
                continue
            obj=json.loads((tmp/"rooms.json").read_text("utf8"))
        score=0
        for room in obj["rooms"]:
            hits=sum(bool(hint({"labels":[s]})["use"]) for s in room["labels"])
            score+=1 if hits==1 else -hits
        attempts.append((round(radius*settings["scale"],3),score))
        if best is None or score>best[0]:
            best=(score,radius,obj)
    if best is None or best[0]<3:
        raise ValueError("混合圖層無法分離至少三個已命名的空間，需核定牆線及比例")
    _,radius,obj=best
    notes.append(f"混合圖層 {layer} 以獨立房名數選取封口半徑 {radius*settings['scale']:.3g} m，"
                 f"請核對尺度、夾縫及誤合併。各半徑評分 {attempts}")
    return obj


def wall_rooms(source, drawing, settings, layers, levels, notes):
    import revisions
    floors=sorted({levels[v] for v in layers["wall"]})
    if len(floors)<=1:
        try:
            revisions.load(source,drawing,settings)
        except ValueError as exc:
            from cad_faces import recover
            obj = recover(source, settings, str(exc))
            if obj is None:
                raise
            notes.append("中心線重建失敗，保留封閉牆面的室內淨輪廓。未推定熱區鄰接或合併門窗。"
                         f"低於面積門檻的封閉區共 {len(obj['small_faces'])} 個。")
        else:
            obj=json.loads((drawing/"rooms.json").read_text(encoding="utf-8-sig"))
        if floors and floors[0]:
            for room in obj["rooms"]:
                room["floor"]=floors[0]
        return obj
    if "" in floors or any(k in settings.get("manual_keys",[]) for k in ("wall","bridge","label")):
        raise ValueError("多层散墙需要为每层指定独立的 layer_roles 与 layer_floors")
    for k in ("bridge","door","label"):
        if any(levels[v] not in floors for v in layers[k]):
            raise ValueError("多层散线墙含归属不明图层 "+str(layers[k]))
    result=dict(scale=settings["scale"], rooms=[], unassigned_blocks=[])
    for floor in floors:
        directory=drawing/floor
        directory.mkdir()
        chosen={k:[v for v in layers[k] if levels[v]==floor] for k in ("wall","bridge","door","label")}
        if not any(re.search("HEADER|OPENING",v,re.I) for v in chosen["bridge"]):
            chosen["bridge"].extend(chosen["door"])
        chosen["blocks"]=[v for v in levels if levels[v]==floor]
        try:
            revisions.load(source,directory,dict(settings,exact_layers=chosen))
        except ValueError as exc:
            raise ValueError(f"{floor} 散线围合失败 {exc}") from exc
        obj=json.loads((directory/"rooms.json").read_text(encoding="utf-8-sig"))
        for i,room in enumerate(obj["rooms"],len(result["rooms"])+1):
            room.update(floor=floor,room_id=f"R{i:03}")
            result["rooms"].append(room)
        result["unassigned_blocks"].extend(dict(b,floor=floor) for b in obj.get("unassigned_blocks",[]))
    notes.append("按图层楼号逐层围合，需确认各层坐标原点和朝向相同")
    return result
