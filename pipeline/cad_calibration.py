"""Check model units against source annotations before trusting recovered contours."""
from collections import Counter
from math import cos, sin, isclose
import re

from shapely.geometry import Point, Polygon, box


def evidence(doc):
    # Only model-space dimensions. Block transforms may change local units.
    dims, texts = [], []
    for e in doc.modelspace():
        if e.dxftype() == "DIMENSION" and e.dimtype in (0, 1):
            try:
                style = e.override()
                dims.append([e.dxf.handle, abs(e.get_measurement()), style.get("dimlfac", 1),
                             style.get("dimlunit", 2), e.dxf.text,
                             [v.plain_text() for v in e.virtual_entities()
                              if v.dxftype() in ("TEXT", "MTEXT")][:2]])
            except (AttributeError, TypeError, ValueError, ArithmeticError, KeyError):
                continue
        elif e.dxftype() in ("TEXT", "MTEXT"):
            text = e.plain_text().strip()
            if len(text) < 100 and any(c.isdigit() for c in text):
                texts.append([text, e.dxf.insert.x, e.dxf.insert.y])
    return dict(dims=dims, texts=texts)


def project(result, x, y):
    c, s, k = cos(result["angle"]), sin(result["angle"]), result["scale"]
    return Point((x*c+y*s)*k, (y*c-x*s)*k)


NUM = r"\d+(?:\.\d+)?"
SIDE = rf"""({NUM})\s*(?:('\s*-?\s*(?:{NUM}\s*(?:"|''))?|mm|cm|m))?"""
SIZE = re.compile(rf"(?<![.\d]){SIDE}\s*[x×]\s*{SIDE}(?![\d.])", re.I)
METRIC = {"mm": .001, "cm": .01, "m": 1.}


def sizes(text):
    hit = SIZE.search(text.lower().replace("′", "'").replace("’", "'").replace("″", '"'))
    if not hit:
        return
    a, u, b, v = hit.groups()
    if not (u or v):
        factors = [k for k in METRIC.values() if 1 <= min(float(a), float(b))*k
                   and max(float(a), float(b))*k <= 30]
        if len(factors) == 1:
            yield False, sorted([float(a)*factors[0], float(b)*factors[0]])
    elif u and v and u.startswith("'") and v.startswith("'"):
        def feet(n, suffix):
            inches = re.search(NUM, suffix)
            return float(n)*.3048 + (float(inches[0])*.0254 if inches else 0)
        yield True, sorted([feet(a, u), feet(b, v)])
    elif (u or v) in METRIC and (v or u) in METRIC:
        yield True, sorted([float(a)*METRIC[u or v], float(b)*METRIC[v or u]])


def matches(shape, sides, tolerance):
    x, y, u, v = shape.bounds
    return all(isclose(a, b, rel_tol=tolerance) for a, b in zip(sorted([u-x, v-y]), sides))


def calibrate(data, result):
    # Dimension handles without placement cannot authorize another view.
    views = result["views"]
    for view in views:
        local = data
        if len(views)>1:
            local = dict(data,evidence=dict(data.get("evidence",{}),dims=[]))
        view["calibration"] = _check(local,dict(result,views=[view]))
    summary = _check(data,result)
    if len(views)>1 and any(v["calibration"]["state"]!="supported" for v in views):
        if summary["state"]=="supported":
            summary.update(state="hold",metres_per_unit=None,note="局部定尺不一致，請逐圖檢查")
    return summary


def _check(data, result):
    k, header = result["scale"], result["header_scale"]
    src = data.get("evidence", {})
    imperial, named, implied, frames, units = {}, set(), set(), set(), Counter()
    partial, conflicts = set(), set()
    for handle, raw, factor, style, override, printed in src.get("dims", []):
        # Exclude manual overrides, unitless decimals and scaled/negative paper-space dimensions.
        if (raw > 0 and style in (3, 4) and factor == 1 and override in ("", "<>", None)
                and any("'" in t or '"' in t for t in printed)):
            imperial[round(raw, 3)] = handle
    views = [(box(*v["bounds"]), [Polygon(r["ring"], r["holes"]) for r in v["rooms"]])
             for v in result["views"]]
    for text, x, y in src.get("texts", []):
        for m in re.finditer(r"\b\d+(?:\.\d+)?\s*(mm|cm|m)\b", text.lower()):
            units[METRIC[m[1]]] += 1
        for explicit, sides in sizes(text):
            p = project(result, x, y)
            for i, (frame, rooms) in enumerate(views):
                if explicit and frame.covers(p) and matches(frame, sides, .015):
                    frames.add(i)
                if not frame.covers(p):
                    continue
                for j, poly in enumerate(rooms):
                    if not poly.contains(p):
                        continue
                    a, b, u, v = poly.bounds
                    if any(isclose(s, t, rel_tol=.012) for s in sides for t in (u-a, v-b)):
                        partial.add((i, j))
                    if matches(poly, sides, .13 if explicit else .09):
                        (named if explicit else implied).add((i, j))
                    elif explicit and not matches(frame,sides,.015):
                        conflicts.add((i,j))
    detail = dict(dimension_count=len(src.get("dims", [])), inch_lengths=len(imperial),
                  inch_handles=list(imperial.values())[:3], explicit_rooms=len(named),
                  conflict_rooms=len(conflicts), inferred_rooms=len(implied), frame_matches=len(frames),
                  one_side=len(partial), unit_notes=units[k], hinges=sum(v["arcs"] for v in result["views"]))
    state, note, chosen = "hold", "缺少可對位的實際尺寸", None
    if len(imperial) >= 2 and k != .0254:
        state, note, chosen = "reject", "英制尺寸反駁目前輪廓比例，須重建", .0254
    elif conflicts:
        state, note = "reject", "房內明示尺寸與輪廓衝突，須逐圖核對"
    elif len(imperial) >= 2:
        state, note, chosen = "supported", "不同長度的原生英制尺寸相符", k
    elif len(named) >= 2:
        state, note, chosen = "supported", "至少兩處帶單位的房間長寬相符", k
    elif frames:
        state, note = "likely", "帶單位的總尺寸與外框相符，待核圖面對應"
    elif len(partial) >= 3 and units[k] >= 2:
        state, note = "likely", "多個房間單邊與單位註記相符，待核尺寸線"
    elif len(implied) >= 2:
        state, note = "likely", "多處長寬吻合，標註缺單位"
    elif named:
        state, note = "likely", "僅一處帶單位的房間長寬吻合"
    elif detail["hinges"] >= 2:
        note = "門弧可供參考，無法單獨定比例"
    if k == header and state not in ("reject", "supported"):
        state, note, chosen = "header", "沿用圖頭，沒有獨立定尺", k
    return dict(state=state, note=note, metres_per_unit=chosen, evidence=detail)
