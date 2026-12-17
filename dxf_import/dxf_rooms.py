"""Detect rooms in a messy CAD floor plan (walls as loose lines, no room polylines).

Method:
  1. Collect wall linework (wall layer + door/window headers that bridge openings).
  2. Buffer every line a little and union -> one "wall mass" polygon.
  3. The holes inside that mass are the rooms (bounded by wall faces).
  4. Door gaps that are not bridged are closed by a morphological close
     (buffer out, buffer back in).
  5. Room names come from TEXT entities that fall inside each hole.
Outputs rooms.json and plan.svg for a visual check.
"""
import argparse, json, re
import ezdxf
from ezdxf.math import Vec3
from shapely.geometry import LineString, Polygon, Point, MultiPolygon
from shapely.ops import unary_union

ap = argparse.ArgumentParser()
ap.add_argument("dxf")
ap.add_argument("--wall", default="A-WALL", help="substring of wall layer names")
ap.add_argument("--bridge", default="A-HEADER,A-OPENING", help="layers that bridge openings")
ap.add_argument("--label", default="A-NOTE,A-TEXT", help="layers with room names")
ap.add_argument("--scale", type=float, default=0.0254, help="drawing unit -> m (inch=0.0254)")
ap.add_argument("--line_buf", type=float, default=1.0, help="half thickness for lines, drawing units")
ap.add_argument("--close", type=float, default=20.0, help="gap closing radius, drawing units")
ap.add_argument("--wall_max", type=float, default=8.0, help="thickest wall, drawing units")
ap.add_argument("--min_area", type=float, default=1.5, help="m2, smaller holes ignored")
ap.add_argument("--out", default="out")
a = ap.parse_args()

doc = ezdxf.readfile(a.dxf)
msp = doc.modelspace()
wall_keys = [k for k in a.wall.split(",") if k]
bridge_keys = [k for k in a.bridge.split(",") if k]
label_keys = [k for k in a.label.split(",") if k]


def layer_has(e, keys):
    return any(k in e.dxf.layer for k in keys)


def to_lines(e):
    t = e.dxftype()
    if t == "LINE":
        s, t2 = e.dxf.start, e.dxf.end
        if (s - t2).magnitude < 1e-6:
            return []
        return [LineString([(s.x, s.y), (t2.x, t2.y)])]
    if t == "LWPOLYLINE":
        pts = [p[:2] for p in e.get_points("xy")]
        if e.closed:
            pts.append(pts[0])
        return [LineString(pts)] if len(pts) > 1 else []
    if t == "POLYLINE":
        pts = [(v.dxf.location.x, v.dxf.location.y) for v in e.vertices]
        if e.is_closed:
            pts.append(pts[0])
        return [LineString(pts)] if len(pts) > 1 else []
    if t == "ARC":
        return []  # door swings, ignore
    return []


walls, bridges = [], []
for e in msp:
    if layer_has(e, wall_keys):
        walls += to_lines(e)
    elif layer_has(e, bridge_keys):
        bridges += to_lines(e)

print(f"wall segments {len(walls)}, bridge segments {len(bridges)}")
mass = unary_union([g.buffer(a.line_buf, cap_style=2, join_style=2) for g in walls + bridges])
# morphological close: fills door gaps narrower than 2*close
closed = mass.buffer(a.close, join_style=2).buffer(-a.close, join_style=2)
geoms = list(closed.geoms) if isinstance(closed, MultiPolygon) else [closed]

# footprint = outer boundary of the largest wall mass
footprint = max(geoms, key=lambda g: g.area)
holes = []
for g in geoms:
    for ring in g.interiors:
        # subtract wall islands inside the hole (e.g. a pantry inside the kitchen)
        p = Polygon(ring).difference(closed)
        parts = list(p.geoms) if hasattr(p, "geoms") else [p]
        p = max(parts, key=lambda q: q.area)
        if p.area * a.scale ** 2 >= a.min_area:
            holes.append(p)
print(f"room candidates {len(holes)}")

# labels
labels = []
for e in msp:
    if e.dxftype() not in ("TEXT", "MTEXT") or not layer_has(e, label_keys):
        continue
    s = e.dxf.text if e.dxftype() == "TEXT" else e.plain_text()
    s = s.replace("%%u", "").replace("%%U", "").strip()
    if not s or re.fullmatch(r"[\d'\" x.]+", s):  # dimensions like 13'8 x 14'
        continue
    if re.fullmatch(r"\d{4}.*", s):  # window/door tags like 5050 XO
        continue
    ins = e.dxf.insert
    labels.append((s, Point(ins[0], ins[1])))

holes = sorted(holes, key=lambda p: (-p.centroid.y, p.centroid.x))

# Split wall thickness between neighbours: grow all rooms in small steps,
# never into another room, never outside the building outline. Neighbours meet
# in the middle of the wall, so shared edges coincide exactly.
from shapely import set_precision
outline = Polygon(footprint.exterior)
grown = list(holes)
step, max_grow = 0.5, a.wall_max / 2
for _ in range(int(max_grow / step)):
    for k in range(len(grown)):
        others = unary_union([g for j, g in enumerate(grown) if j != k])
        g = grown[k].buffer(step, join_style=2).intersection(outline).difference(others)
        parts = list(g.geoms) if hasattr(g, "geoms") else [g]
        grown[k] = max(parts, key=lambda q: q.area)
grown = [set_precision(g, 0.25) for g in grown]

rooms = []
for i, (h, centre) in enumerate(zip(holes, grown)):
    names = [s for s, pt in labels if h.buffer(6).contains(pt)]
    name = " / ".join(names) if names else f"Room_{i+1}"
    if hasattr(centre, "geoms"):
        centre = max(centre.geoms, key=lambda q: q.area)
    rooms.append({
        "name": name,
        "labels": names,
        "area_m2": round(h.area * a.scale ** 2, 2),
        "polygon_m": [[round(x * a.scale, 4), round(y * a.scale, 4)]
                      for x, y in list(centre.exterior.coords)[:-1]],
        "holes_m": [[[round(x * a.scale, 4), round(y * a.scale, 4)] for x, y in list(r.coords)[:-1]]
                    for r in centre.interiors],
    })

import os
os.makedirs(a.out, exist_ok=True)
json.dump({"source": a.dxf, "rooms": rooms}, open(f"{a.out}/rooms.json", "w"), indent=1)

# SVG preview
minx, miny, maxx, maxy = footprint.bounds
pad = 40
W, H = maxx - minx + 2 * pad, maxy - miny + 2 * pad


def path(poly):
    return "M" + " L".join(f"{x - minx + pad:.1f},{maxy - y + pad:.1f}" for x, y in poly.exterior.coords) + "Z"


svg = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W:.0f} {H:.0f}" width="1000">',
       '<rect width="100%" height="100%" fill="white"/>']
for g in walls:
    xs = " ".join(f"{x - minx + pad:.1f},{maxy - y + pad:.1f}" for x, y in g.coords)
    svg.append(f'<polyline points="{xs}" fill="none" stroke="#999" stroke-width="1.5"/>')
palette = ["#8ecae6", "#ffb703", "#90be6d", "#f28482", "#cdb4db", "#f6bd60", "#84a59d", "#bde0fe"]
for i, (r, h) in enumerate(zip(rooms, holes)):
    svg.append(f'<path d="{path(h)}" fill="{palette[i % len(palette)]}" fill-opacity="0.55" stroke="#333" stroke-width="1"/>')
    c = h.representative_point()
    svg.append(f'<text x="{c.x - minx + pad:.1f}" y="{maxy - c.y + pad:.1f}" font-size="14" text-anchor="middle" font-family="Arial">{r["name"]}</text>')
    svg.append(f'<text x="{c.x - minx + pad:.1f}" y="{maxy - c.y + pad + 16:.1f}" font-size="11" text-anchor="middle" font-family="Arial">{r["area_m2"]} m²</text>')
svg.append("</svg>")
open(f"{a.out}/plan.svg", "w", encoding="utf-8").write("\n".join(svg))

for r in rooms:
    print(f'{r["name"]:28s} {r["area_m2"]:7.2f} m2')
print("unlabelled:", sum(1 for r in rooms if not r["labels"]))
