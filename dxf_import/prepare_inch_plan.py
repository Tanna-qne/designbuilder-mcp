"""Prepare an inch-based, orthogonal A-WALL/A-GLAZ/A-DOOR concept plan."""
import collections
import json
import re
import argparse
import subprocess
import sys
from pathlib import Path

import ezdxf


def xy(v):
    return [round(v.x * .0254, 5), round(v.y * .0254, 5)]


def prepare(source, out):
    doc = ezdxf.readfile(source)
    if doc.units != 1:
        raise ValueError("This profile requires DXF inches")
    m = doc.modelspace()
    if "SKIP" not in doc.layers:
        doc.layers.new("SKIP")
    arcs = list(m.query('ARC[layer=="A-DOOR"]'))
    spans = collections.defaultdict(list)
    doors, windows = [], []
    for e in m:
        layer = e.dxf.layer
        if layer == 'A-AREA-IDEN' and e.dxftype() in ('TEXT', 'MTEXT'):
            label = e.dxf.text.strip()
            if 'sq ft' in label.lower() or re.match(r"^\d+['′]", label):
                e.dxf.layer = "SKIP"
        if e.dxftype() != 'LINE' or layer not in ('A-GLAZ', 'A-DOOR'):
            continue
        a, b = e.dxf.start, e.dxf.end
        if layer == 'A-DOOR':
            jamb = next(([xy(c.dxf.center), xy(other)] for c in arcs
                          for leaf, other in ((c.start_point, c.end_point), (c.end_point, c.start_point))
                          for p, t in ((a, b), (b, a))
                          if (p - c.dxf.center).magnitude < .01 and (t - leaf).magnitude < .01), None)
            if jamb:
                doors.append(dict(kind="swing", ends=jamb))
                e.dxf.layer = "SKIP"
            else:
                doors.append(dict(kind="line", ends=[xy(a), xy(b)]))
                if (a-b).magnitude * .0254 < 2:
                    e.dxf.layer = "SKIP"
            continue
        p, t = sorted((xy(a), xy(b)))
        if p[0] != t[0] and p[1] != t[1]:
            raise ValueError("Oblique glazing requires another profile")
        i = int(p[0] == t[0])
        spans[i, p[i], t[i]].append((p[1-i], [p,t]))
    for group in spans.values():
        group.sort()
        if len(group) != 3 or group[-1][0] - group[0][0] > .4:
            raise ValueError("Ambiguous triple-line glazing")
        windows.append(group[1][1])
    out.mkdir(parents=True, exist_ok=True)
    (out/"openings.json").write_text(json.dumps(dict(units="m", doors=doors,
        windows=windows), indent=2), encoding="utf8")
    doc.saveas(out/"clean.dxf")


def export_home(out, height):
    """Run only for a residential plan. Preserve the wall-face estimates."""
    from shapely import set_precision
    from shapely.geometry import Polygon
    here = Path(__file__).resolve().parent
    subprocess.run([sys.executable, here/"dxf_rooms.py", out/"clean.dxf", "--private",
                    "--label", "A-AREA-IDEN", "--bridge", "A-GLAZ,A-DOOR", "--out", out], check=True)
    raw = out/"rooms.json"
    data = json.loads(raw.read_text(encoding="utf8"))
    uses = []
    for r in data["rooms"]:
        plan = Polygon(r["polygon_m"], r.get("holes_m") or None)
        shape = set_precision(plan, .01)
        if (shape.is_empty or shape.geom_type != "Polygon" or not shape.is_valid
                or len(plan.interiors) != len(shape.interiors)
                or abs(plan.area - shape.area) > min(.1, .01 * plan.area)):
            raise ValueError(f"Unsafe 1 cm vertex snap in {r['name']}")
        r["polygon_m"] = list(shape.exterior.coords)[:-1]
        r["holes_m"] = [list(h.coords)[:-1] for h in shape.interiors]
        r["model_area_m2"] = round(shape.area, 5)
        use = "無空調" if "GARAGE" in r["name"].upper() else "住宅"
        uses.extend(["--set", f"{r['name']}={use}"])
    snapped = out/"aligned.json"
    snapped.write_text(json.dumps(data, indent=2), encoding="utf8")
    subprocess.run([sys.executable, here/"rooms_to_gbxml.py", snapped, "--height", str(height),
                    "--wwr", "0", "--openings", out/"openings.json", "--out", out, *uses], check=True)
    subprocess.run([sys.executable, here/"check_gbxml.py", out/"dxf_model.xml"], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--home-height", type=float, help="also export residential gbXML, floor height in m")
    args = parser.parse_args()
    if args.source.resolve() == (args.out/"clean.dxf").resolve():
        parser.error("Write output to a separate folder")
    prepare(args.source, args.out)
    if args.home_height is not None:
        export_home(args.out, args.home_height)
