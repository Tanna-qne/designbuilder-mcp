"""Verify that a native re-export retains zone identity and every opening vertex."""
import math
from collections import Counter
from xml.etree import ElementTree as ET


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
