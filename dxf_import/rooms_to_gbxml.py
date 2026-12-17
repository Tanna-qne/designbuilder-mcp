"""rooms.json -> honeybee model -> HBJSON + gbXML (for IES VE import) + PNG preview.

- Rooms whose name matches --outdoor (deck, porch...) are dropped.
- Rooms matching --unconditioned (garage...) are kept but get no HVAC.
- Each room polygon is extruded to --height; adjacent walls are matched so
  interior walls become shared surfaces (what IES / gbXML needs).
- Windows: --wwr on exterior walls (placeholder until window detection is added).
"""
import argparse, json, re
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
ap.add_argument("--outdoor", default=r"DECK|PORCH|COVERED|BALCONY|闃冲彴|闇插彴")
ap.add_argument("--unconditioned", default=r"GARAGE|杞﹀簱|璁惧")
ap.add_argument("--name", default="dxf_model")
ap.add_argument("--program", default="Generic Office Program")
ap.add_argument("--out", default="out")
a = ap.parse_args()

data = json.load(open(a.rooms_json))
hb_rooms, report = [], []
for i, r in enumerate(data["rooms"]):
    if re.search(a.outdoor, r["name"], re.I):
        report.append((r["name"], "skipped (outdoor)"))
        continue
    pts = [Point3D(x, y, 0) for x, y in r["polygon_m"]]
    hole_pts = [[Point3D(x, y, 0) for x, y in h] for h in r.get("holes_m", [])]
    label = r["labels"][0] if r["labels"] else r["name"]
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
    room.user_data = {"conditioned": cond, "labels": r["labels"]}
    hb_rooms.append(room)
    report.append((r["name"], f"{room.floor_area:.1f} m2, {'conditioned' if cond else 'unconditioned'}"))

# merge wall pieces that are in the same plane, then match shared walls
for room in hb_rooms:
    try:
        room.merge_coplanar_faces(0.01, 1)
    except Exception:
        pass
Room.intersect_adjacency(hb_rooms, 0.01)
Room.solve_adjacency(hb_rooms, 0.01)

# windows on exterior walls
for room in hb_rooms:
    for f in room.faces:
        if isinstance(f.type, Wall) and f.boundary_condition == bcs.outdoors \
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

hbjson = f"{a.out}/{a.name}.hbjson"
json.dump(model.to_dict(), open(hbjson, "w"))
print("HBJSON:", hbjson)
print("model check:", model.check_all(raise_exception=False) or "OK")

# gbXML via OpenStudio
try:
    from honeybee_openstudio.writer import model_to_gbxml
    xml = model_to_gbxml(model)
    open(f"{a.out}/{a.name}.xml", "w", encoding="utf-8").write(xml)
    print("gbXML:", f"{a.out}/{a.name}.xml")
except Exception as ex:
    print("gbXML export failed:", repr(ex))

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
    ax.text(cx, cy, f"{room.display_name.split(' / ')[0]}\n{room.floor_area:.1f} m虏", ha="center", va="center", fontsize=8)
    for f in room.faces:
        for ap_ in f.apertures:
            b = ap_.geometry.boundary
            ax.plot([b[0].x, b[1].x], [b[0].y, b[1].y], color="deepskyblue", lw=3)
ax.autoscale(); ax.set_aspect("equal"); ax.set_title("Rooms detected from DXF (grey = unconditioned, blue = windows)")
ax.set_xlabel("m"); ax.set_ylabel("m")
fig.savefig(f"{a.out}/{a.name}.png", dpi=110, bbox_inches="tight")
print("PNG:", f"{a.out}/{a.name}.png")

