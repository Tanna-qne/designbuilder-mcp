"""Explicit geometry trial on one complete single-label view. No simulation export."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from shapely.geometry import Polygon, box
from shapely.geometry.polygon import orient
from shapely.ops import unary_union


def walls(poly):
    points = list(orient(poly).exterior.coords)
    for (x,y),(u,v) in zip(points, points[1:]):
        if x == u and abs(y-v) >= .5:
            yield 0, x, min(y,v), max(y,v), v>y
        if y == v and abs(x-u) >= .5:
            yield 1, y, min(x,u), max(x,u), u<x


def centre_lines(polys):
    # Extend only the overlapping part of opposing walls, never across a third room.
    extra = [[] for _ in polys]
    for i, p in enumerate(polys):
        for axis, a, low, high, positive in walls(p):
            if not positive:
                continue
            for j, q in enumerate(polys):
                if i == j:
                    continue
                for other, b, start, end, facing in walls(q):
                    lo, hi = max(low,start), min(high,end)
                    if facing or axis!=other or not .06 <= b-a <= .32 or hi-lo < .5:
                        continue
                    def strip(x, y):
                        return box(lo,x,hi,y) if axis else box(x,lo,y,hi)
                    gap = strip(a,b)
                    if any(gap.intersection(r).area>1e-8 for r in polys):
                        continue
                    mid = round((a+b)/2,4)
                    extra[i].append(strip(a,mid))
                    extra[j].append(strip(mid,b))
    extended = []
    for p, strips in zip(polys, extra):
        shape = unary_union([p]+strips).simplify(.0001)
        if (shape.geom_type!="Polygon" or shape.interiors or not shape.is_valid
                or shape.area > p.area*1.15):
            raise ValueError("Uncertain wall gap")
        extended.append(shape)
    total = unary_union(extended)
    if total.geom_type!="Polygon" or abs(total.area-sum(p.area for p in extended))>1e-6:
        raise ValueError("Disconnected or overlapping draft")
    return extended


def plan_for(data, number=1, height=3.):
    if not math.isfinite(height) or height<=0 or not 1<=number<=len(data["views"]):
        raise ValueError("Invalid height or view")
    view = data["views"][number-1]
    local = view.get("calibration")
    if local is None and len(data["views"])==1 and not data.get("scale_unconfirmed",True):
        local = data.get("calibration")
    if (not local or local["state"]!="supported" or local["metres_per_unit"]!=data["scale"]
            or data.get("calibration",{}).get("metres_per_unit") not in (None,data["scale"])):
        raise ValueError("Independent local scale evidence required")
    rooms = view["rooms"]
    if (view.get("unassigned") or view.get("total_labels",len(rooms))!=len(rooms)
            or view.get("lost_contours")):
        raise ValueError("Unaccounted room evidence")
    if (len(rooms)<2 or view.get("cuts") or any(len(r["labels"])!=1 or r["holes"] for r in rooms)):
        raise ValueError("Ambiguous room boundaries")
    x0, y0 = view["bounds"][:2]
    raw = [Polygon([(round(x-x0,4),round(y-y0,4)) for x,y in r["ring"]]).simplify(.0001)
           for r in rooms]
    if any(not p.is_valid or p.area<1.6 for p in raw):
        raise ValueError("Invalid net contour")
    zones = [dict(name=f"Zone_{i:03}", label=r["labels"][0], net_m2=p.area,
                  polygon=list(q.exterior.coords)[:-1])
             for i,(r,p,q) in enumerate(zip(rooms,raw,centre_lines(raw)),1)]
    return dict(name="CAD_Draft", geometry_only=True, unfenestrated_draft=True,
                review_only=True, origin=[x0,y0], view=number,
                floors=[dict(label="F01",level=0,height=height,rooms=zones)])


def verify(model, plan):
    rooms = model["rooms"]
    if len(rooms)!=len(plan["floors"][0]["rooms"]):
        raise ValueError("Room count changed")
    from cad_room_topology import adjacent
    expected = {r["name"]:Polygon(r["polygon"]) for r in plan["floors"][0]["rooms"]}
    topology = adjacent(expected)
    if (len(expected)!=len(rooms) or topology["overlaps"]
            or set(expected)!={r.get("identifier") for r in rooms}):
        raise ValueError("Room identifiers or geometry changed")
    links = {}
    for r in rooms:
        for f in r["faces"]:
            bc = f["boundary_condition"]
            if bc["type"]=="Surface" and f["face_type"]=="Wall":
                face, room = bc["boundary_condition_objects"]
                key = f["identifier"],r["identifier"]
                if key in links:
                    raise ValueError("Duplicate wall")
                links[key] = (face,room)
    if not links or any(k[1]==v[1] or links.get(v)!=k for k,v in links.items()):
        raise ValueError("Missing or asymmetric shared walls")
    pairs = {tuple(sorted((k[1], v[1]))) for k,v in links.items()}
    if pairs!=set(topology["contacts"]):
        raise ValueError("Shared walls disagree with 2D room contacts")
    return dict(zones=len(rooms), shared_faces=len(links)//2, neighbours=sorted(pairs))


def build(data, output, number=1, height=3.):
    if output.exists():
        raise FileExistsError(output)
    plan = plan_for(data, number, height)
    output.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as td:
        temp = Path(td)
        source = temp/"plan.json"
        source.write_text(json.dumps(plan,ensure_ascii=False),"utf8")
        tool = Path(__file__).resolve().parents[1]/"cad_zones.py"
        proc = subprocess.run([sys.executable,str(tool),str(source),td],capture_output=True,timeout=120)
        if proc.returncode:
            raise ValueError(proc.stderr.decode("utf8","replace")[-500:])
        hb = json.loads((temp/"geometry.json").read_text("utf8"))
        report = verify(hb, plan)
        view = data["views"][number-1]
        payload = json.dumps(data,ensure_ascii=False,sort_keys=True,allow_nan=False).encode("utf8")
        report.update(review_only=True,view=number,height=height,
                      calibration=view.get("calibration") or data["calibration"],
                      input_sha256=hashlib.sha256(payload).hexdigest())
        ready = temp/"checked"
        ready.mkdir()
        for name in ("plan.json","geometry.json","zones.json"):
            content = (temp/name).read_bytes()
            json.loads(content)
            (ready/name).write_bytes(content)
        (ready/"checks.json").write_text(json.dumps(report,indent=2),"utf8")
        if output.exists():
            raise FileExistsError(output)
        ready.rename(output)
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--view",type=int,default=1)
    parser.add_argument("--height",type=float,default=3.)
    args = parser.parse_args()
    print(build(json.loads(args.source.read_text("utf8")),args.output,args.view,args.height))
