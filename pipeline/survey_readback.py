"""Verify that a native re-export retains zone identity and every opening vertex."""
import math
from decimal import Decimal
from collections import Counter
from xml.etree import ElementTree as ET


def area_mismatch(left, right):
    """Compare area in m² before subtraction to preserve the decimal boundary."""
    return abs(Decimal(str(left)) - Decimal(str(right))) >= Decimal("0.001")


def read_xml(path):
    xml=ET.parse(path)
    rooms={}
    inherited={z:b.findtext("Attributes/Attribute[@key='Title']")
               for b in xml.findall(".//BuildingBlock") for z in b.findall(".//Zone")}
    for zone in xml.findall(".//Zone"):
        title=zone.findtext("Body/Attributes/Attribute[@key='Title']") or inherited.get(zone)
        vertices=[tuple(float(x) for x in v.text.split(";")) for v in zone.findall("Body/Vertices/Point3D")]
        if not vertices:
            raise ValueError("分区无顶点 "+str(title))
        bounds=tuple(f(axis) for axis in zip(*vertices) for f in (min,max))
        if not title or title in rooms:
            raise ValueError("原生热区重名或无名称 "+str(title))
        rows=[]
        for opening in zone.findall("Body//Opening"):
            points=[tuple(float(x) for x in v.text.split(";")) for v in opening.findall("Polygon/Vertices/Point3D")]
            if len(points)<3:
                raise ValueError("门窗无有效顶点 "+title)
            rows.append((opening.get("type"),points))
        rooms[title]=(bounds,rows)
    return rooms,len(xml.findall(".//InternalPartition"))


def compare_xml(source,readback):
    original,partitions=read_xml(source)
    native,actual=read_xml(readback)
    if len(original)!=len(native) or partitions!=actual or not original:
        raise ValueError("分区或隔墙数量不一致")
    mapped={}
    maximum=0.
    counts=Counter()
    for key,(bounds,rows) in original.items():
        # A native default room can inherit its block name. Require a unique 3D match.
        candidates=[n for n,(b,_) in native.items() if math.dist(b,bounds)<.001 and n not in mapped.values()]
        if len(candidates)!=1:
            raise ValueError("无法唯一匹配房间的三维边界 "+key)
        name=candidates[0]
        mapped[key]=name
        remaining=list(native[name][1])
        for kind,points in rows:
            def difference(other):
                if kind!=other[0] or len(points)!=len(other[1]):
                    return math.inf
                return max(max(min(math.dist(a,b) for b in vs) for a in us)
                           for us,vs in ((points,other[1]),(other[1],points)))
            if not remaining:
                raise ValueError("原生门窗缺失 "+key)
            best=min(remaining,key=difference)
            delta=difference(best)
            if delta>.001:
                raise ValueError(f"{key} {kind} 原生坐标偏差 {delta:g} m")
            maximum=max(maximum,delta)
            remaining.remove(best)
            counts[kind]+=1
        if remaining:
            raise ValueError("原生开口增加 "+key)
    return dict(rooms=len(native),partitions=actual,faces=dict(counts),max_error_m=maximum,zone_names=mapped)


def survey_net_table(project, matched, areas, dest):
    """Generate zones.csv from a paired export and the measured net-area audit."""
    import csv
    from prep_io import number, save

    with areas.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream, strict=True))
    if not rows or rows[0][:4] != ["區名", "輪廓 m²", "內表面 m²", "原生回讀 m²"]:
        raise ValueError("請提供逐區原生面積核對表")
    by_title = {}
    for row in rows[1:]:
        if len(row) != len(rows[0]) or not row[0] or row[0] in by_title:
            raise ValueError("面積表區名重複或缺欄")
        by_title[row[0]] = [number(v, row[0], positive=True) for v in row[1:4]]
    names = matched["zone_names"]
    if set(names.values()) != set(by_title) or len(names) != len(by_title):
        raise ValueError("原生回讀與面積表區名不一致")
    output = []
    used = set()
    for uid, room in project["rooms"].items():
        key = room["name"] + (" Perimeter" if room["walls"] else " Core")
        if key in used or key not in names:
            raise ValueError("無法唯一對應原生熱區 "+uid)
        used.add(key)
        actual = names[key]
        gross, inner, net = by_title[actual]
        if (area_mismatch(inner, net) or area_mismatch(gross, room["model_area_m2"])
                or (net > gross and area_mismatch(net, gross))):
            raise ValueError("面積或模型版本不一致 "+uid)
        output.append([uid, room["name"], net, actual, room["model_area_m2"]])
    if not used or used != set(names):
        raise ValueError("原生回讀與房間數量不一致")
    save(dest, ["room_id", "name", "area_m2", "native_title", "model_area_check"], output)
