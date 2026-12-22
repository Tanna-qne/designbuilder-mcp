"""Recover net room faces when closed double-line walls fail centre-line matching."""
import math
from collections import Counter
from pathlib import Path

import ezdxf
from shapely import build_area, coverage_is_valid
from shapely.errors import GEOSException
from shapely.geometry import LineString, Point, box
from shapely.ops import polygonize_full, unary_union


def net_faces(lines, minimum):
    """Metres in/out. Reject open, crossing or ambiguous rings instead of repairing them."""
    if not lines:
        return None
    network = unary_union(lines)
    _, cuts, dangling, invalid = polygonize_full(network)
    if any(not g.is_empty for g in (cuts, dangling, invalid)):
        return None
    degree = Counter()
    for line in getattr(network, "geoms", [network]):
        degree.update((line.coords[0], line.coords[-1]))
    if any(n != 2 for n in degree.values()):
        return None
    walls = build_area(network)
    if walls.is_empty or not walls.is_valid or walls.geom_type not in ("Polygon", "MultiPolygon"):
        return None
    if not walls.boundary.equals(network):
        return None
    # Enclosed free space, including possible wall islands. The exterior is not a room.
    a, b, c, d = walls.bounds
    extent = box(a - 1, b - 1, c + 1, d + 1)
    space = extent.difference(walls)
    inside = [p for p in getattr(space, "geoms", [space]) if not p.intersects(extent.boundary)]
    kept = [p for p in inside if p.area >= minimum]
    # Single outline drawings and wall-like voids alone are insufficient evidence.
    if len(kept) < 2 or not any(p.buffer(-.35).area > 0 for p in kept):
        return None
    if walls.area > sum(p.area for p in inside):
        return None
    if any(p.geom_type != "Polygon" or not p.is_valid for p in kept) or not coverage_is_valid(kept):
        return None
    kept.sort(key=lambda p: (-p.centroid.y, p.centroid.x))
    return kept, [p for p in inside if p.area < minimum]


def recover(source, settings, prior_error):
    """Retry only topology failures in automatically classified, straight plan linework."""
    reasons = ("Overlapping rooms ", "changed during boundary reconstruction",
               "split or lost during wall matching", "Invalid room after stroke compensation",
               "Invalid wall topology before simplification")
    if not any(reason in prior_error for reason in reasons):
        return None
    if set(settings.get("manual_keys", [])) - {"scale", "min_area"}:
        return None
    exact = settings.get("exact_layers", {})
    if not exact.get("wall"):
        return None
    scale = settings["scale"]
    minimum = settings.get("min_area", 1.5)
    if not math.isfinite(minimum) or minimum <= 0:
        return None
    lines, labels, zs = [], [], set()
    for e in ezdxf.readfile(Path(source), encoding=settings.get("encoding")).modelspace():
        kind = e.dxftype()
        if kind == "INSERT":
            return None
        if kind in ("TEXT", "MTEXT") and e.dxf.layer in exact.get("label", []):
            t = e.plain_text().strip()
            x, y, *_ = e.dxf.insert
            if t:
                labels.append((t, Point(x * scale, y * scale)))
        if e.dxf.layer not in exact["wall"]:
            continue
        if kind == "LINE":
            points = [e.dxf.start, e.dxf.end]
        elif kind == "LWPOLYLINE" and not e.has_arc and not e.has_width:
            points = list(e.vertices_in_wcs())
            if e.closed:
                points += points[:1]
        else:
            return None
        zs.update(round(p.z * scale, 6) for p in points)
        if len(zs) > 1 or len(points) < 2:
            return None
        line = LineString([(p.x * scale, p.y * scale) for p in points])
        if not line.is_valid or line.length == 0:
            return None
        lines.append(line)
    try:
        result = net_faces(lines, minimum)
    except GEOSException:
        return None
    if result is None:
        return None
    kept, small = result

    def ring(r):
        return [[x, y] for x, y in list(r.coords)[:-1]]

    rooms = []
    for i, p in enumerate(kept, 1):
        names = [t for t, pt in labels if p.covers(pt)]
        rooms.append(dict(name=" / ".join(names) or f"Room_{i}", labels=names,
                          area_m2=round(p.area, 5), model_area_m2=round(p.area, 5),
                          source_polygon_m=ring(p.exterior), polygon_m=ring(p.exterior),
                          holes_m=[ring(r) for r in p.interiors]))
    return dict(rooms=rooms, scale=scale, reconstruction="net_faces",
                original_error=prior_error.splitlines()[-1], min_area_m2=minimum,
                small_faces=[dict(area_m2=p.area, bounds_m=p.bounds) for p in small],
                unassigned_blocks=[])
