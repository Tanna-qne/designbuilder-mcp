"""Count plumbing fixtures, appliances, desks and luminaires in a DXF plan, optionally per room.

Two drawing styles are handled:
  - symbols drawn as blocks (INSERT): one insert = one item, located at the centre of
    its drawn geometry (insert points often sit on a corner), matched on block name/layer;
  - symbols drawn as loose lines on a fixture layer: touching geometry is grouped, groups
    whose bounding boxes overlap are merged (tub inner/outer outlines), and parts smaller
    than --min_m (bolts, flush buttons) are dropped. One remaining group = one item.
Anything that looks like a fixture but has no known type is reported as "unclassified"
so it can be mapped with --rule instead of being guessed.
Counts are review aids, not design quantities: furniture symbols may be indicative.

    python dxf_fixtures.py plan.dxf [--rooms out/rooms.json] [--rule "lavatory=ovalbath"] --out out
"""
import argparse
import csv
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import ezdxf
from ezdxf import bbox
from ezdxf import path as dxfpath
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

# (type, regex) tried in order on "<block name> <layer>". First hit wins.
RULES = [
    ("urinal", r"urinal|小便"),
    ("toilet", r"toil|\bwc\b|water.?closet|马桶|坐便|蹲便|大便器"),
    ("kitchen_sink", r"dblkit|sngkit|kit\d|kitchen.?sink|厨房水槽|洗菜"),
    ("lavatory", r"\blav|sink|basin|洗手|台盆|洗脸"),
    ("bathtub", r"tub\b|浴缸"),
    ("shower", r"shower|淋浴"),
    ("washer", r"washer|洗衣"),
    ("dryer", r"dryer|烘干"),
    ("fridge", r"refrig|fridge|sngref|ref\d|冰箱"),
    ("cooktop", r"cktop|cooktop|stove|\brange\b|灶"),
    ("desk", r"desk|workstation|工位|办公桌"),
    ("chair", r"chair|椅"),
    ("luminaire", r"light|lumin|lamp|灯"),
]
GENERIC = r"fixt|fixture|equip|furn|plumb|洁具|家具|设备"
UNITS = {1: 0.0254, 2: 0.3048, 4: 0.001, 5: 0.01, 6: 1.0}  # $INSUNITS -> metres
GEOM = ("LINE", "ARC", "CIRCLE", "LWPOLYLINE", "POLYLINE", "ELLIPSE", "SPLINE")


def tail(name):
    """xref-Plan$0$FIXT-W -> FIXT-W (bound xref prefixes hide the real name)."""
    return name.split("$")[-1]


def make_classifier(extra):
    rules = [(t, re.compile(p, re.I)) for t, p in extra + RULES]
    generic = re.compile(GENERIC, re.I)

    def classify(text):
        for kind, rx in rules:
            if rx.search(text):
                return kind
        return "unclassified" if generic.search(text) else None
    return classify


def centre(ref):
    box = bbox.extents(ref.virtual_entities(), fast=True)
    if box.has_data:
        c = box.center
        return Point(c.x, c.y), max(box.size.x, box.size.y)
    p = ref.dxf.insert
    return Point(p.x, p.y), 0.0


def walk(entities, classify, layer0="0", depth=0):
    """Yield ("block", kind, label, layer, (point, size)) or ("geom", None, None, layer, entity)."""
    for e in entities:
        layer = layer0 if e.dxf.layer == "0" else e.dxf.layer
        if e.dxftype() == "INSERT":
            refs = list(e.multi_insert()) if e.mcount > 1 else [e]
            label = tail(e.dxf.name)
            kind = classify(f"{label} {tail(layer)}")
            if kind:
                for ref in refs:
                    yield "block", kind, label, layer, centre(ref)
            elif depth < 16:  # e.g. a toilet-core block holding several WC blocks
                for ref in refs:
                    yield from walk(ref.virtual_entities(), classify, layer, depth + 1)
        elif e.dxftype() in GEOM:
            yield "geom", None, None, layer, e


def to_line(e, tol):
    try:
        pts = [(v.x, v.y) for v in dxfpath.make_path(e).flattening(tol)]
    except Exception:
        return None
    pts = [p for i, p in enumerate(pts) if i == 0 or p != pts[i - 1]]
    return LineString(pts) if len(pts) > 1 else (Point(pts[0]) if pts else None)


def parts_of(g):
    return list(getattr(g, "geoms", [g]))


def symbols(geoms, join):
    """Touching pieces first, then merge pieces whose bounding boxes overlap (nested outlines)."""
    parts = parts_of(unary_union([g.buffer(join) for g in geoms]))
    while True:
        boxes = parts_of(unary_union([p.envelope for p in parts]))
        if len(boxes) == len(parts):
            return parts
        parts = [unary_union([p for p in parts if b.intersects(p.representative_point())]) for b in boxes]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dxf")
    ap.add_argument("--rooms", help="rooms.json from dxf_rooms.py (same drawing) to count per room")
    ap.add_argument("--scale", type=float, help="drawing unit -> m. Default: rooms.json, then $INSUNITS")
    ap.add_argument("--join_m", type=float, default=0.02, help="gap that still joins loose lines into one symbol")
    ap.add_argument("--min_m", type=float, default=0.15, help="loose-line groups smaller than this are details, not items")
    ap.add_argument("--rule", action="append", default=[], metavar="TYPE=REGEX",
                    help="extra rule tried before the defaults, repeatable, e.g. lavatory=ovalbath")
    ap.add_argument("--out", default="out")
    a = ap.parse_args()

    extra = []
    for s in a.rule:
        kind, _, pattern = s.partition("=")
        if not kind.strip() or not pattern:
            ap.error(f"--rule {s!r}: use TYPE=REGEX")
        try:
            re.compile(pattern)
        except re.error as exc:
            ap.error(f"--rule {s!r}: {exc}")
        extra.append((kind.strip(), pattern))
    for key in ("join_m", "min_m"):
        if not math.isfinite(getattr(a, key)) or getattr(a, key) < 0:
            ap.error(f"--{key} must be >= 0")
    try:
        doc = ezdxf.readfile(a.dxf)
        rooms_data = json.loads(Path(a.rooms).read_text(encoding="utf-8-sig")) if a.rooms else None
    except (OSError, ezdxf.DXFError, json.JSONDecodeError) as exc:
        ap.error(f"Cannot read input: {exc}")
    room_scale = rooms_data.get("scale") if rooms_data else None
    if a.scale and room_scale and not math.isclose(a.scale, room_scale, rel_tol=1e-9):
        ap.error(f"--scale {a.scale} differs from rooms.json scale {room_scale}")
    scale = a.scale or room_scale or UNITS.get(doc.units)
    origin = "--scale" if a.scale else "rooms.json" if room_scale else f"$INSUNITS={doc.units}, check it"
    if not scale or not math.isfinite(scale) or scale <= 0:
        ap.error(f"Unknown drawing units ($INSUNITS={doc.units}). Give --scale")
    classify = make_classifier(extra)

    items = []
    loose = defaultdict(list)
    for src, kind, label, layer, obj in walk(doc.modelspace(), classify):
        if src == "block":
            pt, size = obj
            items.append(dict(type=kind, source="block", label=label, layer=layer, pt=pt,
                              size_m=round(size * scale, 3)))
        else:
            k = classify(tail(layer))
            g = to_line(obj, 0.005 / scale) if k else None
            if g is not None:
                loose[(k, layer)].append(g)
    join = max(a.join_m / scale / 2, 1e-9)
    dropped = 0
    for (kind, layer), geoms in loose.items():
        for part in symbols(geoms, join):
            x0, y0, x1, y1 = part.bounds
            size = (max(x1 - x0, y1 - y0) - 2 * join) * scale
            if size < a.min_m:
                dropped += 1
                continue
            items.append(dict(type=kind, source="layer group", label=tail(layer), layer=layer,
                              pt=part.envelope.centroid, size_m=round(size, 3)))

    rooms = [(r["name"], Polygon(r["polygon_m"], r.get("holes_m") or None))
             for r in (rooms_data or {}).get("rooms", [])]
    # Original JSON positions disambiguate repeated labels even after room exclusions.
    indexed = len(set(n for n, _ in rooms)) != len(rooms)
    for it in items:
        p = Point(it["pt"].x * scale, it["pt"].y * scale)
        it.update(x_m=round(p.x, 3), y_m=round(p.y, 3))
        matches = [(i, n) for i, (n, poly) in enumerate(rooms, 1) if poly.covers(p)]
        it["source_row"], it["room"] = matches[0] if len(matches) == 1 else (0, "")
        if len(matches) > 1:
            it["ambiguous"] = True
        del it["pt"]

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "fixtures.json").write_text(json.dumps({"source": a.dxf, "scale": scale, "items": items},
                                                  ensure_ascii=False, indent=1), encoding="utf-8")
    kinds = sorted({it["type"] for it in items})
    by_room = defaultdict(Counter)
    for it in items:
        room = (it["room"] or "(outside rooms)") if rooms else "(all)"
        key = (room, it["source_row"]) if indexed else (room,)
        by_room[key][it["type"]] += 1
    with (out / "fixtures_by_room.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["room", *(["source_row"] if indexed else []), *kinds])
        for room, c in by_room.items():
            w.writerow([*room, *(c[k] for k in kinds)])

    print(f"scale {scale} m/unit ({origin}), {len(items)} items, {dropped} small details ignored "
          f"-> {out / 'fixtures_by_room.csv'}")
    for (kind, src), n in sorted(Counter((it["type"], it["source"]) for it in items).items()):
        labels = Counter(it["label"] for it in items if it["type"] == kind and it["source"] == src)
        print(f"  {kind:13s} {n:4d}  ({src}: {', '.join(f'{l} x{c}' for l, c in labels.most_common(6))})")
    if any(it["type"] == "unclassified" for it in items):
        print("unclassified: map with --rule TYPE=REGEX (matched on block name and layer)")
    if rooms:
        for room, c in by_room.items():
            print(f"  {str(room[0])[:40]:40s} " + ", ".join(f"{k} {n}" for k, n in sorted(c.items())))
        outside = sum(1 for it in items if not it["room"])
        if items and outside > len(items) * 0.3:
            print(f"WARNING: {outside}/{len(items)} items outside rooms, check --scale", file=sys.stderr)


if __name__ == "__main__":
    main()
