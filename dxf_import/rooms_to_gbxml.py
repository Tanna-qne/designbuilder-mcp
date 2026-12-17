"""rooms.json -> honeybee model -> HBJSON + gbXML (for IES VE import) + PNG preview.

- Rooms whose name matches --outdoor (deck, porch...) are dropped.
- Rooms matching --unconditioned (garage...) are kept but get no HVAC.
- Each room polygon is extruded to --height; adjacent walls are matched so
  interior walls become shared surfaces (what IES / gbXML needs).
- Windows: --wwr on exterior walls (placeholder until window detection is added).
"""
import argparse, json, re, math, sys
from pathlib import Path
from xml.etree import ElementTree as ET
from shapely.geometry import Polygon
from shapely import STRtree
from ladybug_geometry.geometry3d import Point3D, Face3D
from honeybee.room import Room
from honeybee.model import Model
from honeybee.boundarycondition import boundary_conditions as bcs
from honeybee.facetype import Wall
from honeybee.typing import clean_string

ap = argparse.ArgumentParser()
ap.add_argument("rooms_json")
ap.add_argument("--height", type=float, default=2.44)
ap.add_argument("--wwr", type=float, default=0.15)
ap.add_argument("--outdoor", default=r"DECK|PORCH|COVERED|BALCONY|阳台|露台")
ap.add_argument("--unconditioned", default=r"GARAGE|车库|设备")
ap.add_argument("--name", default="dxf_model")
ap.add_argument("--program", default="Generic Office Program")
ap.add_argument("--out", default="out")
a = ap.parse_args()

if not math.isfinite(a.height) or a.height <= 0 or not 0 <= a.wwr < 1:
    ap.error("Require positive --height and 0 <= --wwr < 1")
with open(a.rooms_json, encoding="utf-8-sig") as f:
    data = json.load(f)
Path(a.out).mkdir(parents=True, exist_ok=True)
plans = []
hb_rooms, report = [], []
for i, r in enumerate(data["rooms"]):
    if re.search(a.outdoor, r["name"], re.I):
        report.append((r["name"], "skipped (outdoor)"))
        continue
    shape = Polygon(r["polygon_m"], r.get("holes_m") or None)
    if shape.is_empty or not shape.is_valid or shape.area <= 0:
        ap.error(f"Invalid room polygon: {r['name']}")
    plans.append(shape)
    pts = [Point3D(x, y, 0) for x, y in r["polygon_m"]]
    hole_pts = [[Point3D(x, y, 0) for x, y in h] for h in r.get("holes_m", [])]
    label = (r.get("labels") or [r["name"]])[0]
    from ladybug_geometry.geometry3d import Polyface3D
    base = Face3D(pts)
    if base.normal.z < 0:
        pts = pts[::-1]
    hole_pts = [h if Face3D(h).normal.z > 0 else h[::-1] for h in hole_pts]
    base = Face3D(pts, holes=hole_pts or None)
    pf = Polyface3D.from_offset_face(base, a.height)
    room = Room.from_polyface3d(clean_string(f"{i:02d}_{label}")[:60], pf)
    room.display_name = r["name"]
    cond = not re.search(a.unconditioned, r["name"], re.I)
    room.user_data = {"conditioned": cond, "labels": r.get("labels", [])}
    hb_rooms.append(room)
    report.append((r["name"], f"{room.floor_area:.1f} m2, {'conditioned' if cond else 'unconditioned'}"))

if not hb_rooms:
    ap.error("No indoor rooms to export")
# Small gaps can turn opposing wall faces into two outdoor walls with windows.
# Never close them blindly: a genuine expansion joint may need to stay.
index = STRtree(plans)
for i, shape in enumerate(plans):
    for j in index.query(shape.buffer(0.35)):
        if j >= i:
            continue
        pair = f"{hb_rooms[j].display_name} / {hb_rooms[i].display_name}"
        if shape.intersection(plans[j]).area > 1e-6:
            ap.error(f"Overlapping rooms: {pair}")
        gap = shape.distance(plans[j])
        if 0 < gap < 0.35:
            print(f"WARNING: {gap:.4f} m gap, check exterior walls: {pair}", file=sys.stderr)

# merge wall pieces that are in the same plane, then match shared walls
for room in hb_rooms:
    try:
        room.merge_coplanar_faces(0.01, 1)
    except Exception as ex:
        ap.error(f"Cannot merge faces for {room.display_name}: {ex}")
Room.intersect_adjacency(hb_rooms, 0.01)
Room.solve_adjacency(hb_rooms, 0.01)

# windows on exterior walls
for room in hb_rooms:
    for f in room.faces:
        if a.wwr and isinstance(f.type, Wall) and f.boundary_condition == bcs.outdoors \
                and f.geometry.area / a.height >= 1.0:
            f.apertures_by_ratio(a.wwr, 0.01)

model = Model(a.name, hb_rooms, units="Meters", tolerance=0.01, angle_tolerance=1)
# HVAC only for conditioned rooms (ideal air) so the gbXML carries the flag
from honeybee_energy.lib.programtypes import program_type_by_identifier
prog = program_type_by_identifier(a.program)
for room in hb_rooms:
    if room.user_data["conditioned"]:
        room.properties.energy.program_type = prog
        room.properties.energy.add_default_ideal_air()

errors = model.check_all(raise_exception=False)
if errors:
    ap.error(f"Invalid model. Export cancelled.\n{errors}")
print("model check: OK")

from honeybee_openstudio.writer import model_to_gbxml
xml = model_to_gbxml(model)
root = ET.fromstring(xml)
if len(root.findall(".//{*}Space")) != len(hb_rooms):
    ap.error("gbXML space count does not match the Honeybee model")
hbjson = Path(a.out) / f"{a.name}.hbjson"
gbxml = Path(a.out) / f"{a.name}.xml"
hbjson.write_text(json.dumps(model.to_dict()), encoding="utf-8")
gbxml.write_text(xml, encoding="utf-8")
print("HBJSON:", hbjson)
print("gbXML:", gbxml)

for n, s in report:
    print(f"  {n:45s} {s}")
ext = sum(1 for r in hb_rooms for f in r.faces if f.boundary_condition == bcs.outdoors and isinstance(f.type, Wall))
shared = sum(1 for r in hb_rooms for f in r.faces if f.boundary_condition.name == "Surface")
print(f"rooms {len(hb_rooms)}, exterior walls {ext}, shared surfaces {shared}, windows {sum(len(f.apertures) for r in hb_rooms for f in r.faces)}")

# PNG preview (top view)
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Polygon as MPoly
fig, ax = plt.subplots(figsize=(9, 9))
for k, room in enumerate(hb_rooms):
    fl = [f for f in room.faces if f.type.name == "Floor"][0]
    xy = [(p.x, p.y) for p in fl.geometry.boundary]
    c = "#cccccc" if not room.user_data["conditioned"] else plt.cm.tab20(k % 20)
    ax.add_patch(MPoly(xy, closed=True, fc=c, ec="k", alpha=0.7))
    cx = sum(p[0] for p in xy) / len(xy); cy = sum(p[1] for p in xy) / len(xy)
    ax.text(cx, cy, f"{room.display_name.split(' / ')[0]}\n{room.floor_area:.1f} m²", ha="center", va="center", fontsize=8)
    for f in room.faces:
        for ap_ in f.apertures:
            b = ap_.geometry.boundary
            ax.plot([b[0].x, b[1].x], [b[0].y, b[1].y], color="deepskyblue", lw=3)
ax.autoscale(); ax.set_aspect("equal"); ax.set_title("Rooms detected from DXF (grey = unconditioned, blue = windows)")
ax.set_xlabel("m"); ax.set_ylabel("m")
fig.savefig(f"{a.out}/{a.name}.png", dpi=110, bbox_inches="tight")
print("PNG:", f"{a.out}/{a.name}.png")
