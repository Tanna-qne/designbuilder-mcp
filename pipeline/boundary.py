"""Static reconciliation of native floor-area read-back against HB wall boundaries.

Only handles this exporter’s uniform vertical assemblies. No empirical correction.
"""
from collections import defaultdict
import math
from pathlib import Path
import sys
from xml.etree import ElementTree as ET

from prep_io import number, save
from intake import compare


def assemblies(path):
    doc=ET.parse(path)
    buildings=doc.findall(".//Building")
    if len(buildings)!=1:
        raise ValueError(f"{path.name} 需要一个建筑")
    attrs={n.get("key"):n.text for n in buildings[0].findall("./Attributes/Attribute")}
    table=doc.find(".//Table[@name='Constructions']")
    if table is None:
        raise ValueError(f"{path.name} 缺少 Constructions 表")
    keys=[n.text.strip() for n in table.findall(".//FieldName")]
    rows={}
    for row in table.findall(".//Row"):
        values=[x.strip() for x in row.text.split("#")[1:]]
        d=dict(zip(keys,values))
        if d["Id"] in rows:
            raise ValueError("重复构造编号 "+d["Id"])
        rows[d["Id"]]=d
    used={}
    for part in ("WallConstr","InternalWallConstr","CombinedFlatRoofConstr",
                 "CombinedGroundFloorConstr","CombinedInternalFloorConstr"):
        if attrs.get(part) in rows:
            used[part]=rows[attrs[part]]
    for key in ("FixedPartitionThickness","FixedExternalWallThickness"):
        if attrs.get(key)!="0":
            raise ValueError(path.name+" 存在独立墙厚设置或缺厚度选项，请先核对 "+key)
    for part in ("WallConstr","InternalWallConstr"):
        if part not in used:
            raise ValueError(path.name+" 缺少 "+part)
    return doc,used


def layers(d):
    n=number(d["NumberLayers"],d["Name"],positive=True,integer=True)
    return [(d[f"Mat {i}"],number(d[f"Thick {i}"],d["Name"],positive=True)) for i in range(1,n+1)]


def thermal(src,model,assemblies,project):
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    import dblibrary
    import envelope
    materials=dblibrary.table("Materials")
    rows=[]
    for d in assemblies.values():
        layer_rows=[]
        for i,(key,thick) in enumerate(layers(d),1):
            m=materials.get(key)
            if not m:
                project["issues"].append([d["Name"],"本地材料库缺编号 "+key])
                break
            gap=m["Name"].lower().startswith("air gap")
            layer_rows.append([d["Name"],i,m["Name"],"" if gap else thick*1000,
                               "" if gap else m.get("Conductivity (W/mK)",""),
                               m["R-Value"] if gap else "",d["SRI"],d["SRO"]])
        else:
            rows.extend(layer_rows)
    if rows:
        target=model/"assembly_layers.csv"
        save(target,envelope.FIELDS,rows)
        if (src/"layers.csv").exists():
            project["issues"].append(["layers.csv","构造表和 XML 同时存在，各自保留，请核对来源"])
        else:
            (src/"layers.csv").write_bytes(target.read_bytes())
            project["layer_source"]="dsbXML + 本机 Materials，空气层用固定 R"


def run(path,src,model,project):
    doc,selected=assemblies(path)
    rooms=project["rooms"]
    thermal(src,model,selected,project)
    measures={}
    for key,d in selected.items():
        parts=[v for _,v in layers(d)]
        width=sum(parts)
        if abs(width-float(d["Thickness"]))>.0001:
            raise ValueError(f'{d["Name"]} 逐层厚度与构造厚度不符')
        measures[key]=dict(id=d["Id"],thickness=width,layers=parts,u=d["U-Value"])
    project["constructions"]=measures
    project["files"][path.name]=["dsbXML",len(doc.findall(".//Zone")),"构造和几何核对","project.json","完成",""]
    if not rooms or not project.get("native") or not project.get("hb_source"):
        project["issues"].append([path.name,"逐区墙厚核对需 HBJSON、热区清单与回读值"])
        return
    from shapely.geometry import Polygon, LineString
    from shapely.ops import unary_union
    if any("net_m2" not in r for r in rooms.values()):
        project["issues"].append(["墙厚","多房间共用热区，不能把净面积重复分配"])
        return
    indexed={}
    for z in doc.findall(".//Zone"):
        uid=z.findtext("Body/Attributes/Attribute[@key='Title']")
        if not uid or uid in indexed:
            raise ValueError("dsbXML 缺热区名或重名")
        indexed[uid]=sum(float(face.get("area")) for face in
                         z.findall("Body/Surfaces/Surface[@type='Floor']"))
    compare(indexed,rooms,"dsbXML","模型")
    ext=measures["WallConstr"]["thickness"]
    half=measures["InternalWallConstr"]["thickness"]/2
    rows=[]
    plans=[]
    totals=defaultdict(list)
    for uid,r in sorted(rooms.items()):
        polygon=Polygon(r["polygon_m"],r.get("holes_m") or [])
        # External strips end at the wall endpoints. Adjacent wall strips overlap
        # at corners, hence the union and clipping before computing the remainder.
        strips=[LineString([(x,y),(u,v)]).buffer(ext,cap_style=2)
                for x,y,u,v,_,_ in r["walls"]]
        gross=polygon.area
        if abs(indexed[uid]-gross)>.002:
            raise ValueError("dsbXML 轮廓与房间几何不一致 "+uid)
        clear=polygon.difference(unary_union(strips))
        net=clear.intersection(polygon.buffer(-half,join_style=2))
        measured=r["net_m2"]
        values=[gross,measured,gross-measured,gross-clear.area,clear.area-net.area,
                net.area,net.area-measured]
        totals[r["floor"]].append(values)
        rows.append([r["floor"],uid,*values])
        plans.append((rows[-1],polygon,clear,net))
    columns=["轮廓 m²","DB m²","差额 m²","外墙占地 m²","内隔墙占地 m²","估算净 m²","估算净减 DB m²"]
    save(model/"boundary_rooms.csv",["楼层","热区",*columns],rows)
    floor_rows=[[k,*map(math.fsum,zip(*vs))] for k,vs in totals.items()]
    save(model/"boundary_floors.csv",["楼层",*columns],floor_rows)
    project["boundary"]=dict(external=ext,partition=half*2,columns=columns,floors=floor_rows,
        sums=list(map(math.fsum,zip(*(row[2:] for row in rows)))),
        absolute_residual=math.fsum(abs(r[-1]) for r in rows),
        within_mm_area=sum(abs(r[-1])<=.001 for r in rows),count=len(rows),
        largest=sorted(rows,key=lambda r:abs(r[-1]),reverse=True)[:10])

    from area_view import draw
    draw(model.parent,project,plans)
