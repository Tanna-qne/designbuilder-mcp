"""Prepare floor DXFs and verify GEM interchange without launching a simulator."""
from collections import Counter, defaultdict
import json
import math
from prep_io import save


def plan_files(folder, project):
    import ezdxf
    from shapely.geometry import Polygon, Point
    from shapely.ops import unary_union
    floors = defaultdict(list)
    for uid, room in sorted(project["rooms"].items()):
        floors[room["floor"] or "F01"].append((uid, room))
    outputs = []
    order = sorted(floors, key=lambda f: (min(r.get("level_m",0) for _,r in floors[f]),f))
    for n, level in enumerate(order, 1):
        rows = floors[level]
        if any(r.get("holes_m") for _,r in rows):
            project["issues"].append([level,"房间含内洞，暂停本层简化 DXF 输出"])
            continue
        doc = ezdxf.new("R2010")
        doc.units = 6
        doc.layers.add("ROOMS", color=4)
        doc.layers.add("ROOM-NAME", color=7)
        model = doc.modelspace()
        shapes = {}
        for i, (uid, room) in enumerate(rows, 1):
            key = f"L{n:02}R{i:04}"
            room["plan_id"] = key
            poly = Polygon(room["polygon_m"])
            if not poly.is_valid or poly.area <= 0:
                raise ValueError("无效房间 "+uid)
            shapes[key] = poly
            model.add_lwpolyline(list(poly.exterior.coords)[:-1],close=True,dxfattribs={"layer":"ROOMS"})
            pt = poly.representative_point()
            size = min(.18, pt.distance(poly.boundary)*.32)
            model.add_text(key, height=size, dxfattribs={"layer":"ROOM-NAME"}).set_placement((pt.x,pt.y))
        if math.fsum(p.area for p in shapes.values()) - unary_union(list(shapes.values())).area > .00001:
            raise ValueError("简化 DXF 出现房间重叠 "+level)
        name = f"rooms-{n:02}.dxf"
        file = folder/name
        doc.saveas(file)
        reread = ezdxf.readfile(file)
        ms = reread.modelspace()
        polygons = [Polygon(e.get_points("xy")) for e in ms.query("LWPOLYLINE") if e.closed]
        tags = list(ms.query("TEXT"))
        if (reread.units!=6 or len(polygons)!=len(shapes) or len(tags)!=len(shapes)
                or {e.dxf.text for e in tags}!=set(shapes) or reread.audit().has_errors):
            raise ValueError("回读 DXF 数量或单位异常 "+level)
        for tag in tags:
            point = Point(*tuple(tag.dxf.insert)[:2])
            expected = shapes[tag.dxf.text]
            matches = [p for p in polygons if p.contains(point)]
            if len(matches)!=1 or matches[0].symmetric_difference(expected).area > .00001:
                raise ValueError("房间轮廓或文字插入点错配 "+tag.dxf.text)
        outputs.append(dict(floor=level,file="model/"+name,rooms=len(shapes)))
    return outputs


def adjacency(model, kind):
    names = {r.identifier:r.display_name for r in model.rooms}
    return Counter(tuple(sorted((r.display_name, names[f.boundary_condition.boundary_condition_objects[-1]])))
                   for r in model.rooms for f in getattr(r,kind) if f.boundary_condition.name=="Surface")


def gem_file(folder, project):
    from honeybee.model import Model
    from honeybee_iesve.writer import model_to_gem
    from honeybee_iesve.reader import model_from_gem
    from survey_readback import area_mismatch

    hb = Model.from_dict(json.loads((folder/project["hb_source"]).read_text(encoding="utf8")))
    text = model_to_gem(hb.duplicate())
    restored = model_from_gem(text)
    original = {r.display_name:r for r in hb.rooms}
    mapped = {r.display_name:r for r in restored.rooms}
    if (len(original)!=len(hb.rooms) or len(mapped)!=len(restored.rooms) or mapped.keys()!=original.keys()
            or len(set(r.identifier for r in restored.rooms))!=len(mapped)):
        raise ValueError("GEM 回读房间标识不唯一")
    restored.check_all()
    restored.solve_adjacency(tolerance=.001)
    restored.check_all()
    ids = {}
    for name, room in original.items():
        other = mapped[name]
        if (area_mismatch(room.floor_area, other.floor_area) or
                len(room.apertures)!=len(other.apertures) or len(room.doors)!=len(other.doors)):
            raise ValueError("GEM 面积或门窗数量不同 "+name)
        ids[room.identifier] = other.identifier
    for kind in ("faces","doors","apertures"):
        if adjacency(hb,kind)!=adjacency(restored,kind):
            raise ValueError("GEM 重算后相邻关系不一致 "+kind)
    if {r["hb_id"] for r in project["rooms"].values()}!=ids.keys():
        raise ValueError("房间与 GEM 无法一一关联")
    for r in project["rooms"].values():
        r["gem_id"] = ids[r["hb_id"]]
    (folder/"geometry.gem").write_bytes(text.encode("utf8"))
    return dict(file="model/geometry.gem",rooms=len(mapped),adjacent_faces=sum(adjacency(hb,"faces").values()),
                scope="第三方回读并重算相邻关系，未在 VE 验证")


def export(project,out):
    import cad_openings
    model = out/"model"
    cad_openings.report(project,model)
    status = {"floors": plan_files(model,project)}
    if project.get("draft"):
        try:
            status["gem"] = gem_file(model,project)
        except (ImportError, ValueError, AssertionError, KeyError, IndexError, TypeError, RuntimeError) as exc:
            status["gem_error"] = str(exc)[:400]
            project["issues"].append(["GEM","未交付，保留其余结果。"+status["gem_error"]])
    project["cad_delivery"] = status
    save(model/"room-map.csv",["room_id","floor","name","plan_id","hb_id","gbxml_id","gem_id",
            "source_m2","outline_m2","candidate_use","reviewed_use","exposure","adjacent"],
         ([uid,r.get("floor") or "F01",r["name"],r.get("plan_id"),r.get("hb_id"),r.get("gbxml_id"),
           r.get("gem_id"),r["area_m2"],r["model_area_m2"],r["cad_hint"]["use"],
           r.get("confirmed",{}).get("space_type"),r.get("wall_exposure"),r.get("adjacent")]
          for uid,r in sorted(project["rooms"].items())))
    from cad_review import report
    report(project,out)
