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
import argparse, json, re, math
from xml.sax.saxutils import escape
import ezdxf
from shapely import STRtree, coverage_is_valid, coverage_simplify, set_precision
from shapely.geometry import LineString, Polygon, Point, MultiPolygon
from shapely.ops import unary_union, polygonize

ap = argparse.ArgumentParser()
ap.add_argument("dxf")
ap.add_argument("--wall", default="A-WALL", help="substring of wall layer names")
ap.add_argument("--bridge", default="A-HEADER,A-OPENING", help="layers that bridge openings")
ap.add_argument("--label", default="A-NOTE,A-TEXT", help="layers with room names")
ap.add_argument("--scale", type=float, help="drawing unit -> m (inch=0.0254)")
ap.add_argument("--line_buf", type=float, help="half thickness for lines, drawing units")
ap.add_argument("--close", type=float, help="gap closing radius, drawing units")
ap.add_argument("--wall_max", type=float, help="thickest wall, drawing units")
ap.add_argument("--min_area", type=float, default=1.5, help="m2, smaller holes ignored")
ap.add_argument("--simplify_m", type=float, default=0.03, help="shared-edge simplification tolerance in metres (0 disables)")
ap.add_argument("--blocks", help="JSON block mappings for optional room hints")
ap.add_argument("--private", action="store_true", help="omit source path from JSON")
ap.add_argument("--out", default="out")
ap.add_argument("--exact-layers",help="JSON per-floor exact layer lists")
ap.add_argument("--encoding")
a = ap.parse_args()
doc = ezdxf.readfile(a.dxf,encoding=a.encoding)
exact=json.loads(a.exact_layers) if a.exact_layers else {}
if a.scale is None:
    from dxf_fixtures import UNITS
    a.scale = UNITS.get(doc.units)
    if not a.scale:
        ap.error(f"Unknown $INSUNITS={doc.units}. Specify --scale in metres per drawing unit")
    print(f"Using $INSUNITS={doc.units}, scale={a.scale} m/unit. Verify a known dimension.")
if math.isfinite(a.scale) and a.scale > 0:
    defaults = (20, 8, 1) if a.scale == .0254 else (.50/a.scale, .30/a.scale, .025/a.scale)
    for key, default in zip(("close", "wall_max", "line_buf"), defaults):
        if getattr(a, key) is None:
            setattr(a, key, default)

for key in ("scale", "line_buf", "min_area", "wall_max", "close", "simplify_m"):
    value = getattr(a, key)
    if not math.isfinite(value) or value < 0 or (not value and key not in ("close", "wall_max", "simplify_m")):
        ap.error(f"Invalid --{key}")

msp = doc.modelspace()
wall_keys = [k for k in a.wall.split(",") if k]
bridge_keys = [k for k in a.bridge.split(",") if k]
label_keys = [k for k in a.label.split(",") if k]


inserts = []
mappings = []
if a.blocks:
    from block_hints import rules, assign
    mappings = rules(a.blocks)


def entities(items, parent_layer="0", stack=(), counted=False):
    """Expand nested and array INSERTs. Block layer 0 inherits the INSERT layer."""
    for e in items:
        layer = parent_layer if e.dxf.layer == "0" else e.dxf.layer
        if e.dxftype() == "INSERT":
            if e.dxf.name in stack or len(stack) >= 32:
                ap.error(f"Recursive or deeply nested block: {e.dxf.name}")
            for ref in (e.multi_insert() if e.mcount > 1 else [e]):
                # Virtual INSERTs already include their parent transform.
                # Count only the outermost matched block in each branch.
                matched = False
                if not counted and ("blocks" not in exact or layer in exact["blocks"]):
                    for pattern, kind, watts in mappings:
                        if pattern.search(ref.dxf.name):
                            origin = ref.ocs().to_wcs(ref.dxf.insert)
                            inserts.append(dict(kind=kind, block=ref.dxf.name, layer=layer,
                                                x_m=origin.x*a.scale, y_m=origin.y*a.scale,
                                                watts=watts))
                            matched = True
                            break
                yield from entities(ref.virtual_entities(), layer, stack + (e.dxf.name,),
                                    counted or matched)
                yield from entities(ref.attribs, layer, stack)
        elif e.dxftype() in ("LINE", "LWPOLYLINE", "POLYLINE", "SPLINE", "TEXT", "MTEXT", "ATTRIB"):
            yield e, layer.casefold()


exact_names = {k: {v.casefold() for v in values} for k, values in exact.items()}


def layer_has(layer, keys, role):
    if exact:
        return layer in exact_names[role]
    return any(k.strip().casefold() in layer for k in keys if k.strip())


def to_lines(e):
    t = e.dxftype()
    if t == "LINE":
        s, t2 = e.dxf.start, e.dxf.end
        if (s - t2).magnitude < 1e-6:
            return []
        return [LineString([(s.x, s.y), (t2.x, t2.y)])]
    if t == "LWPOLYLINE":
        pts = [p[:2] for p in e.get_points("xy")]
        if pts and e.closed:
            pts.append(pts[0])
        return [LineString(pts)] if len(pts) > 1 else []
    if t == "POLYLINE":
        pts = [(v.dxf.location.x, v.dxf.location.y) for v in e.vertices]
        if pts and e.is_closed:
            pts.append(pts[0])
        return [LineString(pts)] if len(pts) > 1 else []
    if t == "SPLINE":
        pts = [(v.x,v.y) for v in e.flattening(.003/a.scale)]
        return [LineString(pts)] if len(pts)>1 else []
    if t == "ARC":
        return []  # door swings, ignore
    return []


walls, bridges = [], []
text_entities = []
for e, layer in entities(msp):
    if e.dxftype() in ("TEXT", "MTEXT", "ATTRIB") and layer_has(layer, label_keys, "label"):
        text_entities.append(e)
    if layer_has(layer, wall_keys, "wall"):
        walls += to_lines(e)
    elif layer_has(layer, bridge_keys, "bridge"):
        bridges += to_lines(e)

print(f"wall segments {len(walls)}, bridge segments {len(bridges)}")
if not walls:
    ap.error("No walls detected. Check --wall and DXF layers.")
mass = unary_union([g.buffer(a.line_buf, cap_style=2, join_style=2) for g in walls + bridges])
# morphological close: fills door gaps narrower than 2*close
closed = mass.buffer(a.close, join_style=2).buffer(-a.close, join_style=2)
geoms = list(closed.geoms) if isinstance(closed, MultiPolygon) else [closed]

# Keep each component's own envelope. Clipping all rooms against the
# largest footprint would discard detached buildings.
footprint = closed
holes = []
for g in geoms:
    outline = Polygon(g.exterior).buffer(-a.line_buf, join_style=2)
    for ring in g.interiors:
        # subtract wall islands inside the hole (e.g. a pantry inside the kitchen)
        p = Polygon(ring).difference(closed)
        parts = list(p.geoms) if hasattr(p, "geoms") else [p]
        p = max(parts, key=lambda q: q.area)
        # Undo the artificial stroke on BOTH faces before splitting a wall.
        # Keep the recovered wall-face area separate from the model footprint.
        face = p.buffer(a.line_buf, join_style=2).intersection(outline)
        if face.area * a.scale ** 2 >= a.min_area:
            if face.geom_type != "Polygon" or not face.is_valid:
                ap.error("Invalid room after stroke compensation. Check --line_buf.")
            holes.append((face, outline))
print(f"room candidates {len(holes)}")

# labels
labels = []
for e in text_entities:
    s = e.plain_text() if e.dxftype() == "MTEXT" else e.dxf.text
    s = s.replace("%%u", "").replace("%%U", "").strip()
    if not s or re.fullmatch(r"[\d'\" x.]+", s):  # dimensions like 13'8 x 14'
        continue
    if re.fullmatch(r"\d{4}.*", s):  # window/door tags like 5050 XO
        continue
    ins = e.dxf.insert
    labels.append((s, Point(ins[0], ins[1])))

if not holes:
    ap.error("No enclosed rooms. Check drawing units, wall layers and closing radius.")
holes.sort(key=lambda pair: (-pair[0].centroid.y, pair[0].centroid.x))
holes, outlines = zip(*holes)

# Work in drawing units but keep physical tolerances independent of scale.
# Spatial indexing avoids unioning an entire floor for every room/step.
grid = 0.00025 / a.scale
max_grow = a.wall_max / 2
steps = max(1, min(40, math.ceil(max_grow * a.scale / 0.005)))
step = max_grow / steps
grown = list(holes)
index = STRtree(holes)
neighbours = [[int(j) for j in index.query(h.buffer(a.wall_max, join_style=2))
               if j != k] for k, h in enumerate(holes)]
for _ in range(steps if max_grow else 0):
    for k, current in enumerate(grown):
        candidate = current.buffer(step, join_style=2).intersection(outlines[k])
        if neighbours[k]:
            candidate = candidate.difference(unary_union([grown[j] for j in neighbours[k]]))
        if candidate.geom_type != "Polygon":
            # Ignore detached slivers only when a single part covers the room.
            parts = [g for g in candidate.geoms if g.geom_type == "Polygon"
                     and g.covers(holes[k].representative_point())]
            if len(parts) != 1:
                ap.error(f"Room {k+1} split or lost during wall matching")
            candidate = parts[0]
        grown[k] = candidate
grown = [set_precision(g, grid) for g in grown]
for k, g in enumerate(grown):
    if g.is_empty or g.geom_type != "Polygon" or not g.is_valid:
        ap.error(f"Invalid outline for room {k+1}")
    for j in neighbours[k]:
        if j < k and g.intersection(grown[j]).area > grid**2:
            ap.error(f"Overlapping rooms {j+1} and {k+1}")

# Node shared boundaries first so both sides of a T-junction have identical
# vertices. Simplify the coverage together, never individual neighbouring rooms.
if a.simplify_m:
    faces = list(polygonize(unary_union([g.boundary for g in grown])))
    face_index = STRtree(faces)
    noded = []
    for k, g in enumerate(grown):
        matches = face_index.query(g.representative_point(), predicate="within")
        if len(matches) != 1:
            ap.error(f"Cannot reconstruct room {k+1}")
        face = faces[matches[0]]
        if face.symmetric_difference(g).area > grid**2:
            ap.error(f"Room {k+1} changed during boundary reconstruction")
        noded.append(face)
    if not coverage_is_valid(noded):
        ap.error("Invalid wall topology before simplification")
    grown = coverage_simplify(noded, a.simplify_m / a.scale)
    if not coverage_is_valid(grown) or any(
            g.geom_type != "Polygon" or not g.is_valid or g.is_empty
            or not g.covers(h.representative_point())
            or len(g.interiors) != len(h.interiors)
            for g, h in zip(grown, noded)):
        ap.error("Simplification changed room topology. Reduce --simplify_m.")

rooms = []
for i, (h, centre) in enumerate(zip(holes, grown)):
    names = [s for s, pt in labels if h.covers(pt)]
    name = " / ".join(names) if names else f"Room_{i+1}"
    rooms.append({
        "name": name,
        "labels": names,
        "area_m2": round(h.area * a.scale ** 2, 4),
        "model_area_m2": round(centre.area * a.scale ** 2, 4),
        "polygon_m": [[round(x * a.scale, 5), round(y * a.scale, 5)]
                      for x, y in list(centre.exterior.coords)[:-1]],
        "holes_m": [[[round(x * a.scale, 5), round(y * a.scale, 5)] for x, y in list(r.coords)[:-1]]
                    for r in centre.interiors],
    })

import os
os.makedirs(a.out, exist_ok=True)
payload = {"scale": a.scale, "rooms": rooms}
if not a.private:
    payload["source"] = a.dxf
if a.blocks:
    payload["unassigned_blocks"] = assign(inserts, holes, rooms, a.scale)
    print("Unassigned mapped inserts:", len(payload["unassigned_blocks"]))
with open(f"{a.out}/rooms.json", "w", encoding="utf-8") as f:
    json.dump(payload, f, indent=1, ensure_ascii=False)

# SVG preview
minx, miny, maxx, maxy = footprint.bounds
pad = 1 / a.scale
font = 0.35 / a.scale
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
    svg.append(f'<text x="{c.x - minx + pad:.1f}" y="{maxy - c.y + pad:.1f}" font-size="{font}" text-anchor="middle" font-family="Arial">{escape(r["name"])}</text>')
    svg.append(f'<text x="{c.x - minx + pad:.1f}" y="{maxy - c.y + pad + font*1.2:.1f}" font-size="{font*0.8}" text-anchor="middle" font-family="Arial">{r["area_m2"]} m²</text>')
svg.append("</svg>")
open(f"{a.out}/plan.svg", "w", encoding="utf-8").write("\n".join(svg))

for r in rooms:
    print(f'{r["name"]:28s} {r["area_m2"]:7.2f} m2')
print("unlabelled:", sum(1 for r in rooms if not r["labels"]))