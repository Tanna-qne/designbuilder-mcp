"""CAD (DXF) -> IES VE (.gem) + gbXML (.xml) + clean underlay DXF.

Two modes, automatically chosen (--mode auto):
  A. rooms: closed room polylines on IES_ROOMS (or IES_F1, IES_F2, ...).
            100% reliable on any messy mainland CAD after a quick BO pass.
  B. walls: direct drop without prep. Best-effort room detection from wall lines
            AND always exports <name>_clean_underlay.dxf for IES VE Attach/ConstructDXF.

Never refuses/holds output: always exports what it found plus a clear Chinese summary.
Runs 100% offline. Nothing leaves your computer.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

import ezdxf
from ezdxf.math import Vec3
from shapely import set_precision
from shapely.geometry import LineString, MultiPolygon, Point, Polygon
from shapely.ops import unary_union

warnings.filterwarnings("ignore", category=UserWarning)

UNIT_SCALES = {
    "mm": 0.001,
    "cm": 0.01,
    "m": 1.0,
    "in": 0.0254,
    "ft": 0.3048,
}
INSUNITS_MAP = {
    1: "in",
    2: "ft",
    4: "mm",
    5: "cm",
    6: "m",
}

CLUTTER_LAYER_RE = re.compile(
    r"DIM|AXIS|GRID|FURN|HATCH|DEFPOINTS|ANNO|DOTE|TITLE|BORDER|FRAME|"
    r"TEXT|NOTE|SYMB|MARK|ELEV|LEVEL|LEADER|TABLE|VIEW|XREF.*S-FOOTER|"
    r"标高|轴线|尺寸|标注|家具|填充|图框|表格|详图|索引|文字|注释|设备|管道|电气",
    re.I,
)
CLUTTER_TYPES = {"DIMENSION", "LEADER", "MLEADER", "HATCH", "SOLID", "POINT", "ATTDEF", "WIPEOUT"}
FLOOR_LAYER_RE = re.compile(r"^(?:IES[_\-\s]*)?F(\d+)(?:[_\-\s].*)?$|^IES[_\-\s]*(\d+)F?$", re.I)

# Patterns for skipping non-room text (dimensions, door/window tags, elevations, notes)
SKIP_TEXT_PATTERNS = [
    re.compile(r"^[\d'\"′″\s×xX*.,\-+±/()]+$"),  # pure numbers / dims like 13'8 x 14'
    re.compile(r"^[+-±]?\d+\.\d{2,3}$"),  # elevations like ±0.000, 3.600
    re.compile(r"^[MCJLC]\d{3,4}[A-Za-z]?$", re.I),  # Chinese door/window tags M1021, C1518
    re.compile(r"^\d{4}\s*(XO|OX|SH|DH|FX|PW|O\.H\.|S\.G\.D\.)?.*$", re.I),  # US tags 5050 XO
    re.compile(r"^\d+[\s\-]*[A-Z]$"),  # axis bubbles
    re.compile(r"^(NOTE|NOTES|SEE\s|SCALE|TYP\.?|MIN\.?|MAX\.?|说明|注：|比例)", re.I),
]


@dataclass
class RoomPoly:
    floor: str
    floor_idx: int
    z_m: float
    name: str
    labels: List[str]
    polygon_m: Polygon  # 2D polygon in meters (may have interiors)
    raw_area_m2: float
    conditioned: bool = True
    room_id: str = ""
    warnings: List[str] = field(default_factory=list)


def _clean_text(raw: str) -> str:
    s = raw.replace("%%u", "").replace("%%U", "").replace("%%d", "°").replace("%%p", "±")
    s = re.sub(r"\\P", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _is_room_label(s: str) -> bool:
    if not s or len(s) > 40:
        return False
    for pat in SKIP_TEXT_PATTERNS:
        if pat.match(s):
            return False
    # skip long English drafting sentences (e.g., "PROVIDE 20 MIN. DOOR")
    if len(s.split()) >= 5 and re.search(r"[A-Za-z]", s):
        return False
    return True


def _layer_matches(layer: str, keys: Sequence[str]) -> bool:
    lu = layer.upper()
    return any(k.upper() in lu for k in keys if k)


def _to_largest_poly(geom) -> Optional[Polygon]:
    if geom is None or geom.is_empty:
        return None
    if isinstance(geom, Polygon):
        return geom
    if isinstance(geom, MultiPolygon):
        return max(geom.geoms, key=lambda g: g.area)
    if hasattr(geom, "geoms"):
        polys = [g for g in geom.geoms if isinstance(g, Polygon)]
        if polys:
            return max(polys, key=lambda g: g.area)
    return None


def _entity_to_closed_poly(e) -> Optional[Polygon]:
    t = e.dxftype()
    pts = None
    if t == "LWPOLYLINE":
        if e.closed or (len(e) >= 3 and Vec3(e[0][:2]).distance(Vec3(e[-1][:2])) < 1e-3):
            pts = [(p[0], p[1]) for p in e.get_points("xy")]
    elif t == "POLYLINE":
        verts = [(v.dxf.location.x, v.dxf.location.y) for v in e.vertices]
        if len(verts) >= 3 and (e.is_closed or Vec3(verts[0]).distance(Vec3(verts[-1])) < 1e-3):
            pts = verts
    if not pts or len(pts) < 3:
        return None
    poly = Polygon(pts)
    if not poly.is_valid:
        poly = poly.buffer(0)
    return _to_largest_poly(poly)


def _entity_to_lines(e) -> List[LineString]:
    t = e.dxftype()
    if t == "LINE":
        s, en = e.dxf.start, e.dxf.end
        if (s - en).magnitude < 1e-6:
            return []
        return [LineString([(s.x, s.y), (en.x, en.y)])]
    if t == "LWPOLYLINE":
        pts = [(p[0], p[1]) for p in e.get_points("xy")]
        if e.closed and len(pts) >= 2:
            pts.append(pts[0])
        return [LineString(pts)] if len(pts) >= 2 else []
    if t == "POLYLINE":
        pts = [(v.dxf.location.x, v.dxf.location.y) for v in e.vertices]
        if e.is_closed and len(pts) >= 2:
            pts.append(pts[0])
        return [LineString(pts)] if len(pts) >= 2 else []
    return []


def _iter_entities(msp) -> Iterable:
    """Iterate modelspace entities and expand INSERT blocks one level deep."""
    for e in msp:
        if e.dxftype() == "INSERT":
            try:
                for ve in e.virtual_entities():
                    yield ve
            except Exception:
                continue
        else:
            yield e


def _detect_units(doc, override: str) -> Tuple[str, float, str]:
    if override != "auto":
        return override, UNIT_SCALES[override], "manual"
    ins = doc.header.get("$INSUNITS", 0)
    unit = INSUNITS_MAP.get(ins)
    if unit:
        return unit, UNIT_SCALES[unit], f"$INSUNITS={ins}"
    # fallback heuristic from extents
    from ezdxf import bbox
    try:
        ext = bbox.extents(doc.modelspace())
        span = max(ext.size.x, ext.size.y)
        if span > 1000:
            return "mm", 0.001, "extents heuristic"
        if span > 100:
            return "cm", 0.01, "extents heuristic"
    except Exception:
        pass
    return "m", 1.0, "default"


def _collect_labels(entities, label_keys: Sequence[str]) -> List[Tuple[str, Point]]:
    labels: List[Tuple[str, Point]] = []
    for e in entities:
        if e.dxftype() not in ("TEXT", "MTEXT"):
            continue
        layer = e.dxf.layer
        if label_keys:
            if not _layer_matches(layer, label_keys):
                continue
        else:
            # skip obvious drafting clutter layers when searching broadly
            if re.search(r"ANNO|DIM|AXIS|GRID|DEFPOINTS|TITLE|BORDER|表格|尺寸|轴线|图框|说明", layer, re.I):
                continue
        try:
            raw = e.dxf.text if e.dxftype() == "TEXT" else e.plain_text()
            s = _clean_text(raw)
            if not _is_room_label(s):
                continue
            ins = e.dxf.insert
            labels.append((s, Point(ins.x, ins.y)))
        except Exception:
            continue
    return labels


def _parse_floor_layer(layer: str) -> Optional[int]:
    m = FLOOR_LAYER_RE.match(layer.strip())
    if not m:
        return None
    num = m.group(1) or m.group(2)
    return int(num) if num else None


def _snap_rooms_to_centerlines(polys: List[Polygon], snap_gap_m: float, clip_outline: Optional[Polygon] = None) -> List[Polygon]:
    """Grow room polygons slightly so wall-thickness gaps meet cleanly at wall centerlines."""
    if len(polys) < 2 or snap_gap_m <= 0:
        return polys
    # check if adjacent rooms already touch within 0.03 m
    min_gap = float("inf")
    for i in range(len(polys)):
        for j in range(i + 1, len(polys)):
            d = polys[i].distance(polys[j])
            if 0.001 < d < min_gap:
                min_gap = d
    if min_gap == float("inf") or min_gap < 0.03 or min_gap > snap_gap_m:
        return polys

    half_gap = snap_gap_m / 2.0
    bound = clip_outline if clip_outline is not None else unary_union(polys).buffer(half_gap + 0.02, join_style=2)
    # trim outer halo so exterior walls don't needlessly bloat when single-sided
    if clip_outline is None:
        raw_hull = unary_union(polys).buffer(snap_gap_m * 0.55, join_style=2).buffer(-snap_gap_m * 0.55, join_style=2)
        bound = raw_hull

    grown = list(polys)
    step = min(0.02, half_gap / 4.0)
    steps = max(1, int(round(half_gap / step)))
    for _ in range(steps):
        for k in range(len(grown)):
            others = unary_union([g for j, g in enumerate(grown) if j != k])
            cand = grown[k].buffer(step, join_style=2).intersection(bound).difference(others)
            best = _to_largest_poly(cand)
            if best is not None and best.area > 0.05:
                grown[k] = best
    return [set_precision(g, 0.005) for g in grown]


def _scale_poly(poly: Polygon, scale: float) -> Polygon:
    ext = [(x * scale, y * scale) for x, y in poly.exterior.coords]
    ints = [[(x * scale, y * scale) for x, y in r.coords] for r in poly.interiors]
    out = Polygon(ext, ints)
    if not out.is_valid:
        out = out.buffer(0)
    return _to_largest_poly(out) or out


def _pick_room_name(poly_draw: Polygon, labels: Sequence[Tuple[str, Point]], buf_draw: float, fallback: str) -> Tuple[str, List[str]]:
    test_poly = poly_draw.buffer(buf_draw)
    hits = [s for s, pt in labels if test_poly.contains(pt)]
    # deduplicate keeping order
    seen = set()
    uniq = []
    for h in hits:
        if h not in seen:
            seen.add(h)
            uniq.append(h)
    return (" / ".join(uniq) if uniq else fallback), uniq


def _extract_mode_a(
    entities: List,
    room_keys: Sequence[str],
    label_keys: Sequence[str],
    scale: float,
    height_m: float,
    min_area_m2: float,
    snap_wall_mm: float,
    base_floor_idx: int,
) -> List[RoomPoly]:
    """Mode A: closed polylines on IES_ROOMS or multi-floor IES_F1 / IES_F2 ... layers."""
    floor_groups: dict[int, List[Polygon]] = {}
    for e in entities:
        layer = e.dxf.layer
        fnum = _parse_floor_layer(layer)
        if fnum is not None:
            poly = _entity_to_closed_poly(e)
            if poly is not None and poly.area * scale * scale >= min_area_m2:
                floor_groups.setdefault(fnum, []).append(poly)
        elif _layer_matches(layer, room_keys):
            poly = _entity_to_closed_poly(e)
            if poly is not None and poly.area * scale * scale >= min_area_m2:
                floor_groups.setdefault(base_floor_idx, []).append(poly)

    if not floor_groups:
        return []

    labels = _collect_labels(entities, label_keys)
    results: List[RoomPoly] = []
    for order, fidx in enumerate(sorted(floor_groups.keys())):
        raw_polys = floor_groups[fidx]
        # sort deterministically: top-to-bottom, left-to-right
        raw_polys = sorted(raw_polys, key=lambda p: (-p.centroid.y, p.centroid.x))
        polys_m = [_scale_poly(p, scale) for p in raw_polys]
        raw_areas = [p.area for p in polys_m]
        snapped_m = _snap_rooms_to_centerlines(polys_m, snap_wall_mm / 1000.0)
        z_m = (fidx - min(floor_groups.keys())) * height_m if len(floor_groups) > 1 else (base_floor_idx - 1) * height_m
        buf_draw = 0.15 / scale
        for i, (pd, pm, ra) in enumerate(zip(raw_polys, snapped_m, raw_areas), start=1):
            name, hits = _pick_room_name(pd, labels, buf_draw, f"Room_{i}")
            results.append(
                RoomPoly(
                    floor=f"F{fidx}",
                    floor_idx=fidx,
                    z_m=z_m,
                    name=name,
                    labels=hits,
                    polygon_m=pm,
                    raw_area_m2=ra,
                )
            )
    return results


def _write_clean_underlay(
    out_path: Path,
    walls: Sequence[LineString],
    openings: Sequence[LineString],
    labels: Sequence[Tuple[str, Point]],
    scale: float,
) -> Tuple[int, int]:
    """Write a minimal meter-unit DXF underlay for IES VE Attach DXF / ConstructDXF."""
    all_pts = []
    for ls in walls:
        all_pts.extend(ls.coords)
    for ls in openings:
        all_pts.extend(ls.coords)
    if all_pts:
        ox = min(p[0] for p in all_pts)
        oy = min(p[1] for p in all_pts)
    else:
        ox, oy = 0.0, 0.0

    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 6  # meters
    msp = doc.modelspace()
    doc.layers.add("01_WALLS", color=7)
    doc.layers.add("02_OPENINGS", color=5)
    doc.layers.add("03_ROOM_NAMES", color=3)

    def xform(x: float, y: float) -> Tuple[float, float]:
        return ((x - ox) * scale, (y - oy) * scale)

    count = 0
    for ls in walls:
        pts = [xform(x, y) for x, y in ls.coords]
        if len(pts) >= 2:
            msp.add_lwpolyline(pts, dxfattribs={"layer": "01_WALLS"})
            count += 1
    for ls in openings:
        pts = [xform(x, y) for x, y in ls.coords]
        if len(pts) >= 2:
            msp.add_lwpolyline(pts, dxfattribs={"layer": "02_OPENINGS"})
            count += 1
    for text, pt in labels:
        x, y = xform(pt.x, pt.y)
        t = msp.add_text(text, height=0.25, dxfattribs={"layer": "03_ROOM_NAMES"})
        t.set_placement((x, y))
        count += 1

    doc.saveas(out_path)
    return count, len(labels)


def _extract_mode_b(
    entities: List,
    wall_keys: Sequence[str],
    bridge_keys: Sequence[str],
    label_keys: Sequence[str],
    scale: float,
    floor_idx: int,
    height_m: float,
    close_mm: float,
    min_area_m2: float,
    wall_max_mm: float = 250.0,
) -> Tuple[List[RoomPoly], List[LineString], List[LineString], List[Tuple[str, Point]], str]:
    """Mode B: best-effort room detection from wall/opening linework."""
    walls, bridges, fallback_lines = [], [], []
    for e in entities:
        layer = e.dxf.layer
        ls = _entity_to_lines(e)
        if not ls:
            continue
        if _layer_matches(layer, wall_keys):
            walls.extend(ls)
        elif _layer_matches(layer, bridge_keys):
            bridges.extend(ls)
        elif e.dxftype() not in CLUTTER_TYPES and not CLUTTER_LAYER_RE.search(layer):
            fallback_lines.extend(ls)

    note = ""
    if not walls:
        walls = fallback_lines
        note = "未找到明确的墙图层，已改用所有非标注线条尝试识别"

    labels = _collect_labels(entities, label_keys)
    if not walls:
        return [], walls, bridges, labels, "图纸里没有找到可用线条"

    line_buf_draw = 0.025 / scale  # 25 mm half-thickness
    close_draw = (close_mm / 1000.0) / scale
    wall_max_draw = (wall_max_mm / 1000.0) / scale

    mass = unary_union([g.buffer(line_buf_draw, cap_style=2, join_style=2) for g in walls + bridges])
    closed = mass.buffer(close_draw, join_style=2).buffer(-close_draw, join_style=2)
    geoms = list(closed.geoms) if isinstance(closed, MultiPolygon) else [closed]
    footprint = max(geoms, key=lambda g: g.area)

    holes: List[Polygon] = []
    for g in geoms:
        for ring in g.interiors:
            p = Polygon(ring).difference(closed)
            bp = _to_largest_poly(p)
            if bp is not None and bp.area * scale * scale >= min_area_m2:
                holes.append(bp)

    if not holes:
        return [], walls, bridges, labels, "墙线没有围成闭合空间（请使用模式 A 在 CAD 里点房间框，或导入精简底图）"

    holes = sorted(holes, key=lambda p: (-p.centroid.y, p.centroid.x))

    # Grow rooms into wall centerlines bounded by the outer footprint
    outline = Polygon(footprint.exterior)
    grown = list(holes)
    half_wall = wall_max_draw / 2.0
    step = max(half_wall / 8.0, 0.01 / scale)
    for _ in range(max(1, int(round(half_wall / step)))):
        for k in range(len(grown)):
            others = unary_union([g for j, g in enumerate(grown) if j != k])
            cand = grown[k].buffer(step, join_style=2).intersection(outline).difference(others)
            best = _to_largest_poly(cand)
            if best is not None:
                grown[k] = best

    snap_m = 0.005
    results: List[RoomPoly] = []
    buf_draw = 0.15 / scale
    for i, (h, g) in enumerate(zip(holes, grown), start=1):
        name, hits = _pick_room_name(h, labels, buf_draw, f"Room_{i}")
        pm = set_precision(_scale_poly(g, scale), snap_m)
        pm = _to_largest_poly(pm) or pm
        results.append(
            RoomPoly(
                floor=f"F{floor_idx}",
                floor_idx=floor_idx,
                z_m=(floor_idx - 1) * height_m,
                name=name,
                labels=hits,
                polygon_m=pm,
                raw_area_m2=h.area * scale * scale,
            )
        )
    return results, walls, bridges, labels, note


def _slug_ascii(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")
    return s[:20] if s else "Room"


def _build_honeybee_model(
    rooms: List[RoomPoly],
    model_name: str,
    height_m: float,
    wwr: float,
):
    from honeybee.boundarycondition import boundary_conditions as bcs
    from honeybee.facetype import Wall
    from honeybee.model import Model
    from honeybee.room import Room
    from honeybee.typing import clean_string
    from honeybee_energy.lib.programtypes import program_type_by_identifier
    from ladybug_geometry.geometry3d import Face3D, Point3D, Polyface3D

    hb_rooms = []
    for idx, rp in enumerate(rooms, start=1):
        ext_pts = [Point3D(x, y, rp.z_m) for x, y in list(rp.polygon_m.exterior.coords)[:-1]]
        if len(ext_pts) < 3:
            continue
        base = Face3D(ext_pts)
        if base.normal.z < 0:
            ext_pts = ext_pts[::-1]
        hole_pts = []
        for ring in rp.polygon_m.interiors:
            hp = [Point3D(x, y, rp.z_m) for x, y in list(ring.coords)[:-1]]
            if len(hp) >= 3:
                hf = Face3D(hp)
                if hf.normal.z < 0:
                    hp = hp[::-1]
                hole_pts.append(hp)
        try:
            base = Face3D(ext_pts, holes=hole_pts or None)
            pf = Polyface3D.from_offset_face(base, height_m)
        except Exception as ex:
            rp.warnings.append(f"3D 挤出失败: {ex}")
            continue

        short_label = _slug_ascii(rp.labels[0] if rp.labels else rp.name)
        rid = clean_string(f"{rp.floor}_{idx:02d}_{short_label}")[:48]
        room = Room.from_polyface3d(rid, pf)
        room.display_name = rp.name
        room.user_data = {
            "floor": rp.floor,
            "floor_idx": rp.floor_idx,
            "conditioned": rp.conditioned,
            "raw_area_m2": round(rp.raw_area_m2, 2),
        }
        rp.room_id = room.identifier
        try:
            room.merge_coplanar_faces(0.01, 1)
        except Exception:
            pass
        hb_rooms.append(room)

    if not hb_rooms:
        return None, []

    if len(hb_rooms) > 1:
        Room.intersect_adjacency(hb_rooms, 0.01)
        Room.solve_adjacency(hb_rooms, 0.01)

    if wwr > 0:
        for room in hb_rooms:
            for f in room.faces:
                if isinstance(f.type, Wall) and f.boundary_condition == bcs.outdoors:
                    if f.geometry.area / height_m >= 0.8:
                        try:
                            f.apertures_by_ratio(wwr, 0.01)
                        except Exception:
                            pass

    prog = program_type_by_identifier("Generic Office Program")
    for room in hb_rooms:
        if room.user_data["conditioned"]:
            room.properties.energy.program_type = prog
            room.properties.energy.add_default_ideal_air()

    model = Model(clean_string(model_name), hb_rooms, units="Meters", tolerance=0.01, angle_tolerance=1)
    return model, hb_rooms


def _export_gem(model, out_dir: Path, base_name: str) -> Optional[Path]:
    from honeybee_ies.writer import model_to_ies

    gem_name = f"{base_name}.gem"
    return model_to_ies(model, folder=str(out_dir), name=gem_name, shade_thickness=0.01, write_id_mapper=True)


def _export_gbxml(model, out_dir: Path, base_name: str) -> Optional[Path]:
    from honeybee_openstudio.writer import model_to_gbxml

    xml_path = out_dir / f"{base_name}.xml"
    xml_str = model_to_gbxml(model)
    xml_path.write_text(xml_str, encoding="utf-8")
    return xml_path


def _write_csv(hb_rooms, out_path: Path, height_m: float) -> None:
    from honeybee.boundarycondition import boundary_conditions as bcs
    from honeybee.facetype import Wall

    cols = [
        "floor", "room_id", "name", "area_m2", "height_m", "volume_m3",
        "conditioned", "exterior_wall_m2", "window_m2",
    ]
    with out_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in hb_rooms:
            ext_area = sum(
                fc.geometry.area for fc in r.faces
                if isinstance(fc.type, Wall) and fc.boundary_condition == bcs.outdoors
            )
            win_area = sum(ap.geometry.area for fc in r.faces for ap in fc.apertures)
            w.writerow({
                "floor": r.user_data.get("floor", "F1"),
                "room_id": r.identifier,
                "name": r.display_name,
                "area_m2": round(r.floor_area, 2),
                "height_m": round(height_m, 2),
                "volume_m3": round(r.volume, 2),
                "conditioned": "Yes" if r.user_data.get("conditioned", True) else "No",
                "exterior_wall_m2": round(ext_area, 2),
                "window_m2": round(win_area, 2),
            })


def _write_preview_png(hb_rooms, out_path: Path, title: str) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Polygon as MPoly

    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    by_floor: dict[str, list] = {}
    for r in hb_rooms:
        by_floor.setdefault(r.user_data.get("floor", "F1"), []).append(r)
    floors = sorted(by_floor.keys(), key=lambda f: int(re.sub(r"\D", "", f) or "1"))

    fig, axes = plt.subplots(1, len(floors), figsize=(7.5 * len(floors), 7.5), squeeze=False)
    for ax, fl_name in zip(axes[0], floors):
        fl_rooms = by_floor[fl_name]
        for k, room in enumerate(fl_rooms):
            floor_faces = [fc for fc in room.faces if fc.type.name == "Floor"]
            if not floor_faces:
                continue
            xy = [(p.x, p.y) for p in floor_faces[0].geometry.boundary]
            color = "#d0d0d0" if not room.user_data.get("conditioned", True) else plt.cm.tab20(k % 20)
            ax.add_patch(MPoly(xy, closed=True, fc=color, ec="#222222", lw=0.9, alpha=0.72))
            for hole in (floor_faces[0].geometry.holes or []):
                hxy = [(p.x, p.y) for p in hole]
                ax.add_patch(MPoly(hxy, closed=True, fc="white", ec="#222222", lw=0.8))
            rp_2d = Polygon(xy).representative_point()
            cx, cy = rp_2d.x, rp_2d.y
            short = room.display_name.split(" / ")[0]
            if len(short) > 14:
                short = short[:14] + "…"
            ax.text(cx, cy, f"{short}\n{room.floor_area:.1f} m²", ha="center", va="center", fontsize=8)
            for fc in room.faces:
                for ap in fc.apertures:
                    b = ap.geometry.boundary
                    ax.plot([b[0].x, b[1].x], [b[0].y, b[1].y], color="#0096d6", lw=2.8)
        ax.autoscale()
        ax.set_aspect("equal")
        ax.set_title(f"{fl_name}  ({len(fl_rooms)} 间)")
        ax.set_xlabel("m")
        ax.set_ylabel("m")
    fig.suptitle(f"{title}（灰=无空调，蓝线=窗）", fontsize=11)
    fig.tight_layout()
    fig.savefig(out_path, dpi=120, bbox_inches="tight")
    plt.close(fig)


def _split_csv_arg(val: str) -> List[str]:
    return [x.strip() for x in val.split(",") if x.strip()]


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="CAD DXF -> IES VE (.gem) + gbXML (.xml) + clean underlay DXF")
    ap.add_argument("dxf", nargs="+", help="一个或多个 .dxf 文件（多个文件会按层高竖向叠楼）")
    ap.add_argument("--mode", choices=["auto", "rooms", "walls"], default="auto")
    ap.add_argument("--room-layer", default="IES_ROOMS", help="模式 A 房间闭合线图层关键词")
    ap.add_argument("--wall-layer", default="WALL,墙,A-WALL,AE-WALL")
    ap.add_argument("--bridge-layer", default="HEADER,OPENING,DOOR,WIN,门,窗")
    ap.add_argument("--label-layer", default="", help="留空则搜索所有非杂项图层文字")
    ap.add_argument("--units", choices=["auto", "mm", "cm", "m", "in", "ft"], default="auto")
    ap.add_argument("--height", type=float, default=3.0, help="层高 (m)")
    ap.add_argument("--wwr", type=float, default=0.25, help="外墙窗墙比 (0-0.9)")
    ap.add_argument("--snap-wall-mm", type=float, default=250.0, help="模式 A 相邻房间墙缝吸附上限 (mm)")
    ap.add_argument("--close-mm", type=float, default=500.0, help="模式 B 封门洞半径 (mm)")
    ap.add_argument("--min-area", type=float, default=1.0, help="最小房间面积 (m²)")
    ap.add_argument("--outdoor", default=r"DECK|PORCH|COVERED|BALCONY|TERRACE|阳台|露台|雨棚")
    ap.add_argument("--unconditioned", default=r"GARAGE|车库|机房|设备|配电|储藏|楼梯|STAIR")
    ap.add_argument("--clean-dxf", action="store_true", help="即使在模式 A 也额外导出精简底图 DXF")
    ap.add_argument("--out", default="", help="输出目录，默认在输入文件旁新建 <文件名>_ies")
    a = ap.parse_args(argv)

    first = Path(a.dxf[0]).resolve()
    base_name = first.stem if len(a.dxf) == 1 else f"{first.stem}_multi"
    out_dir = Path(a.out).resolve() if a.out else first.parent / f"{base_name}_ies"
    out_dir.mkdir(parents=True, exist_ok=True)

    room_keys = _split_csv_arg(a.room_layer)
    wall_keys = _split_csv_arg(a.wall_layer)
    bridge_keys = _split_csv_arg(a.bridge_layer)
    label_keys = _split_csv_arg(a.label_layer)

    all_rooms: List[RoomPoly] = []
    skipped_outdoor: List[str] = []
    clean_files: List[Path] = []
    used_modes: List[str] = []
    notes: List[str] = []

    for fidx, dxf_arg in enumerate(a.dxf, start=1):
        dxf_path = Path(dxf_arg).resolve()
        if not dxf_path.exists():
            print(f"[错误] 找不到文件: {dxf_path}")
            continue
        doc = ezdxf.readfile(str(dxf_path))
        unit, scale, unit_src = _detect_units(doc, a.units)
        entities = list(_iter_entities(doc.modelspace()))

        # decide mode for this file
        mode = a.mode
        floor_rooms: List[RoomPoly] = []
        if mode in ("auto", "rooms"):
            floor_rooms = _extract_mode_a(
                entities, room_keys, label_keys, scale, a.height, a.min_area, a.snap_wall_mm, fidx
            )
            if floor_rooms:
                mode = "rooms"
            elif mode == "auto":
                mode = "walls"

        if mode == "walls":
            floor_rooms, walls, openings, labels, note = _extract_mode_b(
                entities, wall_keys, bridge_keys, label_keys, scale, fidx, a.height, a.close_mm, a.min_area
            )
            if note:
                notes.append(f"{dxf_path.name}: {note}")
            underlay_name = f"{base_name}_clean_underlay.dxf" if len(a.dxf) == 1 else f"{dxf_path.stem}_clean_underlay.dxf"
            underlay_path = out_dir / underlay_name
            ent_cnt, lbl_cnt = _write_clean_underlay(underlay_path, walls, openings, labels, scale)
            clean_files.append(underlay_path)
            print(f"[底图] {dxf_path.name} -> {underlay_path.name}（保留 {ent_cnt} 个实体，{lbl_cnt} 个房名，已转为米制）")
        elif a.clean_dxf:
            # also emit clean underlay in Mode A if explicitly requested
            walls, openings = [], []
            for e in entities:
                if _layer_matches(e.dxf.layer, wall_keys):
                    walls.extend(_entity_to_lines(e))
                elif _layer_matches(e.dxf.layer, bridge_keys):
                    openings.extend(_entity_to_lines(e))
            labels = _collect_labels(entities, label_keys)
            underlay_name = f"{dxf_path.stem}_clean_underlay.dxf"
            underlay_path = out_dir / underlay_name
            _write_clean_underlay(underlay_path, walls, openings, labels, scale)
            clean_files.append(underlay_path)

        used_modes.append(f"{dxf_path.name}:{'模式A(闭合房间线)' if mode == 'rooms' else '模式B(墙线自动扣房)'}")
        # footprint report for quick unit sanity check
        if floor_rooms:
            un = unary_union([r.polygon_m for r in floor_rooms])
            bx0, by0, bx1, by1 = un.bounds
            print(f"[读取] {dxf_path.name} | 单位: {unit} ({unit_src}) | 模式: {mode} | 房间: {len(floor_rooms)} | 外包尺寸: {bx1-bx0:.1f}m × {by1-by0:.1f}m")
        else:
            print(f"[读取] {dxf_path.name} | 单位: {unit} ({unit_src}) | 模式: {mode} | 识别到 0 个房间")

        for rp in floor_rooms:
            if a.outdoor and re.search(a.outdoor, rp.name, re.I):
                skipped_outdoor.append(f"{rp.floor}:{rp.name}")
                continue
            if a.unconditioned and re.search(a.unconditioned, rp.name, re.I):
                rp.conditioned = False
            all_rooms.append(rp)

    if not all_rooms:
        print("\n[提示] 这次没有提取出 3D 房间，但精简底图已导出。建议：")
        print("  1. 用 IES VE 的 Attach DXF / ConstructDXF 导入上面的 _clean_underlay.dxf；或者")
        print("  2. 在 CAD 里新建 IES_ROOMS 图层，用 BO 点出房间闭合线后重跑。")
        return 0

    model, hb_rooms = _build_honeybee_model(all_rooms, base_name, a.height, a.wwr)
    if model is None or not hb_rooms:
        print("[错误] 未能生成有效 3D 模型。")
        return 1

    gem_path = _export_gem(model, out_dir, base_name)
    xml_path = None
    try:
        xml_path = _export_gbxml(model, out_dir, base_name)
    except Exception as ex:
        print(f"[提示] gbXML 导出跳过（.gem 不受影响）: {ex}")

    csv_path = out_dir / f"{base_name}_rooms.csv"
    _write_csv(hb_rooms, csv_path, a.height)
    png_path = out_dir / f"{base_name}_preview.png"
    _write_preview_png(hb_rooms, png_path, base_name)

    from honeybee.boundarycondition import boundary_conditions as bcs
    from honeybee.facetype import Wall
    ext_walls = sum(1 for r in hb_rooms for fc in r.faces if isinstance(fc.type, Wall) and fc.boundary_condition == bcs.outdoors)
    int_walls = sum(1 for r in hb_rooms for fc in r.faces if isinstance(fc.type, Wall) and fc.boundary_condition.name == "Surface") // 2
    windows = sum(len(fc.apertures) for r in hb_rooms for fc in r.faces)
    total_area = sum(r.floor_area for r in hb_rooms)

    print("\n================ 导出完成 ================")
    print(f"模式: {', '.join(used_modes)}")
    print(f"房间: {len(hb_rooms)} 间 | 总面积: {total_area:.1f} m² | 外墙: {ext_walls} | 配对内墙: {int_walls} | 窗: {windows}")
    if skipped_outdoor:
        print(f"已跳过室外空间: {', '.join(skipped_outdoor)}")
    for n in notes:
        print(f"备注: {n}")
    print(f"  [IES VE 主文件]  {gem_path}")
    if xml_path:
        print(f"  [gbXML 备用/DB]  {xml_path}")
    print(f"  [房间面积清单]   {csv_path}")
    print(f"  [平面预览图]     {png_path}")
    for cf in clean_files:
        print(f"  [精简底图 DXF]   {cf}")
    print("\nIES VE 导入方法: File -> Import -> BIM File -> 选择上面的 .gem 文件")
    print("如发现单位明显不对（例如外包尺寸成了 30000m），加 --units mm 或 --units in 重跑即可。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
