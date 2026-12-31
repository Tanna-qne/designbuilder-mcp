"""Offline DWG/DXF to IES VE. Prefer BO boundaries, then try wall linework."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import time
import warnings
import shutil
import tempfile
import subprocess
import struct
from math import floor, hypot, isfinite
from collections import Counter, defaultdict
from shapely import STRtree, from_wkb
from shapely.errors import GEOSException
from shapely.affinity import translate
from shapely.geometry import box
from shapely.geometry.polygon import orient
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

import ezdxf
from ezdxf.math import Vec3
from shapely import set_precision
from shapely.geometry import LineString, MultiPolygon, Point, Polygon
from shapely.ops import snap, unary_union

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
    re.compile(r"^(?:上|下|入口|出口|[A-Z]{1,2}|[?？]+|[0-9]+[:：][0-9]+|(?:首|[一二三四五六七八九十0-9]+)层)$"),
    re.compile(r"平面图|详图|剖面图|立面图|余同|门洞|窗洞|图号|设计院|不锈钢|消火栓|洗手盆|自购|配电箱|[0-9]+床$|[，。；]|^注[:：]"),
    re.compile(r"^[\d'\"′″\s×xX*.,\-+±/()]+$"),  # pure numbers / dims like 13'8 x 14'
    re.compile(r"^[+-±]?\d+\.\d{2,3}$"),  # elevations like ±0.000, 3.600
    re.compile(r"^(?:[MCJL]|DK|FM)\d{3,4}[A-Za-z]?$|^[甲乙丙]$", re.I),  # door/window tags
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
    height_m: float = 3.0
    conditioned: bool = True
    room_id: str = ""
    retired_room_id: str = ""
    origin_x_m: float = 0.0
    origin_y_m: float = 0.0
    auto_frame: bool = False
    warnings: List[str] = field(default_factory=list)


def _parse_heights(raw: Optional[str], default: float = 3.0) -> List[float]:
    if raw is None or not str(raw).strip():
        return [default]
    parts = [p.strip() for p in str(raw).split(",") if p.strip()]
    if not parts:
        return [default]
    vals = []
    for p in parts:
        v = float(p)
        if not 0 < v < 100:
            raise ValueError(f"层高必须在 0–100 m 之间: {p}")
        vals.append(v)
    return vals


def _floor_height(heights: Sequence[float], floor_pos: int) -> float:
    return heights[floor_pos] if floor_pos < len(heights) else heights[-1]


def _floor_z(heights: Sequence[float], floor_pos: int) -> float:
    return sum(_floor_height(heights, i) for i in range(floor_pos))


def _parse_wwr(raw: str | float | None) -> dict[str, float]:
    """Parse --wwr: single float (e.g. 0.25) or directional map (N:0.2,S:0.4,E:0.3,W:0.3)."""
    if raw is None:
        return {"*": 0.0}
    s = str(raw).strip()
    if not s:
        return {"*": 0.0}
    if ":" not in s:
        val = float(s)
        if not 0.0 <= val <= 0.9:
            raise ValueError(f"窗墙比必须在 0–0.9 之间: {s}")
        return {"*": val}
    mapping: dict[str, float] = {}
    for item in s.split(","):
        item = item.strip()
        if not item:
            continue
        if ":" not in item:
            raise ValueError(f"分朝向窗墙比格式应为 N:0.2,S:0.4，无法解析: {item}")
        k, v = item.split(":", 1)
        key = k.strip().upper()
        val = float(v.strip())
        if key not in {"*", "N", "NE", "E", "SE", "S", "SW", "W", "NW"}:
            raise ValueError(f"未知朝向: {k}")
        if not 0.0 <= val <= 0.9:
            raise ValueError(f"窗墙比必须在 0–0.9 之间: {item}")
        mapping[key] = val
    return mapping or {"*": 0.0}


def _wwr_for_dir(wwr_map: dict[str, float], direction: str) -> float:
    d = direction.upper()
    if d in wwr_map:
        return wwr_map[d]
    fallback = {"NE": "N", "NW": "N", "SE": "S", "SW": "S"}.get(d)
    if fallback and fallback in wwr_map:
        return wwr_map[fallback]
    return wwr_map.get("*", 0.0)


def _cardinal_dir(nx: float, ny: float) -> str:
    import math
    ang = (math.degrees(math.atan2(nx, ny)) + 360.0) % 360.0
    dirs = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    return dirs[int((ang + 22.5) // 45.0) % 8]


def _room_exposure(room) -> str:
    from honeybee.boundarycondition import boundary_conditions as bcs
    from honeybee.facetype import Wall
    areas: dict[str, float] = {}
    total = 0.0
    for fc in room.faces:
        if isinstance(fc.type, Wall) and fc.boundary_condition == bcs.outdoors:
            n = fc.geometry.normal
            d = _cardinal_dir(n.x, n.y)
            a = fc.geometry.area
            areas[d] = areas.get(d, 0.0) + a
            total += a
    if total < 0.1:
        return "Core"
    major = [d for d, a in sorted(areas.items(), key=lambda kv: -kv[1]) if a / total >= 0.2]
    if not major:
        return max(areas.items(), key=lambda kv: kv[1])[0]
    if len(major) == 1:
        return major[0]
    return f"Multi({'+'.join(major)})"


def _split_perimeter_core(
    rooms: List[RoomPoly],
    depth_m: float = 4.5,
    min_area_m2: float = 150.0,
) -> List[RoomPoly]:
    """Optionally split large conditioned rooms into Core + directional Perimeter zones."""
    out: List[RoomPoly] = []
    for rp in rooms:
        poly = rp.polygon_m
        if (
            not rp.conditioned
            or not isinstance(poly, Polygon)
            or poly.is_empty
            or poly.area < min_area_m2
            or poly.interiors
        ):
            out.append(rp)
            continue
        core = _to_largest_poly(poly.buffer(-depth_m, join_style=2))
        if core is None or core.area < 20.0:
            out.append(rp)
            continue
        perim = poly.difference(core)
        if perim.is_empty:
            out.append(rp)
            continue
        # Cut perimeter ring into N / S / E / W bands using the 4 diagonal wedges from core corners.
        cx0, cy0, cx1, cy1 = core.bounds
        px0, py0, px1, py1 = poly.bounds
        pad = max(px1 - px0, py1 - py0) + 10.0
        wedges = [
            ("N", Polygon([(cx0, cy1), (cx1, cy1), (cx1 + pad, cy1 + pad), (cx0 - pad, cy1 + pad)])),
            ("S", Polygon([(cx0, cy0), (cx0 - pad, cy0 - pad), (cx1 + pad, cy0 - pad), (cx1, cy0)])),
            ("E", Polygon([(cx1, cy0), (cx1 + pad, cy0 - pad), (cx1 + pad, cy1 + pad), (cx1, cy1)])),
            ("W", Polygon([(cx0, cy0), (cx0, cy1), (cx0 - pad, cy1 + pad), (cx0 - pad, cy0 - pad)])),
        ]
        # Build exact non-overlapping split clipped to the perimeter ring
        pieces: List[Tuple[str, Polygon]] = []
        used = core
        for dname, wedge in wedges:
            g = poly.intersection(wedge).difference(used)
            if g.is_empty:
                continue
            sub_geoms = list(g.geoms) if hasattr(g, "geoms") else [g]
            polys = [sg for sg in sub_geoms if isinstance(sg, Polygon) and sg.area >= 1.0]
            if not polys:
                continue
            best = unary_union(polys)
            bp_list = list(best.geoms) if hasattr(best, "geoms") else [best]
            for j, sp in enumerate(bp_list, start=1):
                if isinstance(sp, Polygon) and sp.area >= 1.0:
                    label = dname if len(bp_list) == 1 else f"{dname}{j}"
                    pieces.append((label, sp))
                    used = used.union(sp)
        # Verify area preserved within 1% and all pieces valid
        if not pieces or abs((core.area + sum(p.area for _, p in pieces)) - poly.area) / poly.area > 0.01:
            out.append(rp)
            continue
        if not all(p.is_valid for _, p in pieces) or not core.is_valid:
            out.append(rp)
            continue
        out.append(RoomPoly(
            floor=rp.floor, floor_idx=rp.floor_idx, z_m=rp.z_m,
            name=f"{rp.name} (Core)", labels=list(rp.labels),
            polygon_m=core, raw_area_m2=core.area, height_m=rp.height_m,
            conditioned=rp.conditioned,
            origin_x_m=rp.origin_x_m, origin_y_m=rp.origin_y_m,
        ))
        for dname, p in pieces:
            out.append(RoomPoly(
                floor=rp.floor, floor_idx=rp.floor_idx, z_m=rp.z_m,
                name=f"{rp.name} (Perim-{dname})", labels=list(rp.labels),
                polygon_m=p, raw_area_m2=p.area, height_m=rp.height_m,
                conditioned=rp.conditioned,
                origin_x_m=rp.origin_x_m, origin_y_m=rp.origin_y_m,
            ))
    return out


def original_path(path):
    """Only an exact sibling can supply missing text. No directory search."""
    if path.suffix.lower() not in ('.dwg','.dxf') or not path.stem.lower().endswith('_t3'):
        return None
    if len(path.stem) <= 3:
        return None
    other = path.with_name(path.stem[:-3] + '.dwg')
    return other if other.is_file() and not other.is_symlink() else None


def decode_text(bits):
    # Observed TCH_TEXT variant. Its short string and two full doubles start
    # at different bit offsets. Decline unknown layouts instead of guessing.
    if not isinstance(bits, str) or '17C0009' not in bits:
        return None
    part = bits.split('17C0009',1)[1]
    try:
        length = int(part[:2],16)
        if not 3 <= length <= 71 or part[2*length:2*length+2] != '00':
            return None
        word = bytes.fromhex(part[2:2*length]).decode('gbk')
        if not re.fullmatch(r'[\u3400-\u9fff0-9A-Za-z ]{1,35}',word):
            return None
        buf = bytes.fromhex(part[2*length+2:2*length+36])
        if len(buf)!=17 or buf[0]>>6 or buf[8]&0x30:
            return None
        def number(start, offset):
            chunk = int.from_bytes(buf[start:start+9],'big') << offset
            return struct.unpack('<d',chunk.to_bytes(10,'big')[1:9])[0]
        x,y = number(0,2),number(8,4)
        if all(isfinite(v) for v in (x,y)):
            return word.replace(' ',''),x,y
    except (ValueError, OverflowError):
        pass
    return None


def candidates(payload):
    types = {c['number'] for c in payload['CLASSES'] if c.get('dxfname')=='TCH_TEXT'}
    layers = {e['handle'][-1]:e['name'] for e in payload['OBJECTS']
              if e.get('object')=='LAYER' and e.get('handle') and e.get('name')}
    for obj in payload['OBJECTS']:
        if obj.get('type') not in types or obj.get('entmode')!=2 or not obj.get('layer'):
            continue
        layer = layers.get(obj['layer'][-1])
        decoded = decode_text(obj.get('unknown_bits'))
        if decoded and layer:
            yield (*decoded,layer)


def match(labels, source, allowed, tolerance=.01):
    """Unique in both directions with the same layer, length and insertion point."""
    index = defaultdict(list)
    for i,(s,x,y,_,layer) in enumerate(labels):
        if s and set(s)=={'?'} and isfinite(x) and isfinite(y):
            index[layer.casefold(),floor(x/tolerance),floor(y/tolerance)].append(i)
    proposals = defaultdict(list)
    for name,x,y,layer in source:
        if not allowed.fullmatch(name):
            continue
        ix,iy = floor(x/tolerance),floor(y/tolerance)
        near = [i for u in range(ix-1,ix+2) for v in range(iy-1,iy+2)
                for i in index.get((layer.casefold(),u,v),())
                if len(labels[i][0])==len(name) and hypot(labels[i][1]-x,labels[i][2]-y)<tolerance]
        if len(near)==1:
            proposals[near[0]].append(name)
    return {i:names[0] for i,names in proposals.items() if len(names)==1}


def recover(labels, original, allowed, scale):
    raw = _converter() or ''
    exe = Path(raw).with_name('dwgread.exe') if raw and Path(raw).is_absolute() else None
    if not exe or not exe.is_file():
        return dict(status='reader_unavailable',restored=0)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)/'original.json'
            subprocess.run([exe,'-O','JSON','-o',target,original.resolve()],cwd=tmp,
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                           check=True,timeout=100,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if target.stat().st_size > 256*1024**2:
                return dict(status='size_limit',restored=0)
            payload = json.loads(target.read_bytes())
        updates = match(labels,candidates(payload),allowed,min(.01,.00001/scale))
    except (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError):
        return dict(status='reader_failed',restored=0)
    if len({tuple(labels[i][1:3]) for i in updates})<3:
        return dict(status='insufficient_matches',restored=0)
    for i,name in updates.items():
        labels[i] = (name,*labels[i][1:])
    return dict(status='matched',restored=len(updates),source=original.name)


def _converter():
    local = Path(__file__).resolve().parent / 'tools' / 'dwg2dxf.exe'
    return str(local) if local.is_file() else os.getenv('DBMCP_DWG2DXF') or shutil.which('dwg2dxf')


def _drawing(path):
    if path.suffix.lower() == '.dxf':
        return ezdxf.readfile(path)
    if path.suffix.lower() != '.dwg':
        raise ValueError('请选择 DWG 或 DXF')
    exe = _converter()
    if not exe:
        raise ValueError('未找到 dwg2dxf，请先另存为 DXF')
    with tempfile.TemporaryDirectory() as folder:
        # Keep non-ASCII paths away from legacy converter builds.
        tmp = Path(folder)
        shutil.copyfile(path, tmp/'input.dwg')
        subprocess.run([exe, '-o', 'base.dxf', 'input.dwg'], cwd=tmp,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),
                       timeout=120, check=True)
        return ezdxf.readfile(tmp/'base.dxf')


def _restore(entities, source, scale):
    original = original_path(source)
    if not original:
        return
    words = [e for e in entities if e.dxftype() in ('TEXT','MTEXT')
             and set(e.plain_text().strip()) == {'?'}]
    if not words:
        return
    rows = [(e.plain_text().strip(), e.dxf.insert.x, e.dxf.insert.y, 0, e.dxf.layer)
            for e in words]
    allowed = re.compile(r'[\u3400-\u9fffA-Za-z0-9]{1,28}')
    result = recover(rows, original, allowed, scale)
    for entity, (value,*_) in zip(words,rows):
        if '?' not in value:
            entity.dxf.text = value
    if result['restored']:
        print(f"[中文] 已从同名原图配回 {result['restored']} 处文字")


def _clean_text(raw: str) -> str:
    s = raw.replace("%%u", "").replace("%%U", "").replace("%%d", "°").replace("%%p", "±")
    s = re.sub(r"\\P", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _is_room_label(s: str) -> bool:
    if not s or len(s) > 40 or not re.search(r"[a-zA-Z\u3400-\u9fff]", s):
        return False
    for pat in SKIP_TEXT_PATTERNS:
        if pat.search(s):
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


def _iter_entities(msp, depth=0, inherited="0", symbols=None):
    """Resolve nested blocks, including ByBlock linework on layer 0."""
    for e in msp:
        layer = e.dxf.layer
        if layer.upper() in ("IES_REVIEW", "IES_FILTERED_SMALL"):
            continue
        if layer == "0" and inherited != "0":
            e.dxf.layer = layer = inherited
        if e.dxftype() == "INSERT":
            if depth >= 6 or CLUTTER_LAYER_RE.search(layer):
                continue
            if re.search(r'DORLIB2D|WINLIB2D|TCHSYS\$.*(?:DOR|DOOR|WIN)',e.dxf.name,re.I):
                if symbols is not None:
                    # Normalised Tianzheng plan blocks use local X for the opening span.
                    try:
                        pos = e.ocs().to_wcs(e.dxf.insert)
                        axis = e.matrix44().transform_direction((1, 0, 0))
                        kind = "WIN" if "WIN" in e.dxf.name.upper() else "DOOR"
                        symbols.append((_level(layer) or _level(e.dxf.name), kind,
                                        pos.x, pos.y, axis.x, axis.y))
                    except (ValueError, ArithmeticError, ezdxf.DXFError):
                        pass
                layer = "OPENING"
            try:
                yield from _iter_entities(e.virtual_entities(),depth+1,layer,symbols)
            except (ezdxf.DXFError, ValueError, ZeroDivisionError, RecursionError):
                continue
        elif e.dxftype() in ('TEXT','MTEXT','LINE','LWPOLYLINE','POLYLINE'):
            if e.dxftype() == "LINE" and layer == "02_OPENINGS" and e.has_xdata("CAD2IES"):
                kind = next((v for code,v in e.get_xdata("CAD2IES") if code == 1000), "")
                if kind in ("WIN", "DOOR") and symbols is not None:
                    a, b = e.dxf.start, e.dxf.end
                    symbols.append((None, kind, (a.x+b.x)/2, (a.y+b.y)/2, b.x-a.x, b.y-a.y))
                    continue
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
            if re.search(r"ANNO|DIM|AXIS|GRID|DEFPOINTS|TITLE|BORDER|FURN|HATCH|表格|尺寸|轴线|图框|说明|家具|标高|填充", layer, re.I):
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


def walls(poly):
    points = list(orient(poly).exterior.coords)
    for (x,y),(u,v) in zip(points, points[1:]):
        if x == u and abs(y-v) >= .5:
            yield 0, x, min(y,v), max(y,v), v>y
        if y == v and abs(x-u) >= .5:
            yield 1, y, min(x,u), max(x,u), u<x


def _snap_rooms_to_centerlines(polys, snap_gap_m):
    # Extend only the overlapping part of opposing walls, never across a third room.
    if len(polys) < 2 or snap_gap_m <= 0:
        return polys
    tree = STRtree(polys)
    sides = [list(walls(p)) for p in polys]
    extra = [[] for _ in polys]
    for i, p in enumerate(polys):
        for axis, a, low, high, positive in sides[i]:
            if not positive:
                continue
            for j in tree.query(p, predicate="dwithin", distance=snap_gap_m):
                if i == j:
                    continue
                for other, b, start, end, facing in sides[j]:
                    lo, hi = max(low,start), min(high,end)
                    if facing or axis!=other or not .001 <= b-a <= snap_gap_m+1e-8 or hi-lo < .5:
                        continue
                    def strip(x, y):
                        return box(lo,x,hi,y) if axis else box(x,lo,y,hi)
                    gap = strip(a,b)
                    if any(gap.intersection(r).area>1e-8 for r in tree.geometries.take(tree.query(gap))):
                        continue
                    mid = round((a+b)/2,4)
                    extra[i].append(strip(a,mid))
                    extra[j].append(strip(mid,b))
    result = []
    for p,strips in zip(polys,extra):
        shape = unary_union([p]+strips).simplify(.0001)
        result.append(shape if isinstance(shape, Polygon) and shape.is_valid else p)
    return result

def _match_storey(polys, names, previous, tolerance):
    """Use a common standard-floor boundary for near-identical named spaces only."""
    if not previous or tolerance <= 0:
        return polys
    below, labels = previous
    tree = STRtree(below)
    changes = {}
    for i,p in enumerate(polys):
        for k in tree.query(p, predicate="intersects"):
            g = below[k]
            if names[i] != labels[k] or p.equals(g):
                continue
            if (abs(p.area-g.area) <= .6 and p.hausdorff_distance(g) <= tolerance
                    and p.symmetric_difference(g).area <= min(.6, .02*p.area)):
                changes[i] = g
                break
    # Evaluate simultaneous changes, then recheck neighbours after each rejection.
    tree = STRtree(polys)
    while changes:
        rejected = set()
        for i,g in changes.items():
            for j in tree.query(polys[i], predicate="dwithin", distance=2*tolerance):
                if j == i:
                    continue
                other = changes.get(j,polys[j])
                if (g.intersection(other).area > 1e-8 or
                        polys[i].boundary.intersection(polys[j].boundary).length >
                        .1 + g.boundary.intersection(other.boundary).length):
                    rejected.add(i)
                    break
        if not rejected:
            break
        for i in rejected:
            del changes[i]
    return [changes.get(i,p) for i,p in enumerate(polys)]


def _ring_sig(coords) -> tuple:
    pts = [(round(float(x), 4), round(float(y), 4)) for x, y in list(coords)[:-1]]
    if not pts:
        return ()
    min_i = min(range(len(pts)), key=lambda i: pts[i])
    return tuple(pts[min_i:] + pts[:min_i])


def _poly_sig(poly: Polygon) -> str:
    """Canonical 0.1 mm rounded geometry hash to detect unmodified auto frames across DXF round-trips."""
    p = orient(poly)
    ext = _ring_sig(p.exterior.coords)
    ints = tuple(sorted(_ring_sig(r.coords) for r in p.interiors))
    return hashlib.sha1(repr((ext, ints)).encode("utf-8")).hexdigest()[:16]


def _join_partitions(polys, limit, fixed_indices=()):
    """Grow opposing faces to a shared centre, including oblique/partial segments.

    Rooms in `fixed_indices` (human-edited or human-drawn frames) are kept intact while
    still acting as collision obstacles so unmodified auto frames never intrude into them.
    """
    if limit <= 0 or len(polys) < 2:
        return polys
    fixed = set(fixed_indices)
    tree = STRtree(polys)
    result = list(polys)

    def edges(poly):
        pts = [complex(x, y) for x, y in orient(poly).exterior.coords]
        for a, b in zip(pts, pts[1:]):
            length = abs(b-a)
            if length >= .5:
                yield a, (b-a)/length, length

    def xy(z):
        return z.real, z.imag

    sides = [list(edges(p)) for p in polys]
    candidates = []
    for i, poly in enumerate(polys):
        if i in fixed:
            continue
        for j in sorted(tree.query(poly, predicate="dwithin", distance=limit)):
            if j <= i or j in fixed:
                continue
            for a, u, length in sides[i]:
                for b, v, size in sides[j]:
                    # Local x is distance along wall i. The outer normal points down.
                    direction = v * u.conjugate()
                    if direction.real > -.9998:
                        continue
                    offset = (b-a) * u.conjugate()
                    lo = max(0., offset.real + size*direction.real)
                    hi = min(length, offset.real)
                    if hi-lo < .5:
                        continue
                    def gap(t):
                        return -offset.imag - (t-offset.real)*direction.imag/direction.real
                    g, h = gap(lo), gap(hi)
                    if min(g,h) < .006 or max(g,h) > limit+1e-6:
                        continue
                    p, q = a+lo*u, a+hi*u
                    r, s = p-g*1j*u, q-h*1j*u
                    m, n = xy((p+r)/2), xy((q+s)/2)
                    # Use the existing corner when the projection lands beside it.
                    # Taper inside the owner to prevent a floating strip on a sloped edge.
                    def half(start, end, origin, tangent, span, first, last):
                        finish = origin + span*tangent
                        def foot(t):
                            if abs(t-origin) < .006:
                                return origin
                            if abs(t-finish) < .006:
                                return finish
                            return t + .0001j*tangent
                        return Polygon([xy(foot(start)), xy((start+end)/2 + .001j*tangent),
                                        xy(foot(end)), last, first])
                    inner = half(p, q, a, u, length, m, n)
                    outer = half(s, r, b, v, size, n, m)
                    candidates.append((g+h, i, j, inner, outer))
    for _, i, j, left, right in sorted(candidates, key=lambda x:x[0]):
        patch = left.union(right)
        if any(k not in (i,j) and result[k].intersection(patch).area > 1e-8
               for k in tree.query(patch, predicate="dwithin", distance=limit)):
            continue
        x, y = result[i].union(left).simplify(.0002), result[j].union(right).simplify(.0002)
        if any(not isinstance(p, Polygon) or not p.is_valid or len(p.interiors) != len(result[k].interiors)
               for k,p in ((i,x),(j,y))):
            continue
        if x.intersection(y).area > 1e-8 or min(x.minimum_clearance, y.minimum_clearance) < .011:
            continue
        result[i], result[j] = x, y
    # Add the same T junctions to both outlines before extrusion. Otherwise one
    # long wall may be opposite two short faces and neither pair can be matched.
    # Remove near-collinear points before the GEM writer cleans the slab alone.
    result = [p.simplify(.0011) if p is not orig else p for p,orig in zip(result,polys)]
    from shapely.geometry import MultiPoint
    result = [set_precision(set_precision(p,.000001),0) for p in result]
    points = MultiPoint([v for p in result for v in list(p.exterior.coords)[:-1]])
    for i, p in enumerate(result):
        if i in fixed:
            continue
        cut = snap(p, points, .000002)
        if cut.is_valid and cut.minimum_clearance > .005 and cut.symmetric_difference(p).area < .00002:
            result[i] = cut
    return result


def _scale_poly(poly: Polygon, scale: float) -> Polygon:
    ext = [(x * scale, y * scale) for x, y in poly.exterior.coords]
    ints = [[(x * scale, y * scale) for x, y in r.coords] for r in poly.interiors]
    out = Polygon(ext, ints)
    if not out.is_valid:
        out = out.buffer(0)
    return _to_largest_poly(out) or out


def _pick_room_name(
    poly_draw: Polygon,
    labels: Sequence[Tuple[str, Point]],
    buf_draw: float,
    fallback: str,
    owned_label_indices: Optional[set[int]] = None,
) -> Tuple[str, List[str]]:
    test_poly = poly_draw.buffer(buf_draw)
    hits = [s for s, pt in labels if poly_draw.covers(pt)]
    if not hits:
        hits = [
            s for idx, (s, pt) in enumerate(labels)
            if (owned_label_indices is None or idx not in owned_label_indices) and test_poly.contains(pt)
        ]
    # deduplicate keeping order
    seen = set()
    uniq = []
    for h in hits:
        if h not in seen:
            seen.add(h)
            uniq.append(h)
    return (" / ".join(uniq) if uniq else fallback), uniq


def _split_labels_by_floor(
    entities: Sequence,
    label_keys: Sequence[str],
    floor_indices: Sequence[int],
) -> dict[int, List[Tuple[str, Point]]]:
    """Assign DXF room labels to floors using IES_F<n> layer first, then text floor prefix (shared by Mode A and #21 audit)."""
    text_by_floor: dict[Optional[int], List] = defaultdict(list)
    for e in entities:
        if e.dxftype() in ("TEXT", "MTEXT"):
            layer = e.dxf.layer
            level = _parse_floor_layer(layer) if layer.upper().startswith("IES") else None
            text_by_floor[level].append(e)
    common = _collect_labels(text_by_floor[None], label_keys)
    out: dict[int, List[Tuple[str, Point]]] = {}
    for fi in floor_indices:
        combined = common + _collect_labels(text_by_floor[fi], label_keys)
        fl_labels: List[Tuple[str, Point]] = []
        for word, pt in combined:
            match = re.match(r"^(?:F(\d+)|(\d+)F|(\d+)层)(?:\s|[-_])", word, re.I)
            if not match or int(next(g for g in match.groups() if g)) == fi:
                fl_labels.append((word, pt))
        out[fi] = fl_labels
    return out


def _extract_mode_a(
    entities: List,
    room_keys: Sequence[str],
    label_keys: Sequence[str],
    scale: float,
    height_m: float,
    min_area_m2: float,
    snap_wall_mm: float,
    base_floor_idx: int,
    stats_out: Optional[dict] = None,
) -> List[RoomPoly]:
    """Mode A: closed polylines on IES_ROOMS or multi-floor IES_F1 / IES_F2 ... layers."""
    floor_groups: dict[int, List[Polygon]] = {}
    filtered_small_groups: dict[int, List[Polygon]] = {}
    voids = []
    draft_names = {}
    auto_sigs: dict[Polygon, str] = {}
    manual_sigs: dict[Polygon, str] = {}
    auto_ids: dict[Polygon, str] = {}
    for e in entities:
        layer = e.dxf.layer
        if layer.upper() == "IES_VOID":
            hole = _entity_to_closed_poly(e)
            if hole is not None:
                voids.append(hole)
            continue
        fnum = _parse_floor_layer(layer)
        if fnum is not None and layer.upper().startswith('IES'):
            poly = _entity_to_closed_poly(e)
            if poly is not None:
                a_m2 = poly.area * scale * scale
                if a_m2 >= min_area_m2:
                    floor_groups.setdefault(fnum, []).append(poly)
                elif a_m2 >= 0.05:
                    filtered_small_groups.setdefault(fnum, []).append(poly)
        elif layer.upper() in {key.upper() for key in room_keys}:
            poly = _entity_to_closed_poly(e)
            if poly is not None:
                a_m2 = poly.area * scale * scale
                if a_m2 >= min_area_m2:
                    floor_groups.setdefault(base_floor_idx, []).append(poly)
                    if e.has_xdata("CAD2IES"):
                        for code, value in e.get_xdata("CAD2IES"):
                            if code == 1000 and re.fullmatch(r"Room_\d+", value):
                                draft_names[poly] = value
                            elif code == 1000 and value.startswith("AUTO:"):
                                auto_sigs[poly] = value[5:]
                            elif code == 1000 and value.startswith("MAN:"):
                                manual_sigs[poly] = value[4:]
                            elif code == 1000 and value.startswith("ID:"):
                                auto_ids[poly] = value[3:]
                elif a_m2 >= 0.05:
                    filtered_small_groups.setdefault(base_floor_idx, []).append(poly)

    if stats_out is not None:
        stats_out["filtered_small_count"] = sum(len(v) for v in filtered_small_groups.values())
    if not floor_groups:
        return []

    labels_map = _split_labels_by_floor(entities, label_keys, sorted(floor_groups))
    results: List[RoomPoly] = []
    # Keep track of (RoomPoly, saved_id, sig_matched) so we resolve ID ownership AFTER verifying geometry signature (#25/#37)
    candidates_with_id: List[Tuple[RoomPoly, str, bool]] = []
    for fidx in sorted(floor_groups):
        floor_labels = labels_map.get(fidx, [])
        raw_polys = list(floor_groups[fidx])
        # Track original auto/manual signature & carried room_id per polygon before void subtraction
        poly_sig_map = {p: auto_sigs.get(p, "") for p in raw_polys}
        poly_man_map = {p: manual_sigs.get(p, "") for p in raw_polys}
        poly_id_map = {p: auto_ids.get(p, "") for p in raw_polys}
        # A closed DXF polyline cannot itself encode an inner ring.
        for hole in voids:
            parents = [i for i,p in enumerate(raw_polys)
                       if p.area > hole.area and p.contains(hole) and p.boundary.disjoint(hole)]
            if parents:
                i = min(parents, key=lambda j: raw_polys[j].area)
                old_p = raw_polys[i]
                new_p = old_p.difference(hole)
                raw_polys[i] = new_p
                if old_p in draft_names:
                    draft_names[new_p] = draft_names[old_p]
                poly_sig_map[new_p] = poly_sig_map.get(old_p, "")
                poly_man_map[new_p] = poly_man_map.get(old_p, "")
                poly_id_map[new_p] = poly_id_map.get(old_p, "")
        # sort deterministically: top-to-bottom, left-to-right
        raw_polys = sorted(raw_polys, key=lambda p: (-p.centroid.y, p.centroid.x))
        polys_m = [_scale_poly(p, scale) for p in raw_polys]
        raw_areas = [p.area for p in polys_m]
        snapped_m = _snap_rooms_to_centerlines(polys_m, snap_wall_mm / 1000.0)
        z_m = (fidx - 1) * height_m
        buf_draw = 0.15 / scale
        # Any label strictly inside a kept OR area-filtered room frame belongs to that frame
        # and must NOT bleed into an adjacent room via the 0.15m buffer fallback (#33).
        owner_polys = raw_polys + filtered_small_groups.get(fidx, [])
        owned_label_indices = {
            li for li, (_, lpt) in enumerate(floor_labels)
            if any(op.covers(lpt) for op in owner_polys)
        }
        for i, (pd, pm, ra) in enumerate(zip(raw_polys, snapped_m, raw_areas), start=1):
            fallback = draft_names.get(pd, f"Room_{i}")
            name, hits = _pick_room_name(pd, floor_labels, buf_draw, fallback, owned_label_indices=owned_label_indices)
            saved_sig = poly_sig_map.get(pd, "")
            saved_man = poly_man_map.get(pd, "")
            cur_pm_sig = _poly_sig(pm) if isinstance(pm, Polygon) else ""
            is_unmodified_auto = bool(saved_sig and cur_pm_sig == saved_sig)
            is_unmodified_manual = bool(saved_man and cur_pm_sig == saved_man)
            saved_id = poly_id_map.get(pd, "")
            rp = RoomPoly(
                floor=f"F{fidx}",
                floor_idx=fidx,
                z_m=z_m,
                name=name,
                labels=hits,
                polygon_m=pm,
                raw_area_m2=ra,
                room_id="",
                auto_frame=is_unmodified_auto,
            )
            results.append(rp)
            if saved_id:
                candidates_with_id.append((rp, saved_id, is_unmodified_auto or is_unmodified_manual))

    # Resolve carried IDs (#25/#37): group by saved_id; if exactly ONE frame still matches its
    # original position/geometry signature (AUTO or MAN), preserve the ID on that original frame
    # and give copied/moved frames brand-new IDs. If ownership is ambiguous, retire the old ID.
    by_saved_id: dict[str, List[Tuple[RoomPoly, bool]]] = defaultdict(list)
    for rp, sid, ok in candidates_with_id:
        by_saved_id[sid].append((rp, ok))
    for sid, grp in by_saved_id.items():
        unmodified = [r for r, ok in grp if ok]
        if len(unmodified) == 1:
            unmodified[0].room_id = sid
        else:
            for r, _ in grp:
                r.retired_room_id = sid
                r.warnings.append(f"原编号 {sid} 无法唯一确认归属，已保留旧号不分配给副本/改框")
    return results


def _write_clean_underlay(
    out_path: Path,
    walls: Sequence[LineString],
    openings: Sequence[LineString],
    labels: Sequence[Tuple[str, Point]],
    scale: float,
    origin: Tuple[float,float],
) -> Tuple[int, int]:
    """Write a minimal meter-unit DXF underlay for IES VE Attach DXF / ConstructDXF."""
    ox, oy = origin

    doc = ezdxf.new("R2010")
    doc.units = 6  # meters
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


def _audit_room_labels(
    rooms: Sequence[RoomPoly],
    labels_by_floor: dict[int, List[Tuple[str, Point]]],
    edge_tol_m: float = 0.05,
    skip_outdoor_re: str = "",
) -> List[dict]:
    """Check valid room labels against final room polygons in the same meter coordinate system.

    Separates:
      - UNCOVERED: label falls outside all room polygons (respecting interior holes)
      - MULTI_BOX: one label hits multiple room polygons
      - MULTI_LABEL: one room polygon covers >1 distinct room label
    Never modifies room geometry or auto-adds boxes.
    """
    rooms_by_fl: dict[int, List[RoomPoly]] = defaultdict(list)
    for r in rooms:
        rooms_by_fl[r.floor_idx].append(r)

    items: List[dict] = []
    all_floors = sorted(set(labels_by_floor.keys()) | set(rooms_by_fl.keys()))
    for fi in all_floors:
        fl_rooms = rooms_by_fl.get(fi, [])
        fl_name = fl_rooms[0].floor if fl_rooms else f"F{fi}"
        fl_labels = labels_by_floor.get(fi, [])
        if not fl_labels:
            continue

        room_hit_labels: dict[int, List[str]] = defaultdict(list)
        for text, pt in fl_labels:
            strict_hits: List[int] = []
            for idx, r in enumerate(fl_rooms):
                poly = r.polygon_m
                if isinstance(poly, Polygon) and not poly.is_empty and poly.covers(pt):
                    strict_hits.append(idx)

            if strict_hits:
                hits = strict_hits
            else:
                # Skip explicitly excluded outdoor labels when outside all indoor rooms
                if skip_outdoor_re and re.search(skip_outdoor_re, text, re.I):
                    continue
                edge_hits: List[Tuple[float, int]] = []
                for idx, r in enumerate(fl_rooms):
                    poly = r.polygon_m
                    if not isinstance(poly, Polygon) or poly.is_empty:
                        continue
                    # Never let an outer polygon swallow a label sitting inside an interior hole
                    if any(Polygon(ring).covers(pt) for ring in poly.interiors):
                        continue
                    dist = poly.distance(pt)
                    if dist <= edge_tol_m:
                        edge_hits.append((dist, idx))
                if edge_hits:
                    min_d = min(d for d, _ in edge_hits)
                    hits = [idx for d, idx in edge_hits if d <= min_d + 1e-3]
                else:
                    hits = []

            if not hits:
                nearest_name = ""
                nearest_dist: Optional[float] = None
                for r in fl_rooms:
                    if isinstance(r.polygon_m, Polygon) and not r.polygon_m.is_empty:
                        d = r.polygon_m.distance(pt)
                        if nearest_dist is None or d < nearest_dist:
                            nearest_dist = d
                            nearest_name = r.name
                items.append({
                    "floor": fl_name,
                    "floor_idx": fi,
                    "status": "UNCOVERED",
                    "label": text,
                    "x_m": round(pt.x, 2),
                    "y_m": round(pt.y, 2),
                    "matched_rooms": "",
                    "nearest_room": nearest_name,
                    "distance_m": round(nearest_dist, 2) if nearest_dist is not None else "",
                    "note": "房名落在所有房间框外，可能漏框或门洞未封",
                })
            elif len(hits) > 1:
                names = [fl_rooms[i].name for i in hits]
                items.append({
                    "floor": fl_name,
                    "floor_idx": fi,
                    "status": "MULTI_BOX",
                    "label": text,
                    "x_m": round(pt.x, 2),
                    "y_m": round(pt.y, 2),
                    "matched_rooms": "; ".join(names),
                    "nearest_room": names[0],
                    "distance_m": 0.0,
                    "note": "房名同时落入多个房间框，请核对归属",
                })
            else:
                room_hit_labels[hits[0]].append(text)

        for ridx, hit_texts in sorted(room_hit_labels.items()):
            distinct = list(dict.fromkeys(hit_texts))
            if len(distinct) > 1:
                r = fl_rooms[ridx]
                c = r.polygon_m.representative_point()
                items.append({
                    "floor": fl_name,
                    "floor_idx": fi,
                    "status": "MULTI_LABEL",
                    "label": " / ".join(distinct),
                    "x_m": round(c.x, 2),
                    "y_m": round(c.y, 2),
                    "matched_rooms": r.name,
                    "nearest_room": r.name,
                    "distance_m": 0.0,
                    "note": "同一房间框内包含多个不同房名，可能漏画隔墙",
                })

    order = {"UNCOVERED": 0, "MULTI_BOX": 1, "MULTI_LABEL": 2}
    items.sort(key=lambda r: (r["floor_idx"], order.get(r["status"], 9), -r["y_m"], r["x_m"]))
    return items


def _write_review_csv(items: Sequence[dict], out_path: Path) -> Path:
    cols = ["floor", "status", "label", "x_m", "y_m", "matched_rooms", "nearest_room", "distance_m", "note"]
    with out_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(items)
    return out_path


def _write_editable(
    underlay: Path,
    rooms: Sequence[RoomPoly],
    height_m: float,
    symbols=(),
    review_items: Sequence[dict] = (),
    snap_wall_mm: float = 0.0,
    origin_m: Tuple[float, float] = (0.0, 0.0),
    min_area_m2: Optional[float] = None,
) -> Path:
    """Add independently editable room frames in metres, preserving original wall gaps, origin offset, and round-trip IDs."""
    path = underlay.with_name(underlay.stem.removesuffix("_clean_underlay") + "_edit_rooms.dxf")
    # An explicit --out may point back at an earlier hand-edited draft.
    if path.exists():
        path = path.with_stem(f"{path.stem}_{time.time_ns()}")
    doc = ezdxf.readfile(underlay)
    msp = doc.modelspace()
    doc.ezdxf_metadata()["CAD2IES_HEIGHT_M"] = str(height_m)
    doc.ezdxf_metadata()["CAD2IES_SNAP_WALL_MM"] = f"{snap_wall_mm:g}"
    doc.ezdxf_metadata()["CAD2IES_ORIGIN_M"] = f"{origin_m[0]:.6f},{origin_m[1]:.6f}"
    if min_area_m2 is not None:
        doc.ezdxf_metadata()["CAD2IES_MIN_AREA_M2"] = f"{min_area_m2:g}"
    doc.layers.get("01_WALLS").color = 8
    doc.layers.get("02_OPENINGS").color = 4
    doc.layers.get("03_ROOM_NAMES").color = 2
    doc.layers.add("IES_ROOMS", color=3, lineweight=50)
    if "CAD2IES" not in doc.appids:
        doc.appids.add("CAD2IES")
    for kind, x, y, dx, dy in symbols:
        marker = msp.add_line((x-dx/2, y-dy/2), (x+dx/2, y+dy/2),
                              dxfattribs={"layer": "02_OPENINGS"})
        marker.set_xdata("CAD2IES", [(1000, kind)])
    doc.header["$CLAYER"] = "IES_ROOMS"
    doc.header["$LWDISPLAY"] = 1
    doc.styles.get("Standard").dxf.font = "msyh.ttc"
    for room in rooms:
        poly = room.polygon_m
        frame = msp.add_lwpolyline(list(poly.exterior.coords)[:-1], close=True,
                                   dxfattribs={"layer": "IES_ROOMS"})
        # Tag unmodified auto frames with their geometry hash and room_id so round-trip reuses
        # the same centerline joining rule and room IDs without distorting manual edits (#23/#24).
        xdata = [(1000, f"AUTO:{_poly_sig(poly)}")]
        if room.room_id:
            xdata.append((1000, f"ID:{room.room_id}"))
        # Keep unnamed rooms stable after reordering. Text added by the user wins.
        if not room.labels:
            xdata.append((1000, room.name))
        frame.set_xdata("CAD2IES", xdata)
        for ring in poly.interiors:
            if "IES_VOID" not in doc.layers:
                doc.layers.add("IES_VOID", color=6)
            msp.add_lwpolyline(list(ring.coords)[:-1], close=True, dxfattribs={"layer": "IES_VOID"})
    if review_items:
        # Toggleable review marker layer (ignored on re-import so user can hide/keep safely)
        if "IES_REVIEW" not in doc.layers:
            doc.layers.add("IES_REVIEW", color=1, lineweight=35)
        tag_map = {"UNCOVERED": "漏框", "MULTI_BOX": "多框", "MULTI_LABEL": "一框多名"}
        for item in review_items:
            rx, ry = float(item["x_m"]), float(item["y_m"])
            msp.add_circle((rx, ry), 0.55, dxfattribs={"layer": "IES_REVIEW"})
            msp.add_line((rx - 0.75, ry), (rx + 0.75, ry), dxfattribs={"layer": "IES_REVIEW"})
            msp.add_line((rx, ry - 0.75), (rx, ry + 0.75), dxfattribs={"layer": "IES_REVIEW"})
            tag = tag_map.get(str(item["status"]), "复核")
            lbl = msp.add_text(f"[{tag}] {item['label']}", height=0.28, dxfattribs={"layer": "IES_REVIEW"})
            lbl.set_placement((rx + 0.65, ry + 0.2))
    # Include the unrecognised part of the drawing in the initial view too.
    points = [p for e in msp.query("LWPOLYLINE") for p in e.get_points("xy")]
    if points:
        xs, ys = zip(*points)
        center = ((min(xs)+max(xs))/2, (min(ys)+max(ys))/2)
        doc.set_modelspace_vport(height=1.2*max(max(ys)-min(ys), (max(xs)-min(xs))*.75, 1),
                                 center=center)
    doc.saveas(path)
    return path


def _linework(entities, wall_keys, bridge_keys):
    walls, openings, fallback = [], [], []
    for e in entities:
        layer = e.dxf.layer
        if e.dxftype() in CLUTTER_TYPES or CLUTTER_LAYER_RE.search(layer):
            continue
        lines = _entity_to_lines(e)
        if _layer_matches(layer, bridge_keys):
            openings.extend(lines)
        elif _layer_matches(layer, wall_keys):
            walls.extend(lines)
        elif layer == '0':
            fallback.extend(lines)
    return walls,openings,fallback


def _near_plan(walls, openings, labels, scale):
    """Discard remote legend symbols, retaining contiguous window runs."""
    if not walls:
        return openings, labels
    # Limit filtering to clear outliers beyond the wall extent.
    x0,y0,x1,y1 = zip(*(line.bounds for line in walls))
    clip = box(min(x0),min(y0),max(x1),max(y1)).buffer(3/scale)
    return ([g for g in openings if clip.intersects(g)],
            [(s,p) for s,p in labels if clip.covers(p)])


def _extract_mode_b(walls, bridges, labels, scale, floor_idx, height_m, close_mm, min_area_m2, wall_max_mm=250.0, stats_out: Optional[dict] = None):
    if not walls:
        return []

    line_buf_draw = 0.025 / scale  # 25 mm half-thickness
    close_draw = (close_mm / 1000.0) / scale


    mass = unary_union([g.buffer(line_buf_draw, cap_style=2, join_style=2) for g in walls + bridges])
    closed = mass.buffer(close_draw, join_style=2).buffer(-close_draw, join_style=2)
    geoms = list(closed.geoms) if isinstance(closed, MultiPolygon) else [closed]


    holes: List[Polygon] = []
    filtered_small = 0
    for g in geoms:
        for ring in g.interiors:
            p = Polygon(ring).difference(closed)
            bp = _to_largest_poly(p)
            if bp is not None:
                a_m2 = bp.area * scale * scale
                if a_m2 >= min_area_m2:
                    holes.append(bp)
                elif a_m2 >= 0.05:
                    filtered_small += 1
    if stats_out is not None:
        stats_out["filtered_small_count"] = filtered_small

    if not holes:
        return []
    holes.sort(key=lambda p: (-p.centroid.y, p.centroid.x))
    # Account for 25 mm of buffer on each side of a wall when snapping.
    metric = [_scale_poly(p,scale).simplify(.012) for p in holes]
    grown = _snap_rooms_to_centerlines(metric,wall_max_mm/1000+.051)

    snap_m = 0.005
    snapped_pairs: List[Tuple[Polygon, Polygon]] = []
    for h, g in zip(holes, grown):
        pm = set_precision(g, snap_m)
        pm = _to_largest_poly(pm) or pm
        snapped_pairs.append((h, pm))
    # Sort AFTER 5 mm quantization so Mode B order matches Mode A edit-DXF re-import order (#24).
    snapped_pairs.sort(key=lambda pair: (-pair[1].centroid.y, pair[1].centroid.x))

    results: List[RoomPoly] = []
    buf_draw = 0.15 / scale
    owned_b = {
        li for li, (_, lpt) in enumerate(labels)
        if any(h.covers(lpt) for h, _ in snapped_pairs)
    }
    for i, (h, pm) in enumerate(snapped_pairs, start=1):
        name, hits = _pick_room_name(h, labels, buf_draw, f"Room_{i}", owned_label_indices=owned_b)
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
    return results


def _slug_ascii(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")
    return s[:20] if s else "Room"


def _find_floor_overlaps(rooms: Sequence[RoomPoly], tol_m2: float = 0.01) -> List[Tuple[str, str, str, float]]:
    """Detect real planar overlaps (> tol_m2) among rooms on the same floor."""
    by_fl: dict[int, List[RoomPoly]] = defaultdict(list)
    for r in rooms:
        by_fl[r.floor_idx].append(r)
    hits: List[Tuple[str, str, str, float]] = []
    for fi in sorted(by_fl):
        grp = by_fl[fi]
        for i in range(len(grp)):
            pi = grp[i].polygon_m
            if not isinstance(pi, Polygon) or pi.is_empty:
                continue
            for j in range(i + 1, len(grp)):
                pj = grp[j].polygon_m
                if not isinstance(pj, Polygon) or pj.is_empty or not pi.intersects(pj):
                    continue
                ov = pi.intersection(pj).area
                if ov > tol_m2:
                    hits.append((grp[i].floor, grp[i].name, grp[j].name, round(ov, 3)))
    return hits


def _build_honeybee_model(
    rooms: List[RoomPoly],
    model_name: str,
    height_m: float,
    wwr: float | dict[str, float],
    noded=False,
):
    from honeybee.boundarycondition import boundary_conditions as bcs
    from honeybee.facetype import Wall
    from honeybee.model import Model
    from honeybee.room import Room
    from honeybee.typing import clean_string
    from ladybug_geometry.geometry3d import Face3D, Point3D, Polyface3D

    # Preserve carried unique room_ids (e.g. from unmodified _edit_rooms.dxf frames, #24/#25),
    # never hand out retired/conflicted old IDs to new or copied frames, and allocate fresh
    # non-colliding RM000001..N IDs for all other rooms.
    carried_counts = Counter(rp.room_id for rp in rooms if rp.room_id)
    reserved_ids = {rid for rid, cnt in carried_counts.items() if cnt == 1}
    retired_ids = {rp.retired_room_id for rp in rooms if rp.retired_room_id}
    blocked_ids = reserved_ids | retired_ids
    used_ids: set[str] = set()
    next_seq = 1

    def _alloc_rid(preferred: str) -> str:
        nonlocal next_seq
        if preferred and preferred in reserved_ids and preferred not in used_ids:
            used_ids.add(preferred)
            return preferred
        while True:
            cand = f"RM{next_seq:06d}"
            next_seq += 1
            if cand not in blocked_ids and cand not in used_ids:
                used_ids.add(cand)
                return cand

    hb_rooms = []
    for idx, rp in enumerate(rooms, start=1):
        if not isinstance(rp.polygon_m, Polygon) or rp.polygon_m.is_empty:
            continue
        # Drop collinear split points before extruding. Keep both sides of slanted
        # partitions on the same coordinates instead of merging at 1 cm.
        contour = orient(rp.polygon_m if noded else rp.polygon_m.simplify(.00001))
        ext_pts = [Point3D(x, y, rp.z_m) for x, y in list(contour.exterior.coords)[:-1]]
        if len(ext_pts) < 3:
            continue
        try:
            base = Face3D(ext_pts)
        except (AssertionError, ValueError, ArithmeticError):
            continue
        if base.normal.z < 0:
            ext_pts = ext_pts[::-1]
        hole_pts = []
        for ring in contour.interiors:
            hp = [Point3D(x, y, rp.z_m) for x, y in list(ring.coords)[:-1]]
            if len(hp) >= 3:
                try:
                    hf = Face3D(hp)
                except (AssertionError, ArithmeticError, ValueError):
                    continue
                if hf.normal.z < 0:
                    hp = hp[::-1]
                hole_pts.append(hp)
        try:
            base = Face3D(ext_pts, holes=hole_pts or None)
            pf = Polyface3D.from_offset_face(base, rp.height_m)
            rid = _alloc_rid(rp.room_id)
            room = Room.from_polyface3d(rid, pf)
        except Exception as ex:
            rp.warnings.append(f"3D 挤出失败: {ex}")
            continue

        room.display_name = rp.name
        c_pt = rp.polygon_m.centroid
        room.user_data = {
            "floor": rp.floor,
            "floor_idx": rp.floor_idx,
            "conditioned": rp.conditioned,
            "raw_area_m2": round(rp.raw_area_m2, 2),
            "height_m": round(rp.height_m, 4),
            "cx_m": round(c_pt.x + rp.origin_x_m, 3),
            "cy_m": round(c_pt.y + rp.origin_y_m, 3),
        }
        rp.room_id = room.identifier
        hb_rooms.append(room)

    if len(hb_rooms) < len(rooms):
        print(f"[提示] 已跳过 {len(rooms)-len(hb_rooms)} 个无法拉伸的轮廓。")
    if not hb_rooms:
        return None, []

    if len(hb_rooms) > 1:
        unpaired = [r.duplicate() for r in hb_rooms]
        unpaired_by_id = {r.identifier: r for r in unpaired}

        def _pair_matching_faces(rms):
            # The GEM writer replaces an adjacent face with the other face flipped.
            # Matching centres alone can move vertices on offset/sloping storeys.
            pending = {}
            for room in rms:
                for face in room.faces:
                    if face.boundary_condition.name == "Surface":
                        continue
                    key = tuple(sorted(tuple(round(c, 5) for c in v) for v in face.geometry.vertices))
                    other = pending.get(key)
                    if other is not None and face.geometry.normal.dot(other.geometry.normal) < -.99999:
                        other.set_adjacency(face)
                        del pending[key]
                    else:
                        pending[key] = face

        def _gem_bad_ids(rms) -> Optional[set[str]]:
            bad = {r.identifier for r in rms if r.check_solid(.001, 1, False)
                   or r.check_planar(.0001, False)}
            try:
                from honeybee_ies.writer import model_to_gem
                from honeybee_ies.reader import model_from_gem
                tmp_m = Model("check", [r.duplicate() for r in rms], units="Meters", tolerance=.001, angle_tolerance=1)
                gem_txt = model_to_gem(tmp_m, convert_room_ids=False)
                rt = model_from_gem(gem_txt)
                if {r.identifier for r in rt.rooms} != set(unpaired_by_id):
                    return None
                # Check before a looser solid check can merge edges in Honeybee's cache.
                for issue in rt.check_all(raise_exception=False, detailed=True):
                    ids = set(issue.get("element_id", [])) & unpaired_by_id.keys()
                    ids.update(parent["id"] for chain in issue.get("parents", [])
                               for parent in chain if parent["parent_type"] == "Room")
                    if not ids:
                        return None
                    bad.update(ids)
                return bad | {r.identifier for r in rt.rooms
                              if r.check_solid(.001, 1, False)
                              or abs(r.floor_area - unpaired_by_id[r.identifier].floor_area) > .0001}
            except Exception as exc:
                print(f"[提示] 切分版本回读失败：{exc}")
                return None

        try:
            paired = [r.duplicate() for r in hb_rooms]
            if not noded:
                Room.intersect_adjacency(paired, .001)
            _pair_matching_faces(paired)
            bad_ids = _gem_bad_ids(paired)
            if bad_ids == set():
                hb_rooms = paired
            elif bad_ids and len(bad_ids) < len(paired):
                mixed = []
                for r in paired:
                    if r.identifier in bad_ids:
                        mixed.append(unpaired_by_id[r.identifier].duplicate())
                    else:
                        rc = r.duplicate()
                        for fc in rc.faces:
                            if fc.boundary_condition.name == "Surface":
                                bco = fc.boundary_condition.boundary_condition_objects
                                if bco and bco[-1] in bad_ids:
                                    fc.boundary_condition = bcs.outdoors
                        mixed.append(rc)
                # Recover whole-face matches even on the rooms re-extruded above.
                _pair_matching_faces(mixed)
                if _gem_bad_ids(mixed) == set():
                    hb_rooms = mixed
                    print(f"[斜墙] {len(bad_ids)} 间按原框拉伸，其余保留有效配对。交界面需核对。")
                else:
                    hb_rooms = unpaired
            else:
                hb_rooms = unpaired
        except (AssertionError, ValueError, ArithmeticError, IndexError, KeyError) as ex:
            print(f"[提示] 内墙切分未成功。{ex}")
            hb_rooms = unpaired
        if hb_rooms is unpaired:
            print("[斜墙] 保留原框，仅配对完整重合面，局部相邻面需核对。")
            try:
                exact = [r.duplicate() for r in unpaired]
                _pair_matching_faces(exact)
                if _gem_bad_ids(exact) == set():
                    hb_rooms = exact
                else:
                    print("[提示] 拆分后仍有异常，使用独立原框，需检查输出。")
            except (AssertionError, ValueError, ArithmeticError, IndexError, KeyError):
                print("[提示] 回退为独立空间，未配对。")

    wwr_map = wwr if isinstance(wwr, dict) else {"*": float(wwr)}
    if any(v > 0 for v in wwr_map.values()):
        for room in hb_rooms:
            rh = float(room.user_data.get("height_m", height_m) or height_m)
            for f in room.faces:
                if isinstance(f.type, Wall) and f.boundary_condition == bcs.outdoors:
                    n = f.geometry.normal
                    ratio = _wwr_for_dir(wwr_map, _cardinal_dir(n.x, n.y))
                    if ratio > 0 and f.geometry.area / rh >= 0.8:
                        try:
                            f.apertures_by_ratio(ratio, 0.01)
                        except Exception:
                            pass

    # Geometry only. Do not assign an office program or HVAC to every room.

    model = Model(clean_string(_slug_ascii(model_name)), hb_rooms, units="Meters", tolerance=.001, angle_tolerance=1)
    return model, hb_rooms


def _place_openings(model, symbols, use_windows):
    """Match a plan block to a wall segment, never turn a one-sided door into an exit."""
    from honeybee.aperture import Aperture
    from honeybee.door import Door
    from honeybee.boundarycondition import boundary_conditions as bcs
    from ladybug_geometry.geometry3d import Face3D, Point3D
    from honeybee_ies.writer import model_to_gem
    from honeybee_ies.reader import model_from_gem

    trial = model.duplicate()
    walls = defaultdict(list)
    areas = defaultdict(list)
    faces = {f.identifier: f for r in trial.rooms for f in r.faces}
    for r in trial.rooms:
        level = r.user_data["floor_idx"]
        for f in r.faces:
            if f.type.name == "Floor":
                areas[level].append(Polygon([(v.x,v.y) for v in f.geometry.boundary]))
            if f.type.name != "Wall" or len(f.geometry.boundary) != 4:
                continue
            other = None
            if f.boundary_condition.name == "Surface":
                other = faces[f.boundary_condition.boundary_condition_objects[0]]
                if other.identifier < f.identifier:
                    continue
            elif f.boundary_condition != bcs.outdoors:
                continue
            base = [complex(v.x,v.y) for v in f.geometry.boundary if abs(v.z-r.min.z)<.001]
            if len(base) != 2 or abs(base[1]-base[0]) < .35:
                continue
            a,b = base
            length = abs(b-a)
            walls[level].append((f,other,a,(b-a)/length,length,r.min.z,r.max.z))

    occupied = defaultdict(list)
    count = Counter()
    for level, records in symbols.items():
        if not records:
            continue
        footprint = unary_union(areas[level])
        for kind,x,y,dx,dy in records:
            window = kind == "WIN"
            axis = complex(dx,dy)
            width = abs(axis)
            if not .45 <= width <= 6 or (window and not use_windows):
                continue
            options = []
            for f,other,a,u,length,z,top in walls[level]:
                if abs((axis*u.conjugate()).real) < .998*width:
                    continue
                t = (complex(x,y)-a)*u.conjugate()
                if abs(t.imag) > .25 or not 0 < t.real < length:
                    continue
                options.append((abs(t.imag), f, other, a, u, length, z, top, t.real))
            if not options:
                continue
            _, f, other, a, u, length, z, top, mid = min(options,key=lambda o:o[0])
            if window != (other is None):
                continue
            lo, hi = max(.015,mid-width/2), min(length-.015,mid+width/2)
            if hi-lo < .8*width or any(l < hi+.01 and h > lo-.01 for l,h in occupied[f.identifier]):
                continue
            if window:
                normal = complex(f.normal.x, f.normal.y)
                if any(footprint.covers(Point(q.real,q.imag)) for d in (.08,.2,.35,.5)
                       for q in [a+mid*u+d*normal]):
                    continue
            low, high = z+(.9 if window else .01), min(top-.1,z+(2.4 if window else 2.1))
            if high-low < (0.5 if window else 1.8):
                continue
            p, q = a+lo*u, a+hi*u
            rect = Face3D([Point3D(pt.real,pt.imag,h) for pt,h in
                           ((p,low),(q,low),(q,high),(p,high))])
            ident = kind+str(count[kind]+1)
            if window:
                f.add_aperture(Aperture(ident,rect))
            else:
                f.boundary_condition = other.boundary_condition = bcs.outdoors
                f.add_door(Door(ident+"A",rect))
                other.add_door(Door(ident+"B",rect.flip()))
                f.set_adjacency(other)
            occupied[f.identifier].append((lo,hi))
            count[kind] += 1
            if hi-lo < width-.001:
                count["trim"] += 1

    if not count:
        return model
    # A bad opening must not prevent delivery of the verified geometry.
    reread = model_from_gem(model_to_gem(trial.duplicate(), convert_room_ids=False))
    if (len(reread.rooms) != len(model.rooms)
            or sum(len(f.apertures) for r in reread.rooms for f in r.faces)
                != sum(len(f.apertures) for f in faces.values())
            or sum(len(f.doors) for r in reread.rooms for f in r.faces) != 2*count["DOOR"]):
        raise ValueError("门窗回读数量不符")
    issues = reread.check_all(raise_exception=False)
    if issues:
        raise ValueError(issues[:240])
    print(f"[门窗] 天正图块生成外窗 {count['WIN']} 扇、成对内门 {count['DOOR']} 樘，"
          f"其中 {count['trim']} 处按墙段缩窄。暂按窗台 0.9 m、窗顶 2.4 m、门顶 2.1 m 估算。")
    return trial


def _export_gem(model, out_dir: Path, base_name: str, ascii_gem: bool = False) -> Optional[Path]:
    from honeybee_ies.writer import model_to_gem

    # Use our own 8-character VE IDs. Deriving IDs from Chinese names can collide.
    dup = model.duplicate()
    if ascii_gem:
        for r in dup.rooms:
            r.display_name = r.identifier
    path = out_dir / f"{base_name}.gem"
    path.write_text(model_to_gem(dup, convert_room_ids=False), encoding="utf-8")
    return path


def _export_gbxml(model, out_dir: Path, base_name: str) -> Optional[Path]:
    from honeybee_openstudio.writer import model_to_gbxml

    xml_path = out_dir / f"{base_name}.xml"
    xml_str = model_to_gbxml(model)
    xml_path.write_text(xml_str, encoding="utf-8")
    return xml_path


def _write_csv(hb_rooms, out_path: Path, height_m: float, core_min_area: float = 150.0) -> None:
    from honeybee.boundarycondition import boundary_conditions as bcs
    from honeybee.facetype import Wall

    cols = [
        "floor", "room_id", "name", "area_m2", "height_m", "volume_m3",
        "conditioned", "exterior_wall_m2", "window_m2", "exposure", "perimeter_hint",
        "adjacent_room_ids", "shared_wall_m2", "windows", "internal_doors",
        "cx_m", "cy_m",
    ]
    with out_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in hb_rooms:
            rh = float(r.user_data.get("height_m", height_m) or height_m)
            cond = bool(r.user_data.get("conditioned", True))
            ext_area = sum(
                fc.geometry.area for fc in r.faces
                if isinstance(fc.type, Wall) and fc.boundary_condition == bcs.outdoors
            )
            win_area = sum(ap.geometry.area for fc in r.faces for ap in fc.apertures)
            shared = [fc for fc in r.faces if isinstance(fc.type, Wall)
                      and fc.boundary_condition.name == "Surface"]
            hint = (
                "建议切4.5m周边/核心区"
                if (cond and r.floor_area >= core_min_area and ext_area > 0.1 and "(Core)" not in r.display_name and "(Perim-" not in r.display_name)
                else ""
            )
            w.writerow({
                "floor": r.user_data.get("floor", "F1"),
                "room_id": r.identifier,
                "name": r.display_name,
                "area_m2": round(r.floor_area, 2),
                "height_m": round(rh, 2),
                "volume_m3": round(r.volume, 2),
                "conditioned": "Yes" if cond else "No",
                "exterior_wall_m2": round(ext_area, 2),
                "window_m2": round(win_area, 2),
                "adjacent_room_ids": " ".join(sorted({
                    fc.boundary_condition.boundary_condition_objects[-1] for fc in shared})),
                "shared_wall_m2": round(sum(fc.area for fc in shared), 2),
                "windows": sum(len(fc.apertures) for fc in r.faces),
                "internal_doors": sum(len(fc.doors) for fc in shared),
                "exposure": _room_exposure(r),
                "perimeter_hint": hint,
                "cx_m": r.user_data.get("cx_m", ""),
                "cy_m": r.user_data.get("cy_m", ""),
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


# Floor-tagged plan sheets. A prefix on an xref is not itself a wall layer.
_PLAN_LEVEL = re.compile(r"^(?:地下(?P<b>\d+)层|B(?P<bb>\d+)(?:F|层)?|F(?P<f>\d+)|(?P<n>\d+)(?:F|层|楼))(?=$|[\s墙柱门窗_$|.-])", re.I)
_INDEX = ".cad2ies-levels.json"


def _level(layer):
    m = _PLAN_LEVEL.match(layer.strip())
    if m is None:
        return None
    return -int(m[1] or m[2]) if m[1] or m[2] else int(m[3] or m[4])


def _level_name(k):
    return f"{k}F" if k > 0 else f"B{-k}"


def _wall_profile(lines):
    profile = defaultdict(list)
    for line in lines:
        for p, q in zip(line.coords, list(line.coords)[1:]):
            (x, y), (u, v) = sorted((p, q))
            if hypot(u-x, v-y) > .1:
                profile[round(u-x, 2), round(v-y, 2)].append((x, y))
    return profile


def _register(reference, moving):
    """Vote for a translation using like wall segments, then verify position agreement."""
    votes = Counter((round(x-u, 3), round(y-v, 3))
                    for key in reference.keys() & moving.keys()
                    if len(reference[key]) * len(moving[key]) < 2000
                    for x, y in reference[key] for u, v in moving[key])
    if not votes:
        return None
    (dx, dy), count = votes.most_common(1)[0]
    def signature(profile, a, b):
        return {(round(x+a, 2), round(y+b, 2), key)
                for key, points in profile.items() for x, y in points}
    left, right = signature(reference, 0, 0), signature(moving, dx, dy)
    if count >= 4 and 2 * len(left & right) >= .45 * (len(left) + len(right)):
        return dx, dy
    return None


@dataclass
class _Plan:
    number: int
    walls: list
    openings: list
    labels: list
    rooms: list
    height: float
    symbols: list = field(default_factory=list)


def _write_stack(plans, folder, clean_files):
    folder.mkdir(parents=True, exist_ok=True)
    index = {}
    for plan in plans:
        name = _level_name(plan.number)
        clean = folder / "底图" / (name + "_clean_underlay.dxf")
        clean.parent.mkdir(exist_ok=True)
        _write_clean_underlay(clean, plan.walls, plan.openings, plan.labels, 1, (0, 0))
        clean_files.append(clean)
        rev_plan = _audit_room_labels(plan.rooms, {plan.number: plan.labels})
        draft = _write_editable(clean, plan.rooms, plan.height, plan.symbols, review_items=rev_plan)
        dest = folder / (name + "_edit_rooms.dxf")
        draft.replace(dest)
        index[str(plan.number)] = {
            "height": plan.height,
            "frames": [[r.polygon_m.wkb_hex, r.name] for r in plan.rooms],
        }
        print(f"[分层] {name} · {len(plan.rooms)} 框 · {dest.name}")
    if len(plans) > 1:
        (folder / _INDEX).write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")


def _sheet_plans(entities, labels, scale, heights, wall_keys, bridge_keys, args, out_dir, clean_files, symbols):
    tagged = defaultdict(list)
    shared = []
    for e in entities:
        layer = e.dxf.layer
        leaf = re.split(r"\$\d+\$|\|", layer)[-1]
        if e.dxftype() in CLUTTER_TYPES or CLUTTER_LAYER_RE.search(leaf):
            continue
        opening = _layer_matches(leaf, bridge_keys)
        if not opening and not _layer_matches(leaf, wall_keys + ["柱", "COLUMN"]):
            continue
        level = _level(layer)
        for line in _entity_to_lines(e):
            metric = LineString([(x*scale, y*scale) for x, y in line.coords])
            if level and not opening and _layer_matches(leaf, wall_keys):
                tagged[level].append(metric)
            else:
                shared.append((level, opening, metric))
    tagged = {k: v for k, v in tagged.items() if len(v) >= 4}
    if len(tagged) < 2:
        return []
    profiles = {k: _wall_profile(v) for k, v in tagged.items()}
    # Only stack consecutive floors with independently confirmed translations.
    runs = []
    for k in sorted(tagged):
        run = runs[-1] if runs else {}
        shift = None
        if run and k == max(run)+1:
            shift = _register(profiles[next(iter(run))], profiles[k])
        if shift is None:
            runs.append({k: (0, 0)})
        else:
            run[k] = shift
    primary = max(runs, key=lambda r: (len(r), min(r) > 0, sum(len(tagged[i]) for i in r)))
    if len(primary) < 2:
        return []
    bounds = {k: box(*unary_union(lines).bounds) for k, lines in tagged.items()}
    ref = bounds[next(iter(primary))]
    result, others = [], []
    for k, lines in sorted(tagged.items()):
        region = bounds[k].buffer(2.0)
        ox, oy = bounds[k].bounds[:2]
        if k in primary:
            dx, dy = primary[k]
            ox, oy = ref.bounds[0]-dx, ref.bounds[1]-dy
        walls = [translate(g, -ox, -oy) for g in lines]
        openings = []
        for lvl, opening, g in shared:
            if lvl not in (None, k) or not region.covers(g):
                continue
            (openings if opening else walls).append(translate(g, -ox, -oy))
        words = [(text, Point(pt.x*scale-ox, pt.y*scale-oy)) for text, pt in labels
                 if region.covers(Point(pt.x*scale, pt.y*scale))]
        height = _floor_height(heights, list(primary).index(k) if k in primary else 0)
        try:
            sheet_min_area = args.min_area if args.min_area is not None else 1.0
            rooms = _extract_mode_b(walls, openings, words, 1, k, height, args.close_mm, sheet_min_area)
        except (ValueError, ArithmeticError, GEOSException) as exc:
            print(f"[提示] {_level_name(k)} 自动围合失败，保留该层底图。{exc}")
            rooms = []
        rooms = [r for r in rooms if not (args.outdoor and re.search(args.outdoor, r.name, re.I))]
        for room in rooms:
            room.floor = _level_name(k)
        plan = _Plan(k, walls, openings, words, rooms, height)
        plan.symbols = [(kind, x*scale-ox, y*scale-oy, dx*scale, dy*scale)
                        for level,kind,x,y,dx,dy in symbols
                        if level in (None,k) and region.covers(Point(x*scale,y*scale))
                        and .45 <= hypot(dx,dy)*scale <= 6]
        (result if k in primary else others).append(plan)
    if others:
        print("[分层] 以下非标准层单独保留，不并入主模型。")
        other_folder = out_dir / "其他楼层"
        if other_folder.exists():
            other_folder = Path(tempfile.mkdtemp(prefix="其他楼层_", dir=out_dir))
        for plan in others:
            _write_stack([plan], other_folder, clean_files)
    print("[分层] 主模型按共同墙线对齐：" + "、".join(_level_name(p.number) for p in result))
    return result


def _read_stack(first, args, heights):
    """Reopen only sibling DXFs. Compare to the last export, never overwrite a sibling."""
    index = json.loads((first.parent / _INDEX).read_text(encoding="utf-8"))
    source = next((int(k) for k in index if first.name.lower() ==
                   f"{_level_name(int(k))}_edit_rooms.dxf".lower()), None)
    if source is None:
        return []
    plans, previous = {}, {}
    for j, k in enumerate(sorted(map(int, index))):
        info = index[str(k)]
        path = first.parent / (_level_name(k) + "_edit_rooms.dxf")
        doc = ezdxf.readfile(path)
        if doc.units != 6:
            raise ValueError(f"{path.name} 已更换单位")
        symbols = []
        entities = list(_iter_entities(doc.modelspace(), symbols=symbols))
        walls, openings, _ = _linework(entities, ["01_WALLS"], ["02_OPENINGS"])
        labels = _collect_labels(entities, [])
        height = _floor_height(heights, j) if args.height else _parse_heights(info["height"])[0]
        stack_min_area = args.min_area
        if stack_min_area is None:
            raw_ma = doc.ezdxf_metadata().get("CAD2IES_MIN_AREA_M2", "")
            try:
                stack_min_area = max(0.05, float(raw_ma)) if raw_ma and float(raw_ma) > 0 else 1.0
            except ValueError:
                stack_min_area = 1.0
        rooms = _extract_mode_a(entities, ["IES_ROOMS"], [], 1, height, stack_min_area, 0, k)
        for room in rooms:
            room.floor = _level_name(k)
        plans[k] = _Plan(k, walls, openings, labels, rooms, height, [s[1:] for s in symbols])
        previous[k] = [from_wkb(hexstr) for hexstr, _ in info["frames"]]
    ref = plans[source]
    original = previous[source]
    changed = [p for p in original if not any(p.normalize().equals_exact(r.polygon_m.normalize(), 1e-5)
                                              for r in ref.rooms)]
    added = [r for r in ref.rooms if not any(r.polygon_m.normalize().equals_exact(p.normalize(), 1e-5)
                                            for p in original)]
    # Keep a split/merge atomic: never remove a room if its replacement conflicts.
    edits = [([p], []) for p in changed]
    for r in added:
        old = [p for p in changed if p.intersection(r.polygon_m).area > .001]
        group = (old, [r])
        for part in edits[:]:
            if set(part[0]) & set(old):
                edits.remove(part)
                group[0].extend(p for p in part[0] if p not in group[0])
                group[1].extend(part[1])
        edits.append(group)
    print(f"[标准层] {first.name} 改动：移除 {len(changed)}，增加 {len(added)}。")
    if not ref.rooms and original:
        print("[标准层] 来源层已清空，只清空本层。")
        return list(plans.values())

    def same_local(plan, patch):
        # A room name difference or a changed wall layout means a local exception.
        def names(p):
            return {t for t, pt in p.labels if patch.covers(pt) and not re.fullmatch(r"Room_\d+", t)}
        if names(plan) - names(ref):
            return False
        near = patch.buffer(.35)
        def edges(p):
            return unary_union([g.intersection(near) for g in p.walls if near.intersects(g)])
        a, b = edges(ref), edges(plan)
        return min(a.length, b.length) > .2 and (
            a.difference(b.buffer(.06)).length + b.difference(a.buffer(.06)).length
            < .12 * (a.length + b.length))

    for k, plan in plans.items():
        if k == source:
            continue
        removed = inserted = skipped = 0
        for old, new in edits:
            patch = unary_union(old + [r.polygon_m for r in new])
            if not same_local(plan, patch):
                skipped += 1
                continue
            matches = []
            for p in old:
                # Target must still have its own untouched version of this contour.
                candidates = [r for r in plan.rooms if r.polygon_m.intersects(p)
                              and r.polygon_m.symmetric_difference(p).area < .08*p.area
                              and any(r.polygon_m.normalize().equals_exact(g.normalize(), 1e-5)
                                      for g in previous[k])]
                if len(candidates) == 1:
                    matches.append(candidates[0])
            if len(matches) != len(old) or any(
                    other.polygon_m.intersection(r.polygon_m).area > .00001
                    for r in new for other in plan.rooms if other not in matches):
                skipped += 1
                continue
            for r in matches:
                plan.rooms.remove(r)
                removed += 1
            for r in new:
                poly = r.polygon_m
                name, hits = _pick_room_name(poly, plan.labels, .15, r.name)
                if not hits and r.labels:
                    plan.labels.append((name, poly.representative_point()))
                plan.rooms.append(RoomPoly(_level_name(k), k, 0, name, hits, poly, poly.area))
                inserted += 1
        print(f"[同步] {_level_name(k)} 移除 {removed}，增加 {inserted}，保留差异 {skipped} 组。")
    return list(plans.values())


def _desktop_csv(src: Path, out_dir: Path) -> int:
    """Dispatch only known column sets, keeping the original sheet intact."""
    import check_tools
    import room_params
    try:
        with src.open(encoding="utf-8-sig", newline="") as stream:
            columns = set(next(csv.reader(stream), []))
        if {"construction", "material", "thickness_mm"} <= columns:
            check_tools.compute_uvalues(src, out_dir / f"{src.stem}_uvalues.csv")
        elif "area_m2" in columns and {"cooling_kw", "heating_kw", "cooling_w", "heating_w"} & columns:
            check_tools.check_loads(src, out_csv=out_dir / f"{src.stem}_loads_check.csv")
        elif {"room_id", "name", "area_m2"} <= columns:
            room_params.generate_params(src, out_dir / f"{src.stem}_params.csv")
        else:
            print("[提示] 请使用工具导出的房间清单、材料分层表或逐室负荷表。")
            return 1
    except (OSError, ValueError, csv.Error) as exc:
        print(f"[提示] 请检查文件是否为 UTF-8 CSV，或关闭占用的表格。{exc}")
        return 1
    os.startfile(out_dir)
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="CAD DXF -> IES VE (.gem) + gbXML (.xml) + clean underlay DXF")
    ap.add_argument("dxf", nargs="*", help="一个或多个 .dwg / .dxf 文件（多个文件会按层高竖向叠楼）")
    ap.add_argument("--mode", choices=["auto", "rooms", "walls"], default="auto")
    ap.add_argument("--room-layer", default="IES_ROOMS", help="模式 A 房间闭合线图层关键词")
    ap.add_argument("--wall-layer", default="WALL,墙,A-WALL,AE-WALL")
    ap.add_argument("--bridge-layer", default="HEADER,OPENING,DOOR,WIN,门,窗")
    ap.add_argument("--label-layer", default="", help="留空则搜索所有非杂项图层文字")
    ap.add_argument("--units", choices=["auto", "mm", "cm", "m", "in", "ft"], default="auto")
    ap.add_argument("--height", type=str, default=None, help="层高 (m)，支持单值 3.6 或按层逗号分隔 4.5,3.6,3.6")
    ap.add_argument("--wwr", type=str, default="0", help="外墙窗墙比，支持单值 0.25 或分朝向 N:0.2,S:0.4,E:0.3,W:0.3")
    ap.add_argument("--ascii-gem", action="store_true", help="GEM 内仅写 ASCII 编号（防止老版/英文版 IES VE 中文乱码），中文名仍保留在 CSV/Excel")
    ap.add_argument("--split-core", action="store_true", help="将大面积空调空间自动切分为核心区 + 周边区")
    ap.add_argument("--core-depth", type=float, default=4.5, help="周边区进深 (m)，默认 4.5")
    ap.add_argument("--core-min-area", type=float, default=150.0, help="触发周边/核心区切分的最小面积 (m²)")
    ap.add_argument("--snap-wall-mm", type=float, help="模式 A 墙缝吸附上限 (mm)，默认 250，编辑图默认 0")
    ap.add_argument("--close-mm", type=float, default=500.0, help="模式 B 封门洞半径 (mm)")
    ap.add_argument("--min-area", type=float, default=None, help="最小房间面积 (m²)，默认沿用编辑图保存的阈值或 1.0")
    ap.add_argument("--outdoor", default=r"DECK|PORCH|COVERED|BALCONY|TERRACE|阳台|露台|雨棚")
    ap.add_argument("--unconditioned", default=r"GARAGE|车库|机房|设备|配电|储藏|楼梯|STAIR")
    ap.add_argument("--clean-dxf", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--out", default="", help="输出目录，默认在输入文件旁新建 <文件名>_ies")
    ap.add_argument("--preview", action="store_true", help="额外输出平面 PNG")
    ap.add_argument("--desktop", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--single", action="store_true", help="只转换所选图，关闭自动拆层与跨层同步")
    ap.add_argument("--no-block-openings", action="store_true", help="不按天正图块估算门窗")
    ap.add_argument("--allow-partial", action="store_true", help="多层导入存在缺图/坏图时允许输出部分草稿（状态标 PARTIAL，不发布为正式成果）")
    a = ap.parse_args(argv)
    if not a.dxf:
        from tkinter import Tk, filedialog
        root = Tk()
        root.withdraw()
        types = [("CAD", "*.dwg *.dxf")]
        if a.desktop:
            types.append(("房间、材料或负荷表", "*.csv"))
        a.dxf = list(filedialog.askopenfilenames(title="选择图纸或单张表格", filetypes=types))
        root.destroy()
        if not a.dxf:
            return 0
    heights: Optional[List[float]] = None
    if a.height is not None:
        try:
            heights = _parse_heights(a.height)
        except ValueError as ex:
            ap.error(str(ex))
    try:
        wwr_map = _parse_wwr(a.wwr)
    except ValueError as ex:
        ap.error(str(ex))

    first = Path(a.dxf[0]).resolve()
    base_name = first.stem if len(a.dxf) == 1 else f"{first.stem}_multi"
    out_dir = Path(a.out).resolve() if a.out else first.parent / f"{base_name}_ies"
    # Keep previous work intact and never show an old GEM after an empty run.
    if not a.out and out_dir.exists() and any(out_dir.iterdir()):
        out_dir = Path(tempfile.mkdtemp(prefix=base_name+"_ies_"+time.strftime("%H%M%S")+"_",dir=first.parent))
    out_dir.mkdir(parents=True, exist_ok=True)
    if a.desktop and any(Path(p).suffix.lower() == ".csv" for p in a.dxf):
        if len(a.dxf) != 1:
            print("[提示] 每次单独拖入一张 CSV 表格。")
            return 1
        return _desktop_csv(first, out_dir)

    room_keys = _split_csv_arg(a.room_layer)
    wall_keys = _split_csv_arg(a.wall_layer)
    bridge_keys = _split_csv_arg(a.bridge_layer)
    label_keys = _split_csv_arg(a.label_layer)

    all_rooms: List[RoomPoly] = []
    skipped_outdoor: List[str] = []
    clean_files: List[Path] = []
    failed_inputs: List[dict] = []
    labels_by_floor: dict[int, List[Tuple[str, Point]]] = defaultdict(list)
    saved_snap_by_floor: dict[int, float] = {}
    floor_thresholds: List[dict] = []
    used_modes: List[str] = []
    notes: List[str] = []
    stack = []
    by_floor = {}

    for fidx, dxf_arg in enumerate(a.dxf, start=1):
        dxf_path = Path(dxf_arg).resolve()
        if not dxf_path.exists():
            print(f"[错误] 找不到文件: {dxf_path}")
            failed_inputs.append({"input": dxf_path.name, "reason": "not_found"})
            continue
        try:
            doc = _drawing(dxf_path)
        except (ValueError, OSError, ezdxf.DXFError, subprocess.SubprocessError) as ex:
            print(f"[提示] {dxf_path.name} 读取失败，请另存为普通 DXF。{ex}")
            failed_inputs.append({"input": dxf_path.name, "reason": "read_error", "error_type": type(ex).__name__})
            continue
        saved_height = doc.ezdxf_metadata().get("CAD2IES_HEIGHT_M", "")
        saved_snap_raw = doc.ezdxf_metadata().get("CAD2IES_SNAP_WALL_MM", "")
        saved_origin_raw = doc.ezdxf_metadata().get("CAD2IES_ORIGIN_M", "")
        saved_min_area_raw = doc.ezdxf_metadata().get("CAD2IES_MIN_AREA_M2", "")
        if a.min_area is not None:
            cur_min_area = max(0.05, float(a.min_area))
            cur_min_area_src = "cli"
        else:
            cur_min_area = 1.0
            cur_min_area_src = "default"
            if saved_min_area_raw:
                try:
                    ma_val = float(saved_min_area_raw)
                    if ma_val > 0:
                        cur_min_area = max(0.05, ma_val)
                        cur_min_area_src = "dxf_metadata"
                except ValueError:
                    pass
        saved_origin_m = (0.0, 0.0)
        if saved_origin_raw and "," in saved_origin_raw:
            try:
                ox_s, oy_s = saved_origin_raw.split(",", 1)
                saved_origin_m = (float(ox_s), float(oy_s))
            except ValueError:
                saved_origin_m = (0.0, 0.0)
        editing = bool(saved_height) or ("_edit_rooms" in dxf_path.stem.lower() and "IES_ROOMS" in doc.layers)
        if heights is None:
            try:
                saved = float(saved_height) if len(a.dxf) == 1 and saved_height else 0
            except ValueError:
                saved = 0
            if 0 < saved < 100:
                heights = [saved]
                print(f"[编辑图] 沿用层高 {saved:g} 米。")
            else:
                raw_h = input("层高（米，可逗号分隔如 4.5,3.6），按回车使用 3.0：").strip() if a.desktop else ""
                try:
                    heights = _parse_heights(raw_h or "3.0")
                except ValueError as ex:
                    ap.error(str(ex))
        cur_height = _floor_height(heights, fidx - 1)
        unit, scale, unit_src = _detect_units(doc, a.units)
        if a.desktop and a.units == "auto" and not unit_src.startswith("$INSUNITS"):
            prompt = input(f"未标单位，推测 {unit}。回车接受或输入 mm / cm / m / in / ft：").strip().lower()
            if prompt in UNIT_SCALES:
                unit,scale,unit_src = _detect_units(doc,prompt)
        symbols = []
        entities = list(_iter_entities(doc.modelspace(), symbols=symbols))
        _restore(entities, dxf_path, scale)
        labels = _collect_labels(entities, label_keys)
        walls, openings, fallback = _linework(entities, wall_keys, bridge_keys)
        outlines = [p for e in entities if
                    (e.dxf.layer.upper() in {k.upper() for k in room_keys} or
                     (e.dxf.layer.upper().startswith("IES") and _parse_floor_layer(e.dxf.layer) is not None))
                    and (p := _entity_to_closed_poly(e)) is not None]
        if len(a.dxf) == 1 and not a.single and a.mode == "auto":
            if (first.parent / _INDEX).is_file() and first.suffix.lower() == ".dxf":
                try:
                    stack = _read_stack(first, a, heights)
                except (OSError, ValueError, KeyError, TypeError, GEOSException, ezdxf.DXFError) as exc:
                    print(f"[提示] 无法读取同组楼层，按单层处理。{exc}")
            elif not editing and not outlines:
                stack = _sheet_plans(entities, labels, scale, heights, wall_keys, bridge_keys, a, out_dir, clean_files, symbols)
            if stack:
                folder = out_dir / "标准层编辑"
                if folder.exists():
                    folder = Path(tempfile.mkdtemp(prefix="标准层编辑_", dir=out_dir))
                _write_stack(stack, folder, clean_files)
                by_floor = {p.number: p.symbols for p in stack}
                for plan in stack:
                    labels_by_floor[plan.number].extend(plan.labels)
                all_rooms = [room for plan in stack for room in plan.rooms]
                for room in all_rooms:
                    if a.unconditioned and re.search(a.unconditioned, room.name, re.I):
                        room.conditioned = False
                heights = [plan.height for plan in stack]
                used_modes.append("标准层 " + "、".join(_level_name(plan.number) for plan in stack))
                print(f"[编辑] {folder}")
                print("在此文件夹修改任意一层，保存后单独拖回入口，同步到布局相同处。")
                break
        if not walls:
            walls = [LineString(p.exterior.coords) for p in outlines] or fallback
            if not outlines and fallback:
                notes.append("未找到墙层，暂用 0 层候选线，可能混有杂线。")
        openings, labels = _near_plan(walls,openings,labels,scale)
        coords = [line.bounds for line in walls + openings]
        local_origin = (min(t[0] for t in coords),min(t[1] for t in coords)) if coords else (0,0)
        if not clean_files:
            shared_origin = (0,0) if editing else tuple(k*scale for k in local_origin)
        origin = tuple(k/scale for k in shared_origin)
        underlay_path = out_dir / f"{dxf_path.stem}_clean_underlay.dxf"
        if underlay_path in clean_files:
            underlay_path = out_dir / f"{dxf_path.stem}_F{fidx}_clean_underlay.dxf"
        ent_cnt,lbl_cnt = _write_clean_underlay(underlay_path,walls,openings,labels,scale,origin)
        clean_files.append(underlay_path)
        print(f"[底图] {underlay_path.name} · {len(walls)} 条墙线，{len(openings)} 条门窗线，{lbl_cnt} 个文字")
        # Never regenerate deleted rooms, even when the user deleted the last frame.
        mode = "rooms" if editing and a.mode == "auto" else a.mode
        floor_rooms = []
        extract_stats: dict = {}
        if mode in ("auto", "rooms"):
            try:
                snap = a.snap_wall_mm if a.snap_wall_mm is not None else (0 if editing else 250)
                floor_rooms = _extract_mode_a(entities,room_keys,label_keys,scale,cur_height,
                                              cur_min_area,snap,fidx,stats_out=extract_stats)
            except (GEOSException,ValueError,ArithmeticError) as ex:
                print(f"[提示] 闭合线有误，保留底图。{ex}")
            if floor_rooms:
                mode = "rooms"
            elif mode == "auto":
                mode = "walls"
        if mode == "walls":
            try:
                # Structural returns often occupy the open ends of a wall in CAD.
                columns = [line for e in entities
                           if re.fullmatch(r"(?:A[-_])?(?:COLUMN|COL|柱|结构柱|构造柱)",e.dxf.layer,re.I)
                           for line in _entity_to_lines(e)]
                floor_rooms = _extract_mode_b(walls + columns if walls else [], openings, labels, scale, fidx,
                                               cur_height, a.close_mm, cur_min_area, stats_out=extract_stats)
            except (ValueError,ArithmeticError,GEOSException) as ex:
                print(f"[提示] 自动围合失败，已保留底图。{ex}")
        for room in floor_rooms:
            room.polygon_m = translate(room.polygon_m, -shared_origin[0], -shared_origin[1])
            if editing:
                # Keep model coords local while carrying original CAD origin offset for revision centroid matching (#24)
                room.origin_x_m = float(saved_origin_m[0])
                room.origin_y_m = float(saved_origin_m[1])
            else:
                room.origin_x_m = float(shared_origin[0])
                room.origin_y_m = float(shared_origin[1])

        used_modes.append(f"{dxf_path.name}:{'模式A(闭合房间线)' if mode == 'rooms' else '模式B(墙线自动扣房)'}")
        # footprint report for quick unit sanity check
        if floor_rooms:
            un = unary_union([r.polygon_m for r in floor_rooms])
            bx0, by0, bx1, by1 = un.bounds
            print(f"[读取] {dxf_path.name} | 单位: {unit} ({unit_src}) | 模式: {mode} | 房间: {len(floor_rooms)} | 外包尺寸: {bx1-bx0:.1f}m × {by1-by0:.1f}m")
        else:
            print(f"[读取] {dxf_path.name} | 单位: {unit} ({unit_src}) | 模式: {mode} | 识别到 0 个房间")

        start = len(all_rooms)
        local_symbols = [(kind,x*scale-shared_origin[0],y*scale-shared_origin[1],dx*scale,dy*scale)
                         for _,kind,x,y,dx,dy in symbols if .45 <= hypot(dx,dy)*scale <= 6]
        if len({r.floor_idx for r in floor_rooms}) == 1:
            by_floor[floor_rooms[0].floor_idx] = local_symbols
        for rp in floor_rooms:
            if mode == "walls" and a.outdoor and re.search(a.outdoor, rp.name, re.I):
                skipped_outdoor.append(f"{rp.floor}:{rp.name}")
                continue
            if a.unconditioned and re.search(a.unconditioned, rp.name, re.I):
                rp.conditioned = False
            all_rooms.append(rp)

        # Record valid room labels in the exact same meter coordinate system as room.polygon_m,
        # sharing the exact same IES_F<n> layer + text-prefix floor assignment as _extract_mode_a (#21).
        dxf_floors = sorted({r.floor_idx for r in all_rooms[start:]}) or [fidx]
        floor_thresholds.append({
            "input": dxf_path.name,
            "floors": [f"F{dfi}" for dfi in dxf_floors],
            "min_area_m2": round(cur_min_area, 4),
            "source": cur_min_area_src,
            "filtered_small_count": int(extract_stats.get("filtered_small_count", 0)),
        })
        if editing and saved_snap_raw:
            try:
                saved_snap_val = float(saved_snap_raw)
                if saved_snap_val > 0:
                    for dfi in dxf_floors:
                        saved_snap_by_floor[dfi] = saved_snap_val
            except ValueError:
                pass
        kept_pts = {(word, round(pt.x, 6), round(pt.y, 6)) for word, pt in labels}
        raw_split = _split_labels_by_floor(entities, label_keys, dxf_floors)
        cur_labels_by_fl: dict[int, List[Tuple[str, Point]]] = defaultdict(list)
        for dfi, fl_lbls in raw_split.items():
            for word, pt in fl_lbls:
                if (word, round(pt.x, 6), round(pt.y, 6)) not in kept_pts:
                    continue
                pt_m = Point(pt.x * scale - shared_origin[0], pt.y * scale - shared_origin[1])
                cur_labels_by_fl[dfi].append((word, pt_m))
        for dfi, lbls in cur_labels_by_fl.items():
            labels_by_floor[dfi].extend(lbls)

        if mode == "walls":
            try:
                # Pre-assign deterministic sequential RM IDs so _edit_rooms.dxf carries the exact
                # same IDs that _build_honeybee_model will write in this run (#24).
                for k, rp in enumerate(all_rooms[start:], start=start + 1):
                    if not rp.room_id:
                        rp.room_id = f"RM{k:06d}"
                draft_review = _audit_room_labels(
                    all_rooms[start:], cur_labels_by_fl, skip_outdoor_re=a.outdoor or "",
                )
                model_snap_mm = a.snap_wall_mm if a.snap_wall_mm is not None else 250.0
                draft = _write_editable(
                    underlay_path, all_rooms[start:], cur_height, local_symbols,
                    review_items=draft_review, snap_wall_mm=model_snap_mm,
                    origin_m=(float(shared_origin[0]), float(shared_origin[1])),
                    min_area_m2=cur_min_area,
                )
                rev_msg = f"，红圈待复核 {len(draft_review)} 处（IES_REVIEW 层可开关）" if draft_review else ""
                print(f"[可编辑图] {draft} · {len(all_rooms)-start} 个绿框{rev_msg}")
                notes.append("打开 " + draft.name + "，删错框、补漏框，保存后把这份图拖回桌面工具。")
            except (OSError, ValueError, ezdxf.DXFError) as ex:
                print(f"[提示] 可编辑图写入失败，继续导出模型。{ex}")

    def _archive_stale_deliverables() -> str:
        stale_names = [
            f"{base_name}.gem",
            f"{base_name}.xml",
            f"{base_name}_rooms.csv",
            f"{base_name}_params.csv",
            f"{base_name}_params.xlsx",
            f"{base_name}_3d.html",
            f"{base_name}_待确认清单.txt",
            f"{base_name}_review_labels.csv",
            f"{base_name}_preview.png",
        ]
        stale_existing = [out_dir / fn for fn in stale_names if (out_dir / fn).exists()]
        if not stale_existing:
            return ""
        arch_dir = out_dir / f"_previous_valid_{time.strftime('%Y%m%d_%H%M%S')}"
        suffix = 1
        while arch_dir.exists():
            suffix += 1
            arch_dir = out_dir / f"_previous_valid_{time.strftime('%Y%m%d_%H%M%S')}_{suffix}"
        arch_dir.mkdir(parents=True, exist_ok=True)
        for sf in stale_existing:
            shutil.move(str(sf), str(arch_dir / sf.name))
        return arch_dir.name

    def _write_manifest(
        status: str,
        published: List[Path],
        archived_dir: str = "",
        ov_list=None,
        draft_files: Optional[List[Path]] = None,
        review_count: int = 0,
        review_csv: Optional[Path] = None,
    ) -> None:
        manifest = {
            "status": status,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "base_name": base_name,
            "inputs": [str(Path(p).resolve()) for p in a.dxf],
            "failed_inputs": failed_inputs,
            "published_files": [p.name for p in published if p and p.exists()],
            "clean_underlays": [p.name for p in clean_files if p and p.exists()],
            "floor_thresholds": floor_thresholds,
            "review_labels_count": review_count,
        }
        if review_csv and review_csv.exists():
            manifest["review_labels_csv"] = str(review_csv.relative_to(out_dir)).replace("\\", "/")
        if draft_files:
            manifest["draft_files"] = [
                str(p.relative_to(out_dir)).replace("\\", "/") for p in draft_files if p and p.exists()
            ]
        if archived_dir:
            manifest["archived_previous_dir"] = archived_dir
        if ov_list:
            manifest["overlaps"] = [
                {"floor": fl, "room_a": na, "room_b": nb, "overlap_m2": ov}
                for fl, na, nb, ov in ov_list
            ]
        (out_dir / "run_manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    if failed_inputs and not a.allow_partial:
        archived_rel = _archive_stale_deliverables()
        _write_manifest("FAILED_INPUT", [], archived_dir=archived_rel)
        print("\n[错误] 部分输入图纸缺失或读取失败，已中止正式模型导出（避免生成缺层半成品）：")
        for fi in failed_inputs:
            print(f"  - {fi['input']}: {fi['reason']}")
        if archived_rel:
            print(f"  [隔离] 目录中上一版旧成果已移至 {archived_rel}/ 备查。")
        print("请补齐或修复上述图纸后重跑；如确需仅导出已读成功的楼层草稿，可显式加 --allow-partial。")
        return 2

    if not clean_files:
        archived_rel = _archive_stale_deliverables()
        _write_manifest("FAILED_NO_INPUT", [], archived_dir=archived_rel)
        return 1
    if not all_rooms:
        archived_rel = _archive_stale_deliverables()
        _write_manifest("UNDERLAY_ONLY", [], archived_dir=archived_rel)
        if a.desktop:
            os.startfile(out_dir)
        print("\n[提示] 这次没有提取出 3D 房间，但精简底图已导出。建议：")
        if archived_rel:
            print(f"  [隔离] 目录中上一版旧成果已移至 {archived_rel}/ 备查，避免被误读为本轮输出。")
        print("  1. 用 IES VE 的 Attach DXF / ConstructDXF 导入上面的 _clean_underlay.dxf；或者")
        print("  2. 在可编辑图的 IES_ROOMS 层用 BO 或 PL 补闭合框，保存后重跑。")
        return 0

    # Recompute consistent per-floor z_m and height_m across all collected floors
    # (supports both single multi-layer DXF with IES_F1/IES_F2 and multiple DXF files).
    floor_indices = [p.number for p in stack] if stack else sorted({rp.floor_idx for rp in all_rooms})
    pos_map = {fi: pos for pos, fi in enumerate(floor_indices)}
    for rp in all_rooms:
        pos = pos_map[rp.floor_idx]
        rp.height_m = _floor_height(heights or [3.0], pos)
        rp.z_m = _floor_z(heights or [3.0], pos)

    # Keep editable outlines as drawn. Centre lines belong to the model only.
    # For round-tripped _edit_rooms.dxf (#23): unmodified auto frames reuse the saved
    # centerline snap gap so interior partitions stay paired, while human-edited/added
    # frames stay fixed and are never double-snapped.
    gap = (a.snap_wall_mm if a.snap_wall_mm is not None else (258 if stack else 250)) / 1000
    reference = joined = None
    for fi in floor_indices:
        group = [r for r in all_rooms if r.floor_idx == fi]
        if a.snap_wall_mm is not None:
            fl_gap = a.snap_wall_mm / 1000.0
            fixed_idx: set[int] = set()
        elif stack:
            fl_gap = 0.258
            fixed_idx = set()
        elif not editing:
            fl_gap = gap
            fixed_idx = set()
        else:
            fl_gap = saved_snap_by_floor.get(fi, 0.0) / 1000.0
            fixed_idx = {i for i, r in enumerate(group) if not r.auto_frame}
        if fl_gap <= 0:
            reference = joined = None
            continue
        names = [r.name for r in group]
        tol = min(.13, fl_gap) if stack else 0
        try:
            # The 5 mm extraction grid must not round new diagonal intersections.
            # A saved/reopened DXF already has floating precision.
            frames = _match_storey([set_precision(r.polygon_m, 0) for r in group],
                                    names, reference, tol)
            shapes = _join_partitions(frames, fl_gap, fixed_indices=fixed_idx)
            shapes = _match_storey(shapes, names, joined, tol)
            if sum(p.area for p in shapes) - unary_union(shapes).area > 1e-6:
                raise ValueError("共墙修正产生重叠，跳过本层修正。")
            reference, joined = (frames,names), (shapes,names)
            for room, shape in zip(group, shapes):
                room.polygon_m = shape
        except (ValueError, GEOSException) as exc:
            reference = joined = None
            print(f"[提示] {_level_name(fi)} 保留原框。{exc}")

    if a.split_core:
        before_n = len(all_rooms)
        all_rooms = _split_perimeter_core(all_rooms, depth_m=a.core_depth, min_area_m2=a.core_min_area)
        if len(all_rooms) != before_n:
            print(f"[分区] 周边/核心区切分（进深 {a.core_depth:g}m）：{before_n} -> {len(all_rooms)} 个空间")

    overlaps = _find_floor_overlaps(all_rooms, tol_m2=0.01)
    if overlaps:
        archived_rel = _archive_stale_deliverables()
        _write_manifest("FAILED_OVERLAP", [], archived_dir=archived_rel, ov_list=overlaps)
        print("\n[错误] 检测到同层房间轮廓实体重叠，已中止正式 GEM 与面积汇总导出（底图/编辑图已保留）：")
        for fl, na, nb, ov in overlaps[:20]:
            print(f"  - [{fl}] 「{na}」与「{nb}」重叠 {ov:.3f} m²")
        if archived_rel:
            print(f"  [隔离] 目录中上一版旧成果已移至 {archived_rel}/ 备查，避免被误读为本轮输出。")
        print("请先在 CAD 编辑图中修正重叠框后重跑。")
        return 2

    default_h = heights[0] if heights else 3.0
    model, hb_rooms = _build_honeybee_model(all_rooms, base_name, default_h, wwr_map, bool(stack) and not a.split_core)
    if model is None or not hb_rooms:
        archived_rel = _archive_stale_deliverables()
        _write_manifest("FAILED_MODEL", [], archived_dir=archived_rel)
        print("[错误] 未能生成有效 3D 模型。")
        return 1

    if not a.no_block_openings and any(by_floor.values()):
        try:
            model = _place_openings(model, by_floor, not any(wwr_map.values()))
            hb_rooms = model.rooms
        except Exception as ex:
            print(f"[提示] 门窗未通过回读，保留原有模型。{ex}")
    is_partial = bool(failed_inputs)
    archived_partial_rel = _archive_stale_deliverables() if is_partial else ""
    export_dir = (out_dir / "partial_draft") if is_partial else out_dir
    if is_partial:
        export_dir.mkdir(parents=True, exist_ok=True)
        notes.append(f"部分楼层缺失/读取失败（{len(failed_inputs)} 份），本轮输出为草稿（partial_draft/），非完整整楼成果。")

    try:
        gem_path = _export_gem(model, export_dir, base_name, ascii_gem=a.ascii_gem)
    except Exception as ex:
        print(f"[提示] GEM 导出失败，继续生成备用文件。{ex}")
        gem_path = None
    xml_path = None
    try:
        xml_path = _export_gbxml(model, export_dir, base_name)
    except Exception as ex:
        print(f"[提示] gbXML 导出跳过（.gem 不受影响）: {ex}")

    csv_path = export_dir / f"{base_name}_rooms.csv"
    _write_csv(hb_rooms, csv_path, default_h, core_min_area=a.core_min_area)
    params_path = export_dir / f"{base_name}_params.csv"
    params_xlsx = export_dir / f"{base_name}_params.xlsx"
    checklist_path = None
    try:
        import room_params
        stats = room_params.generate_params(csv_path, params_path)
        params_xlsx = Path(stats["out_xlsx"]) if stats.get("out_xlsx") else None
        checklist_path = Path(stats["out_checklist"]) if stats.get("out_checklist") else None
    except Exception as ex:
        print(f"[提示] 参数初表生成跳过（.gem 不受影响）: {ex}")
        params_path = None
        params_xlsx = None
    html3d_path = export_dir / f"{base_name}_3d.html"
    if gem_path and gem_path.exists():
        try:
            import gem_preview
            gem_preview.build_html(gem_path, csv_path, html3d_path, f"{base_name}（GEM 实读 3D 预览）")
        except Exception as ex:
            print(f"[提示] 3D 预览生成跳过（.gem 不受影响）: {ex}")
            html3d_path = None
    else:
        html3d_path = None
    png_path = export_dir / f"{base_name}_preview.png"
    if a.preview:
        _write_preview_png(hb_rooms, png_path, base_name)

    # Audit valid room labels against final room polygons (#21) — never alters geometry
    skip_out_pat = (a.outdoor or "") if any("模式B" in m for m in used_modes) else ""
    review_items = _audit_room_labels(all_rooms, labels_by_floor, skip_outdoor_re=skip_out_pat)
    review_csv_path: Optional[Path] = None
    stale_rev = export_dir / f"{base_name}_review_labels.csv"
    if review_items:
        review_csv_path = _write_review_csv(review_items, stale_rev)
    elif stale_rev.exists():
        stale_rev.unlink()

    from honeybee.boundarycondition import boundary_conditions as bcs
    from honeybee.facetype import Wall
    ext_walls = sum(1 for r in hb_rooms for fc in r.faces if isinstance(fc.type, Wall) and fc.boundary_condition == bcs.outdoors)
    int_walls = sum(1 for r in hb_rooms for fc in r.faces if isinstance(fc.type, Wall) and fc.boundary_condition.name == "Surface") // 2
    windows = sum(len(fc.apertures) for r in hb_rooms for fc in r.faces)
    total_area = sum(r.floor_area for r in hb_rooms)

    print("\n================ 导出完成 ================")
    print(f"模式: {', '.join(used_modes)}")
    print(f"房间: {len(hb_rooms)} 间 | 总面积: {total_area:.1f} m² | 外墙: {ext_walls} | 配对内墙: {int_walls} | 窗: {windows}")
    if review_items:
        rc_cnt = Counter(it["status"] for it in review_items)
        parts_r = [f"{k}={v}" for k, v in rc_cnt.items()]
        print(f"[复核提醒] 房名待复核 {len(review_items)} 处（{', '.join(parts_r)}）-> {review_csv_path}")
        for it in review_items[:10]:
            print(f"  - [{it['floor']}][{it['status']}] 「{it['label']}」 @ ({it['x_m']}, {it['y_m']}) 最近房间: {it['nearest_room'] or '无'}")
    if skipped_outdoor:
        print(f"已跳过室外空间: {', '.join(skipped_outdoor)}")
    for n in notes:
        print(f"备注: {n}")
    if gem_path:
        print(f"  [IES VE 主文件]  {gem_path}")
    if xml_path:
        print(f"  [gbXML 备用]  {xml_path}")
    print(f"  [房间面积清单]   {csv_path}")
    if review_csv_path and review_csv_path.exists():
        print(f"  [待复核房名清单] {review_csv_path}")
    if params_path and params_path.exists():
        print(f"  [用途/热区/照明新风表] {params_path}")
    if params_xlsx and params_xlsx.exists():
        print(f"  [动态公式 Excel 表]   {params_xlsx}")
    if checklist_path and checklist_path.exists():
        print(f"  [导师确认消息草稿]   {checklist_path}")
    if html3d_path and html3d_path.exists():
        print(f"  [3D 交互预览网页]    {html3d_path}")
    if a.preview:
        print(f"  [平面预览图]     {png_path}")
    for cf in clean_files:
        print(f"  [精简底图 DXF]   {cf}")
    produced = [p for p in [gem_path, xml_path, csv_path, review_csv_path, params_path, params_xlsx, checklist_path, html3d_path, png_path if a.preview else None] if p]
    if is_partial:
        _write_manifest(
            "PARTIAL" if gem_path else "FAILED_GEM",
            [],
            archived_dir=archived_partial_rel,
            draft_files=produced,
            review_count=len(review_items),
            review_csv=review_csv_path,
        )
    else:
        _write_manifest(
            "OK" if gem_path else "FAILED_GEM",
            produced,
            review_count=len(review_items),
            review_csv=review_csv_path,
        )
    if a.desktop:
        os.startfile(out_dir)
    print("如发现单位明显不对（例如外包尺寸成了 30000m），加 --units mm 或 --units in 重跑即可。")
    return 0 if gem_path else 1


if __name__ == "__main__":
    try:
        import error_log
        raise SystemExit(error_log.run_with_logging("cad2ies", main))
    except ImportError:
        raise SystemExit(main())
