"""IFC(BIM 模型)→ honeybee 能耗模型(HBJSON)、各層平面圖(HTML)、可選的 DesignBuilder dsbXML。用 tools/modeler 的 venv 執行:

    tools/modeler/.venv/Scripts/python.exe tools/designbuilder_mcp/ifc_import.py 模型.ifc 輸出資料夾 [--dsbxml]

做法(原型):
1. 每個 IfcSpace 一個熱區: 取房間幾何的底面當平面輪廓, 高度 = 體積 / 面積。
   斜屋頂(傾斜 5 度以上)下的房間照 IFC 屋頂底面切出斜的頂; 跨兩層以上的空間(樓梯間、挑空)
   在每層各一段, 上下段之間是空氣邊界, 算同一個熱區。
2. 房間輪廓是牆的內側, 相鄰房間之間隔著牆厚; 把輪廓拉到牆的中心線(IfcWall 的 Axis), 相鄰房間才接得起來,
   外牆也算到中心線(能耗模型的一般做法)。沒有牆中心線時改成往外推半個牆厚。
   貼在厚牆上的內襯牆(Revit 常把立筋內襯另畫成一道牆)不拿來對齊; 一條邊沿著兩道錯開的牆時切開, 各自對齊。
3. 每扇 IfcWindow 依位置放到它所在的外牆上(寬、高、窗台高照 IFC 的幾何); 放不上牆的當天窗放到正下方房間的屋頂。
   外門(IfcDoor)照樣放上外牆, 玻璃門/拉門/陽台門當窗; 室內門不處理(兩側都是室內, 對能耗影響小)。
4. 用 dragonfly 算相鄰面、地面與屋頂, 轉成 honeybee 模型; 之後可直接用 EnergyPlus / OpenStudio 模擬,
   或加 --dsbxml 另寫一份給 DesignBuilder 匯入。
5. 構造從 IFC 的 U 值或材料層來(ifc_constructions.py), 外牆逐面對應到所在的 IfcWall; 沒資料的用 honeybee 預設。

限制: 牆一律垂直; 平屋頂與沒有屋頂幾何的房間用等體積高度; 曲面牆會被折線近似。
"""
import html
import json
import math
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
_home = os.environ.get("DBMCP_MODELER_HOME") or (
    HERE.parent / "modeler" / "home" if (HERE.parent / "modeler").exists() else HERE / ".modeler_home")
os.environ["HOME"] = os.environ["APPDATA"] = str(_home)

sys.path.insert(0, str(HERE))
import ifcopenshell  # noqa: E402
import ifcopenshell.geom  # noqa: E402
import ifcopenshell.util.element as ifc_element  # noqa: E402
import numpy as np  # noqa: E402
from shapely.geometry import LineString, Point, Polygon  # noqa: E402
from shapely.ops import unary_union  # noqa: E402

from ifc_constructions import _is_external  # noqa: E402

TOL = 0.01          # 模型容差 m
LEVEL_TOL = 0.3     # 底面高差在這之內的房間算同一層
PULL_DIST = 0.6     # 窗離外牆中心線最遠多少還算在這面牆上(m)
MIN_AREA = 1.0      # 小於這個面積的房間略過(管道間、IFC 雜訊)
SHORT_EDGE = 0.3    # 比這短的牆段併掉(多半是牆厚造成的小凹口)


def _settings():
    s = ifcopenshell.geom.settings()
    s.set("use-world-coords", True)
    return s


def _mesh(settings, product):
    """→ (頂點 N×3, 三角形 M×3), 世界座標、公尺。"""
    shape = ifcopenshell.geom.create_shape(settings, product)
    v = np.array(shape.geometry.verts, dtype=float).reshape(-1, 3)
    f = np.array(shape.geometry.faces, dtype=int).reshape(-1, 3)
    return v, f


def _volume(v, f):
    a, b, c = v[f[:, 0]], v[f[:, 1]], v[f[:, 2]]
    return abs(np.einsum("ij,ij->i", a, np.cross(b, c)).sum()) / 6.0


def _footprint(v, f):
    """房間的平面輪廓: 所有朝下且在最低處的三角形聯集起來。"""
    zmin = v[:, 2].min()
    tris = []
    for t in f:
        p = v[t]
        if np.all(np.abs(p[:, 2] - zmin) < 0.02):
            poly = Polygon(p[:, :2])
            if poly.area > 1e-6:
                tris.append(poly.buffer(1e-4))
    if not tris:
        return None
    shape = unary_union(tris).buffer(-1e-4)
    if shape.geom_type == "MultiPolygon":  # 取最大的一塊(房間底面偶爾被柱子切開)
        shape = max(shape.geoms, key=lambda g: g.area)
    return shape.simplify(0.005)


def _snap_edges(coords, axes, maxd):
    """房間輪廓的每條邊平行移到最近的牆中心線上(只平移不轉動, 牆才不會歪), 再用相鄰兩邊的交點當新角點。

    coords: 逆時針或順時針的頂點(不重複首點); axes: shapely LineString 的牆中心線。
    一條邊找得到「平行、距離 < maxd、投影有重疊」的牆中心線才移; 找不到的(開放空間的虛擬邊界)不動。
    """
    P = _split_edges([np.array(c, dtype=float) for c in coords], axes, maxd)
    n = len(P)
    lines = []  # 每條邊: (線上一點, 單位方向)
    for i in range(n):
        a, b = P[i], P[(i + 1) % n]
        d = b - a
        L = np.linalg.norm(d)
        if L < 1e-6:
            lines.append((a, np.array([1.0, 0.0])))
            continue
        u = d / L
        nrm = np.array([-u[1], u[0]])
        best = None
        for ax in axes:
            (x1, y1), (x2, y2) = ax.coords[0], ax.coords[-1]
            q1, q2 = np.array([x1, y1]), np.array([x2, y2])
            v = q2 - q1
            lv = np.linalg.norm(v)
            if lv < 1e-6 or abs(abs(np.dot(u, v / lv)) - 1) > 1e-3:  # 不平行(容許約 2.5°)
                continue
            off = float(np.dot(q1 - a, nrm))  # 牆中心線在邊的法線方向上距離多遠
            if abs(off) > maxd:
                continue
            t1, t2 = sorted((float(np.dot(q1 - a, u)), float(np.dot(q2 - a, u))))
            overlap = min(t2, L) - max(t1, 0)
            if overlap < min(0.3, L * 0.3):  # 投影要重疊到一定長度, 不然是別段的牆
                continue
            if best is None or abs(off) < abs(best):
                best = off
        lines.append((a + nrm * best if best is not None else a, u))
    out = []
    for i in range(n):
        (p1, u1), (p2, u2) = lines[i - 1], lines[i]
        cross = u1[0] * u2[1] - u1[1] * u2[0]
        if abs(cross) < 1e-6:  # 相鄰兩邊平行: 用移過去的原頂點; 兩段移到不同的牆時中間補一個直角的台階
            q1 = p1 + u1 * float(np.dot(P[i] - p1, u1))
            q2 = p2 + u2 * float(np.dot(P[i] - p2, u2))
            if np.linalg.norm(q1 - q2) > 1e-3:
                out.append(tuple(q1))
            out.append(tuple(q2))
            continue
        t = ((p2[0] - p1[0]) * u2[1] - (p2[1] - p1[1]) * u2[0]) / cross
        out.append(tuple(p1 + u1 * t))
    return out


def _split_edges(P, axes, maxd):
    """一條邊沿著兩道錯開的平行牆時(例如前段是分戶牆、後段是自己的隔間牆), 在兩道牆之間切開, 兩段各自對齊。"""
    out = []
    n = len(P)
    for i in range(n):
        a, b = P[i], P[(i + 1) % n]
        out.append(a)
        d = b - a
        L = np.linalg.norm(d)
        if L < 0.6:
            continue
        u = d / L
        nrm = np.array([-u[1], u[0]])
        cands = []  # (距離, 沿邊的起點, 終點)
        for ax in axes:
            q1, q2 = np.array(ax.coords[0]), np.array(ax.coords[-1])
            v = q2 - q1
            lv = np.linalg.norm(v)
            if lv < 1e-6 or abs(abs(np.dot(u, v / lv)) - 1) > 1e-3:
                continue
            off = float(np.dot(q1 - a, nrm))
            s, e = sorted((float(np.dot(q1 - a, u)), float(np.dot(q2 - a, u))))
            s, e = max(s, 0), min(e, L)
            if abs(off) <= maxd and e - s >= 0.3:
                cands.append((off, s, e))
        cuts = set()
        for o1, s1, e1 in cands:
            for o2, s2, e2 in cands:
                if abs(o1 - o2) > 0.02 and e1 <= s2 + 0.1:  # 錯開的兩道牆, 前一道在後一道之前結束
                    t = (e1 + s2) / 2
                    if 0.3 < t < L - 0.3:
                        cuts.add(round(t, 3))
        out += [a + u * t for t in sorted(cuts)]
    return out


def _space_name(sp):
    num, long = (sp.Name or "").strip(), (sp.LongName or "").strip()
    return f"{num} {long}".strip() if long and long != num else (num or long or sp.GlobalId)


def read_spaces(f, settings):
    out = []
    for sp in f.by_type("IfcSpace"):
        try:
            v, tri = _mesh(settings, sp)
        except Exception as e:  # 沒有幾何的房間
            out.append({"name": _space_name(sp), "skip": f"讀不到幾何: {e}"})
            continue
        fp = _footprint(v, tri)
        if fp is None or fp.area < MIN_AREA:
            out.append({"name": _space_name(sp), "skip": "面積太小或沒有底面"})
            continue
        z0, z1 = float(v[:, 2].min()), float(v[:, 2].max())
        vol = _volume(v, tri)
        # 等體積高度; 幾何沒封閉時體積會算錯(實測有算出 16 m 的走廊), 這時用最高點
        h = vol / fp.area if vol > 0 else 0
        if not 0.5 < h <= (z1 - z0) * 1.02:
            h = z1 - z0
        out.append({"name": _space_name(sp), "guid": sp.GlobalId, "long_name": (sp.LongName or "").strip(),
                    "z": z0, "top": z1, "height": h, "max_height": z1 - z0, "area": fp.area, "polygon": fp})
    return out


def read_wall_axes(f):
    """IfcWall 的中心線(Axis 表示法), 世界座標的 2D 線段 + 牆厚。"""
    import ifcopenshell.util.placement as place
    axes = []
    for w in f.by_type("IfcWall"):
        rep = next((r for r in (w.Representation.Representations if w.Representation else [])
                    if r.RepresentationIdentifier == "Axis"), None)
        if rep is None:
            continue
        m = place.get_local_placement(w.ObjectPlacement)
        for item in rep.Items:
            pts = []
            if item.is_a("IfcPolyline"):
                pts = [p.Coordinates for p in item.Points]
            elif item.is_a("IfcTrimmedCurve") and item.BasisCurve.is_a("IfcLine"):
                continue  # 直線的修剪曲線少見, 原型先略過
            elif item.is_a("IfcIndexedPolyCurve"):
                pts = list(item.Points.CoordList)
            if len(pts) < 2:
                continue
            world = [(m @ np.array([p[0], p[1], 0.0, 1.0]))[:2] for p in pts]
            for a, b in zip(world, world[1:]):
                axes.append({"line": LineString([a, b]), "elev": float(m[2, 3]), "thick": _wall_thickness(w),
                             "guid": w.GlobalId, "external": _is_external(w)})
    return axes


def _drop_linings(axes):
    """拿掉貼在厚牆上的內襯牆(Revit 常把石膏板、立筋內襯另畫成一道牆), 回傳 (給房間對齊用的中心線, 拿掉幾道)。

    內襯牆的中心線離厚牆中心線很近, 房間會被拉到內襯上, 兩邊房間之間就隔著一道牆厚, 中間的牆(例如分戶牆)變成外牆。
    判斷: 比較薄、和較厚的牆平行、兩條中心線距離不超過兩道牆的半厚相加(再多 5 cm)、沿牆方向重疊一半以上、在同一層。
    """
    dropped = set()
    for a in axes:
        if not a["thick"]:
            continue
        la = a["line"]
        (ax1, ay1), (ax2, ay2) = la.coords[0], la.coords[-1]
        u = np.array([ax2 - ax1, ay2 - ay1])
        L = np.linalg.norm(u)
        if L < 0.05:
            continue
        u /= L
        nrm = np.array([-u[1], u[0]])
        for b in axes:
            if b is a or not b["thick"] or b["thick"] <= a["thick"] or abs(b["elev"] - a["elev"]) > LEVEL_TOL:
                continue
            (bx1, by1), (bx2, by2) = b["line"].coords[0], b["line"].coords[-1]
            v = np.array([bx2 - bx1, by2 - by1])
            lv = np.linalg.norm(v)
            if lv < 0.05 or abs(abs(np.dot(u, v / lv)) - 1) > 1e-3:
                continue
            off = abs(float(np.dot(np.array([bx1 - ax1, by1 - ay1]), nrm)))
            if off > (a["thick"] + b["thick"]) / 2 + 0.05:
                continue
            t1, t2 = sorted((float(np.dot(np.array([bx1 - ax1, by1 - ay1]), u)),
                             float(np.dot(np.array([bx2 - ax1, by2 - ay1]), u))))
            if min(t2, L) - max(t1, 0) >= 0.5 * L:
                dropped.add(id(a))
                break
    return [a for a in axes if id(a) not in dropped], len({a["guid"] for a in axes if id(a) in dropped})


def _wall_thickness(w):
    mat = ifc_element.get_material(w)
    if mat is not None:
        layers = getattr(mat, "ForLayerSet", mat)
        if layers.is_a("IfcMaterialLayerSet"):
            return float(sum(l.LayerThickness for l in layers.MaterialLayers))
    return None


def _wall_of_face(face, axes):
    """外牆面 → 它所在那道 IfcWall 的 GlobalId: 面的底邊和哪條牆中心線平行又最近(在牆厚之內)。"""
    verts = face.geometry.vertices
    zmin = min(v.z for v in verts)
    base = [v for v in verts if v.z - zmin < 0.05]
    if len(base) < 2:
        return None
    a, b = max(((p, q) for p in base for q in base), key=lambda pq: pq[0].distance_to_point(pq[1]))
    length = math.hypot(b.x - a.x, b.y - a.y)
    if length < 0.05:
        return None
    mid = Point((a.x + b.x) / 2, (a.y + b.y) / 2)
    best, best_score = None, None
    for ax in axes:
        (x0, y0), (x1, y1) = ax["line"].coords[0], ax["line"].coords[-1]
        ax_len = math.hypot(x1 - x0, y1 - y0)
        if ax_len < 0.05 or ax["elev"] > zmin + LEVEL_TOL or ax["external"] is False:
            continue  # 標明是內牆的(例如 Revit 另外畫在外牆內側的內襯牆)不算
        cross = abs((b.x - a.x) * (y1 - y0) - (b.y - a.y) * (x1 - x0)) / (length * ax_len)
        if cross > math.sin(math.radians(10)):
            continue
        dist = ax["line"].distance(mid)
        if dist > (ax["thick"] or 0.3) + 0.15:
            continue
        score = dist + 0.1 * abs(zmin - ax["elev"])  # 同樣近的話選同一層的牆
        if best_score is None or score < best_score:
            best, best_score = ax["guid"], score
    return best


ROOF_TILT = 5  # 比這平的屋頂當平屋頂, 照原本的做法(房間高度)


def read_sloped_roofs(f, settings):
    """斜屋頂的底面(室內看到的那面) → [Face3D], 給 dragonfly 的 RoofSpecification 切房間的頂。"""
    from ladybug_geometry.geometry3d import Face3D, Point3D
    els = [s for s in f.by_type("IfcSlab") if str(s.PredefinedType) == "ROOF"]
    for r in f.by_type("IfcRoof"):  # 屋頂本身有幾何、又沒有拆成樓板的才用它
        if not any(x.is_a("IfcSlab") for x in ifc_element.get_decomposition(r)):
            els.append(r)
    faces = []
    for el in els:
        try:
            v, tri = _mesh(settings, el)
        except Exception:
            continue
        a, b, c = v[tri[:, 0]], v[tri[:, 1]], v[tri[:, 2]]
        n = np.cross(b - a, c - a)
        area = np.linalg.norm(n, axis=1)
        ok = area > 1e-9
        n[ok] = n[ok] / area[ok, None]
        down = ok & (n[:, 2] < -math.cos(math.radians(85)))  # 朝下的面 = 屋頂底面(不含側邊)
        tilt = np.degrees(np.arccos(np.clip(-n[:, 2], -1, 1)))
        groups = defaultdict(list)
        for k in np.where(down & (tilt >= ROOF_TILT))[0]:
            d = float(n[k] @ a[k])
            groups[(round(n[k, 0], 2), round(n[k, 1], 2), round(n[k, 2], 2), round(d, 2))].append(k)
        for (nx, ny, nz, d), ks in groups.items():
            shape = unary_union([Polygon(np.vstack([a[k], b[k], c[k]])[:, :2]) for k in ks]).simplify(0.01)
            for poly in getattr(shape, "geoms", [shape]):
                if poly.geom_type != "Polygon" or poly.area < 0.5:
                    continue
                pts = [Point3D(x, y, (d - nx * x - ny * y) / nz) for x, y in list(poly.exterior.coords)[:-1]]
                face = Face3D(pts)
                faces.append(face.flip() if face.normal.z < 0 else face)
    return faces


GLASS_DOOR = re.compile(r"(?i)glass|glas|glazed|verglast|sliding|schiebe|terrass|patio|french|玻璃|落地")


def read_openings(f, settings):
    """IfcWindow 與 IfcDoor → 開口清單。門的名稱或型號像玻璃門/拉門/陽台門的, 算窗(透光、熱傳都像窗)。"""
    out = []
    for el in list(f.by_type("IfcWindow")) + list(f.by_type("IfcDoor")):
        try:
            v, _ = _mesh(settings, el)
        except Exception:
            continue
        kind = "window"
        if el.is_a("IfcDoor"):
            t = ifc_element.get_type(el)
            glazing = next((p.get("GlazingAreaFraction") for p in ifc_element.get_psets(el).values()
                            if isinstance(p.get("GlazingAreaFraction"), (int, float))), None)
            glass = (glazing is not None and glazing >= 0.5) or \
                GLASS_DOOR.search(f"{el.Name or ''} {t.Name if t else ''}") is not None
            kind = "glass_door" if glass else "door"
        out.append({"name": el.Name or el.GlobalId, "guid": el.GlobalId, "kind": kind, "verts": v,
                    "external": _is_external(el), "z0": float(v[:, 2].min()), "z1": float(v[:, 2].max())})
    return out


UNCONDITIONED = re.compile(r"(?i)\b(roof|attic|dach|plenum|void|shaft)\b|閣樓|屋頂|管道")


def _levels(spaces):
    """把房間依底面高度分層: → [(樓層底高, [房間])], 由低到高。"""
    levels = []
    for sp in sorted(spaces, key=lambda s: s["z"]):
        if levels and sp["z"] - levels[-1][0] < LEVEL_TOL:
            levels[-1][1].append(sp)
        else:
            levels.append((sp["z"], [sp]))
    return levels


def _ident(name, used):
    base = re.sub(r"[^A-Za-z0-9_\-]+", "_", name).strip("_") or "Room"
    ident, i = base, 1
    while ident in used:
        i += 1
        ident = f"{base}_{i}"
    used.add(ident)
    return ident


def build(ifc_path, name=None):
    from dragonfly.building import Building
    from dragonfly.model import Model
    from dragonfly.room2d import Room2D
    from dragonfly.story import Story
    from dragonfly.windowparameter import RectangularWindows
    from ladybug_geometry.geometry2d import LineSegment2D, Point2D
    from ladybug_geometry.geometry3d import Face3D, Point3D

    f = ifcopenshell.open(str(ifc_path))
    settings = _settings()
    name = name or re.sub(r"[^A-Za-z0-9_\-]+", "_", Path(ifc_path).stem)
    spaces = read_spaces(f, settings)
    skipped = [s for s in spaces if "skip" in s]
    spaces = [s for s in spaces if "skip" not in s]
    if not spaces:
        raise ValueError("IFC 裡沒有可用的房間(IfcSpace); 原型目前需要建築師在模型裡放房間")
    axes = read_wall_axes(f)
    snap_axes, linings = _drop_linings(axes)
    thick = [a["thick"] for a in axes if a["thick"]]
    half = (max(thick) / 2) if thick else 0.15
    notes = [f"{linings} 道貼在厚牆上的內襯牆不拿來對齊房間邊界(房間對齊到厚牆的中心線)"] if linings else []
    levels = _levels(spaces)
    ftfs = [(levels[i + 1][0] - z) if i + 1 < len(levels) else max(s["height"] for s in members)
            for i, (z, members) in enumerate(levels)]
    # 跨層空間(樓梯間、挑空): 在它伸到的每一層加一段同名的上段; 上下段之間是空氣邊界, 算同一個熱區
    for i, (z, members) in enumerate(levels):
        for sp in list(members):
            top = sp["z"] + sp["max_height"]
            parts = [j for j in range(i + 1, len(levels)) if levels[j][0] < top - 0.5]
            if sp["max_height"] <= ftfs[i] + LEVEL_TOL or not parts:
                continue
            sp["spans_to"] = parts[-1]
            for j in parts:
                levels[j][1].append(dict(sp, part_of=sp, top=top))
            notes.append(f"{sp['name']} 跨了 {len(parts) + 1} 層({sp['max_height']:.1f} m 高), "
                         f"每層一段, 中間用空氣邊界接起來, 算同一個熱區")
    used, stories, room_info = set(), [], {}
    for i, (z, members) in enumerate(levels):
        ftf = ftfs[i]
        level_axes = [a for a in snap_axes if z - LEVEL_TOL <= a["elev"] < z + ftf - LEVEL_TOL]
        segs = [LineSegment2D.from_end_points(Point2D(*a["line"].coords[0]), Point2D(*a["line"].coords[1]))
                for a in level_axes]
        # 拉的距離 = 這層最厚的牆厚再多一點: 有些軟體(ArchiCAD)的牆中心線其實是參考線, 在牆的一面而不在中間
        lt = [a["thick"] for a in level_axes if a["thick"]]
        pull = min((max(lt) if lt else 2 * half) + 0.05, 0.6)
        rooms = []
        taken = []  # 已放好的房間; 拉到牆中心線後若和別的房間重疊, 重疊的部分讓給先放的(較大的)房間
        # 跨層空間的上段先放, 輪廓和下段完全一樣(上下才接得起來), 這層別的房間讓它
        for sp in sorted(members, key=lambda s: ("part_of" not in s, -s["area"])):
            base = sp.get("part_of", sp)
            if "part_of" in sp:
                if "final_poly" not in base:
                    continue  # 下段沒放成
                poly = base["final_poly"]
                if taken:
                    poly = poly.difference(unary_union(taken))
                    if poly.geom_type == "MultiPolygon":
                        poly = max(poly.geoms, key=lambda g: g.area)
                taken.append(poly)
                pts = list(poly.exterior.coords)[:-1]
                face = Face3D([Point3D(x, y, z) for x, y in pts])
                if face.normal.z < 0:
                    face = face.flip()
                continues = base["spans_to"] > i
                h = ftf if continues else max(sp["top"] - z, 0.5)
                ident = _ident(f"{sp['name']} L{i + 1}", used)
                room = Room2D(ident, face, h, tolerance=TOL)
                room = room.remove_colinear_vertices(TOL)
                room.display_name = sp["name"]
                room.has_floor = False
                room.has_ceiling = not continues
                rooms.append(room)
                room_info[ident] = {"space": base, "level": i, "part_of": base["ident"]}
                continue
            poly = sp["polygon"]
            if not segs:  # 沒有牆中心線: 輪廓往外推半個牆厚, 相鄰房間才接得上
                poly = poly.buffer(half, join_style=2)
            pts = list(poly.exterior.coords)[:-1]
            if segs:
                pts = _snap_edges(pts, [a["line"] for a in level_axes], pull)
            poly = Polygon(pts)
            if not poly.is_valid:
                poly = poly.buffer(0)
            if taken:
                poly = poly.difference(unary_union(taken))
                if poly.geom_type == "MultiPolygon":
                    poly = max(poly.geoms, key=lambda g: g.area)
                poly = poly.simplify(0.005)
            if poly.is_empty or poly.area < MIN_AREA:
                notes.append(f"{sp['name']} 和別的房間幾乎完全重疊, 略過")
                continue
            taken.append(poly)
            pts = list(poly.exterior.coords)[:-1]
            face = Face3D([Point3D(x, y, z) for x, y in pts])
            if face.normal.z < 0:
                face = face.flip()
            # 房間一律做到上一層樓板(樓板與吊頂空間算進房間); 最上層照自己的高度
            h = ftf if i + 1 < len(levels) else sp["height"]
            ident = _ident(sp["name"], used)
            room = Room2D(ident, face, h, tolerance=TOL)
            # 讓出重疊部分後常留下很短的邊或共線點; 留著的話轉成 honeybee 時會掉面, 房間就不封閉
            room = room.remove_colinear_vertices(TOL).remove_short_segments(SHORT_EDGE)
            room.display_name = sp["name"]
            if "spans_to" in sp:
                room.has_ceiling = False
                sp["final_poly"] = Polygon([(p.x, p.y) for p in room.floor_geometry.boundary])
                sp["ident"] = ident
            rooms.append(room)
            room_info[ident] = {"space": sp, "level": i}
        story = Story(f"L{i + 1:02d}", rooms, floor_to_floor_height=ftf, floor_height=z)
        story.display_name = f"L{i + 1:02d}"
        story.intersect_room_2d_adjacency(TOL)
        story.solve_room_2d_adjacency(TOL, intersect=False)
        stories.append(story)
    stories[0].set_ground_contact(True)
    for lower, upper in zip(stories, stories[1:]):
        upper.set_ground_contact(False)
        lower.set_top_exposed_by_story_above(upper)
    stories[-1].set_top_exposed(True)

    # 斜屋頂: 每片屋頂底面給它下面最高的那層; 被屋頂蓋到的房間做到屋頂(不再用等體積的平頂)
    from dragonfly.roof import RoofSpecification
    roofs = read_sloped_roofs(f, settings)
    for k, story in enumerate(stories):
        upper = stories[k + 1].floor_height if k + 1 < len(stories) else float("inf")
        mine = [r for r in roofs if story.floor_height < r.min.z < upper]
        if not mine or not any(r.is_top_exposed for r in story.room_2ds):
            continue
        story.roof = RoofSpecification(mine)
        for room in story.room_2ds:
            if room.is_top_exposed and room.relevant_roof_geometry(TOL):
                sp = room_info[room.identifier]["space"]
                room.floor_to_ceiling_height = max(room.floor_to_ceiling_height, sp["max_height"])
        notes.append(f"L{k + 1:02d} 用了 {len(mine)} 片斜屋頂, 房間的頂照屋頂的斜面")

    openings = _place_windows(read_openings(f, settings), stories, RectangularWindows, Point2D)
    lost = openings["lost"]
    if lost:
        notes.append(f"{len(lost)} 個窗或外門找不到所在的外牆或屋頂, 沒放進模型: {', '.join(lost[:8])}"
                     + (" ..." if len(lost) > 8 else ""))

    bldg = Building(name, stories)
    hb = Model(name, [bldg], units="Meters", tolerance=TOL, angle_tolerance=1.0).to_honeybee(
        "Building", use_multiplier=False, solve_ceiling_adjacencies=True, tolerance=TOL)[0]
    # 構造: IFC 的 U 值 / 材料層 → 構造集, 外牆逐面對應到所在的 IfcWall
    from ifc_constructions import apply as apply_constructions, read_elements
    constructions = apply_constructions(hb, read_elements(f), lambda face: _wall_of_face(face, axes),
                                        placed_doors=set(openings["doors"]))
    report = hb.check_all(raise_exception=False, detailed=False)
    if report:
        notes.append("模型檢查有問題(模擬可能失敗): " + " / ".join(l for l in report.splitlines() if l.strip())[:600])
    zones = []
    for room in hb.rooms:
        info = room_info.get(room.identifier)
        if info is None:
            continue
        sp = info["space"]
        if "spans_to" in sp:  # 跨層空間的每一段算同一個熱區
            room.zone = info.get("part_of", room.identifier)
        conditioned = not UNCONDITIONED.search(sp["name"])
        room.story = f"L{info['level'] + 1:02d}"
        if conditioned:
            room.properties.energy.add_default_ideal_air()
        zones.append({"name": sp["name"], "identifier": room.identifier, "level": info["level"] + 1,
                      "conditioned": conditioned, "ifc_area_m2": round(sp["area"], 2),
                      "model_area_m2": round(room.floor_area, 2), "volume_m3": round(room.volume, 1),
                      "windows": len(room.apertures), "doors": len(room.doors),
                      "window_m2": round(sum(a.area for a in room.apertures), 2)}
                     | ({"part_of": info["part_of"]} if "part_of" in info else {}))
    info = {"name": name, "ifc": str(ifc_path), "schema": f.schema, "levels": len(stories),
            "zones": zones, "windows_in_ifc": len(f.by_type("IfcWindow")),
            "windows_placed": openings["windows"] + openings["skylights"], "skylights_placed": openings["skylights"],
            "glass_doors_placed": openings["glass_doors"],
            "doors_in_ifc": len(f.by_type("IfcDoor")), "exterior_doors_placed": len(openings["doors"]),
            "skipped_spaces": [{"name": s["name"], "why": s["skip"]} for s in skipped],
            "wall_axes": len(axes), "constructions": constructions, "notes": notes}
    return hb, stories, info


def _place_windows(openings, stories, RectangularWindows, Point2D):
    """窗與外門找最近的外牆(在同一層), 依幾何算出沿牆的起點、寬、窗台高、高; 放不上牆的窗試著當天窗放到屋頂。

    回傳 {"windows": 放上牆的窗數, "glass_doors": 玻璃門數(當窗放), "doors": [放上的外門 GlobalId],
          "skylights": 天窗數, "lost": [名稱]}。
    """
    from dragonfly.skylightparameter import DetailedSkylights
    from honeybee.boundarycondition import Outdoors
    from ladybug_geometry.geometry2d import Polygon2D
    per_seg = defaultdict(list)
    per_roof = defaultdict(list)
    result = {"windows": 0, "glass_doors": 0, "doors": [], "skylights": 0, "lost": []}
    for w in openings:
        if w["kind"] != "window" and w["external"] is False:
            continue  # 室內門
        story = next((s for s in reversed(stories) if w["z0"] >= s.floor_height - LEVEL_TOL), None)
        xy = w["verts"][:, :2]
        c = Point(xy[:, 0].mean(), xy[:, 1].mean())
        best = None
        for room in (story.room_2ds if story else []):
            for k, (seg, bc) in enumerate(zip(room.floor_segments_2d, room.boundary_conditions)):
                if not isinstance(bc, Outdoors):
                    continue
                d = LineString([(seg.p1.x, seg.p1.y), (seg.p2.x, seg.p2.y)]).distance(c)
                if d >= PULL_DIST or (best is not None and d >= best[0]):
                    continue
                u = np.array([seg.v.x, seg.v.y]) / seg.length
                along = np.ptp(xy @ u)
                across = np.ptp(xy @ np.array([-u[1], u[0]]))
                if w["kind"] != "window" and along <= across:
                    continue  # 門要順著這面牆; 牆角附近垂直於外牆的室內門不算
                best = (d, room, k, seg)
        if best is not None:
            _, room, k, seg = best
            u = np.array([seg.v.x, seg.v.y]) / seg.length
            t = (xy - np.array([seg.p1.x, seg.p1.y])) @ u
            t0, t1 = max(float(t.min()), 0.05), min(float(t.max()), seg.length - 0.05)
            sill = max(w["z0"] - room.floor_height, 0.05)
            head = min(w["z1"] - room.floor_height, room.floor_to_ceiling_height - 0.05)
            if t1 - t0 >= 0.1 and head - sill >= 0.1:
                per_seg[(room.identifier, k)].append((Point2D(t0, sill), t1 - t0, head - sill, w["kind"] == "door"))
                if w["kind"] == "door":
                    result["doors"].append(w["guid"])
                elif w["kind"] == "glass_door":
                    result["glass_doors"] += 1
                else:
                    result["windows"] += 1
                continue
        if w["kind"] == "window":
            # 天窗: 放到它正下方、屋頂外露的最高那間房的屋頂上
            host = None
            for st in stories:
                for room in st.room_2ds:
                    if room.is_top_exposed and room.floor_height <= w["z0"] + LEVEL_TOL and \
                            Polygon([(p.x, p.y) for p in room.floor_geometry.boundary]).contains(c):
                        if host is None or room.floor_height > host.floor_height:
                            host = room
            if host is not None:
                inner = Polygon([(p.x, p.y) for p in host.floor_geometry.boundary]).buffer(-0.05)
                sky = Polygon(xy).convex_hull.intersection(inner)
                if sky.geom_type == "Polygon" and sky.area > 0.01:
                    pts = list(sky.exterior.coords)[:-1]
                    per_roof[host.identifier].append(Polygon2D([Point2D(x, y) for x, y in pts]))
                    result["skylights"] += 1
                    continue
        if w["kind"] == "window" or w["external"]:
            result["lost"].append(w["name"])
    for story in stories:
        for room in story.room_2ds:
            wps = list(room.window_parameters)
            for k in range(len(wps)):
                ws = per_seg.get((room.identifier, k))
                if ws:
                    wps[k] = RectangularWindows([o for o, _, _, _ in ws], [w for _, w, _, _ in ws],
                                                [h for _, _, h, _ in ws], [d for _, _, _, d in ws])
            room.window_parameters = wps
            if room.identifier in per_roof:
                room.skylight_parameters = DetailedSkylights(per_roof[room.identifier])
    return result


def plan_html(info, stories):
    """各層平面圖(SVG): 熱區輪廓、名稱、面積, 窗畫成藍色粗線; 讓人先看過再模擬。"""
    pts = [(p.x, p.y) for s in stories for r in s.room_2ds for p in r.floor_geometry.boundary]
    minx, miny = min(x for x, _ in pts), min(y for _, y in pts)
    maxx, maxy = max(x for x, _ in pts), max(y for _, y in pts)
    scale = min(560 / max(maxx - minx, 1), 420 / max(maxy - miny, 1))
    w, h = (maxx - minx) * scale + 40, (maxy - miny) * scale + 40

    def xy(x, y):
        return f"{(x - minx) * scale + 20:.1f},{(maxy - y) * scale + 20:.1f}"

    by_id = {z["identifier"]: z for z in info["zones"]}
    parts = []
    for s in stories:
        svg = [f'<svg viewBox="0 0 {w:.0f} {h:.0f}" width="{w:.0f}" height="{h:.0f}">']
        for r in s.room_2ds:
            z = by_id.get(r.identifier, {})
            fill = "#4e79a7" if z.get("conditioned", True) else "#bbbbbb"
            d = "M " + " L ".join(xy(p.x, p.y) for p in r.floor_geometry.boundary) + " Z"
            svg.append(f'<path d="{d}" fill="{fill}" fill-opacity="0.3" stroke="#333" stroke-width="1"/>')
            for seg, wp in zip(r.floor_segments_2d, r.window_parameters):
                if wp is None:
                    continue
                u = (seg.v.x / seg.length, seg.v.y / seg.length)
                for o, ww in zip(wp.origins, wp.widths):
                    a = (seg.p1.x + u[0] * o.x, seg.p1.y + u[1] * o.x)
                    b = (a[0] + u[0] * ww, a[1] + u[1] * ww)
                    svg.append(f'<path d="M {xy(*a)} L {xy(*b)}" stroke="#1f77ff" stroke-width="4"/>')
            c = r.floor_geometry.pole_of_inaccessibility(0.05)
            cx, cy = xy(c.x, c.y).split(",")
            svg.append(f'<text x="{cx}" y="{cy}" text-anchor="middle" font-size="10">'
                       f'{html.escape(r.display_name)}</text>')
            svg.append(f'<text x="{cx}" y="{float(cy) + 12:.1f}" text-anchor="middle" font-size="9" fill="#555">'
                       f'{r.floor_area:.1f} m²</text>')
        svg.append(f'<text x="{w - 30:.0f}" y="18" font-size="12">N ↑</text></svg>')
        parts.append(f"<h2>{s.display_name}(樓板高 {s.floor_height:.2f} m,樓高 {s.floor_to_floor_height:.2f} m)</h2>"
                     + "".join(svg))
    rows = "".join(
        f"<tr><td>{html.escape(z['name'])}</td><td>L{z['level']:02d}</td><td>{'是' if z['conditioned'] else '否'}</td>"
        f"<td style='text-align:right'>{z['ifc_area_m2']:.1f}</td><td style='text-align:right'>{z['model_area_m2']:.1f}</td>"
        f"<td style='text-align:right'>{z['volume_m3']:.0f}</td><td style='text-align:right'>{z['windows']}</td>"
        f"<td style='text-align:right'>{z['window_m2']:.1f}</td></tr>" for z in info["zones"])
    notes = "".join(f"<li>{html.escape(n)}</li>" for n in info["notes"] +
                    [f"略過房間 {s['name']}:{s['why']}" for s in info["skipped_spaces"]])
    return f"""<!doctype html><meta charset="utf-8"><title>{html.escape(info['name'])} IFC 匯入</title>
<style>body{{font-family:system-ui,sans-serif;margin:16px;color:#222}}table{{border-collapse:collapse}}
td,th{{border:1px solid #ccc;padding:3px 8px}}h2{{font-size:15px;margin:18px 0 4px}}</style>
<h1 style="font-size:18px">{html.escape(info['name'])}:{info['levels']} 層,{len(info['zones'])} 個熱區,
窗 {info['windows_placed']}/{info['windows_in_ifc']} 扇(天窗 {info['skylights_placed']})、外門 {info['exterior_doors_placed']} 扇、玻璃門 {info['glass_doors_placed']} 扇(當窗)</h1>
<p>藍色 = 有空調的熱區,灰色 = 不開空調(閣樓等);藍色粗線 = 窗。房間邊界已拉到牆中心線,所以模型面積比 IFC 的淨面積大。圖的上方是北。</p>
{'<h2>要注意</h2><ul>' + notes + '</ul>' if notes else ''}{''.join(parts)}
<h2>熱區表</h2><table><tr><th>熱區</th><th>樓層</th><th>空調</th><th>IFC 淨面積</th><th>模型面積</th>
<th>體積 m³</th><th>窗數</th><th>窗面積 m²</th></tr>{rows}</table>"""


def main():
    import argparse
    ap = argparse.ArgumentParser(description="IFC → honeybee 能耗模型")
    ap.add_argument("ifc")
    ap.add_argument("out_dir")
    ap.add_argument("--name")
    ap.add_argument("--dsbxml", action="store_true", help="另寫一份 DesignBuilder 可匯入的 dsbXML")
    a = ap.parse_args()
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    hb, stories, info = build(a.ifc, a.name)
    hbjson = out / f"{info['name']}.hbjson"
    hbjson.write_text(json.dumps(hb.to_dict()), encoding="utf-8")
    plans = out / f"{info['name']}_分區圖.html"
    plans.write_text(plan_html(info, stories), encoding="utf-8")
    info["hbjson"], info["plans"] = str(hbjson), str(plans)
    if a.dsbxml:
        from honeybee_designbuilder.writer import model_to_dsbxml_file
        xml = out / f"{info['name']}.xml"
        model_to_dsbxml_file(hb, str(xml))
        info["dsbxml"] = str(xml)
    (out / f"{info['name']}_zones.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in info.items() if k != "zones"} | {"zone_count": len(info["zones"])},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
