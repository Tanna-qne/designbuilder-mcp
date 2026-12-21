"""Survey evidence only. Never infer an HVAC assignment from a room symbol."""
from collections import Counter
import math
import re

LABELS = {
    "office": "辦公", "offices": "辦公", "open office": "辦公", "辦公室": "辦公", "办公室": "辦公",
    "kitchen": "廚房", "廚房": "廚房", "厨房": "廚房", "pantry": "茶水間",
    "storeroom": "儲藏", "storage": "儲藏", "plant room": "機房", "mechanical room": "機房",
    "wc": "廁所", "toilet": "廁所", "toilets": "廁所", "restroom": "廁所", "衛生間": "廁所",
    "meeting room": "會議", "conference room": "會議", "会议室": "會議", "會議室": "會議",
    "corridor": "走廊", "lobby": "大廳", "stairwell": "樓梯", "stairs": "樓梯",
    "lift": "電梯", "elevator": "電梯",
}
NOTES = {"travelling crane overhead", "loading bay pit", "fire escape"}


def fixtures(doc, sheets, zones):
    """Keep block handles. A straddling fixture cannot vote for both rooms."""
    from ezdxf import bbox
    from shapely.affinity import translate
    from shapely.geometry import box
    from survey import line

    evidence = {n: dict(wc=[], boundary=[], steps=[]) for _, n, *_ in zones}
    for entity in doc.modelspace():
        if entity.dxftype() == "INSERT" and re.search(
                r"(?:^|[_ -])(?:toilet|urinal|w\.?c|坐便器|小便器)(?:[_ -]|$)", entity.dxf.name, re.I):
            bounds = bbox.extents([entity])
            if not bounds.has_data:
                continue
            shape = box(*tuple(bounds.extmin)[:2], *tuple(bounds.extmax)[:2])
            if shape.area <= 0:
                continue
            mode = "wc"
        elif re.search(r"stair|樓梯|楼梯", entity.dxf.layer, re.I):
            shape = line(entity)
            if shape is None:
                continue
            coords = list(shape.coords)
            if shape.is_ring and len(coords) == 5:
                edges = sorted((math.dist(a, b), a, b) for a, b in zip(coords, coords[1:]))
                if not .12 <= edges[0][0] <= .45:
                    continue
                length, (x, y), (u, v) = edges[-1]
            elif len(coords) == 2:
                length, ((x, y), (u, v)) = shape.length, coords
            else:
                continue
            if not .6 <= length <= 3.5:
                continue
            mode = "steps"
        else:
            continue
        owners = [k for k, s in sheets.items() if s["extent"].covers(shape.centroid)]
        if len(owners) != 1:
            continue
        key = owners[0]
        shape = translate(shape, *sheets[key]["shift"])
        handle = entity.dxf.handle
        for floor, name, poly, *_ in zones:
            if key != floor or not poly.intersects(shape):
                continue
            if mode == "wc":
                share = poly.intersection(shape).area / shape.area
                if share >= .25:
                    evidence[name]["wc" if share >= .8 else "boundary"].append(handle)
            elif poly.covers(shape.centroid):
                angle = round(math.degrees(math.atan2(v-y, u-x)) / 5) % 36
                evidence[name]["steps"].append((handle, angle, round(length, 1)))
    for rec in evidence.values():
        counts = Counter((a, size) for _, a, size in rec["steps"])
        rec["steps"] = [h for h, a, size in rec["steps"] if counts[a, size] >= 4]
    return evidence


def classify(room):
    labels = room.get("labels", [])
    evidence = room.get("symbols", {})
    choices = {LABELS[t] for t in labels if t in LABELS}
    notes = []
    if evidence.get("wc"):
        choices.add("廁所")
    if evidence.get("boundary"):
        notes.append("潔具跨房界，核對隔牆及廚衛位置")
    if evidence.get("steps"):
        if not choices and "fire escape" in labels:
            choices.add("樓梯")
        else:
            notes.append("含成組踏步線，核對梯間邊界")
    if "travelling crane overhead" in labels or "loading bay pit" in labels:
        notes.append("吊車或裝卸註記，需確認生產用途與工藝負荷")
    if not choices and evidence.get("steps"):
        return "疑似樓梯", False, notes
    if len(choices) != 1:
        return " / ".join(sorted(choices)), False, notes + ["多種用途衝突" if choices else "缺少明確房名"]
    use = choices.pop()
    if use == "電梯":
        notes.append("確認井道或候梯廳")
    eligible = not evidence.get("boundary") and use != "電梯"
    return use, eligible, notes
