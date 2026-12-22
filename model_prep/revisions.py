"""Conservative matching by floor, stable IDs, geometric overlap or unique labels."""
from collections import defaultdict
from pathlib import Path
import json
import os
import re
import subprocess
import sys
import unicodedata

from prep_io import number, read_csv, save

DXF = Path(__file__).resolve().parent.parent/"dxf_import"
HEADER = ["状态", "楼层", "旧编号", "新编号", "旧房名", "新房名", "旧面积 m²", "新面积 m²",
          "面积差 m²", "匹配依据", "变更明细", "建议", "旧记录序号", "新记录序号"]
TRACK = {"people": "人数", "installed_w": "照明 W", "space_type": "用途", "system": "系统",
         "cooling_kw": "冷量 kW", "heating_kw": "热量 kW", "model_area_m2": "模型面积 m²",
         "lamp_hint_w": "灯具线索 W", "counts": "图块数量"}


def norm(text):
    return " ".join(unicodedata.normalize("NFKC", str(text)).split()).casefold()


def load(path, work, settings):
    ext = path.suffix.lower()
    if ext == ".dxf":
        command = [sys.executable, str(DXF/"dxf_rooms.py"), str(path.resolve()),
                   "--private", "--out", str(work), "--blocks", str(DXF/"block_rules.json")]
        for k in ("wall", "bridge", "label", "scale", "close", "min_area", "wall_max", "simplify_m"):
            if settings.get(k) is not None:
                command.extend(["--"+k, str(settings[k])])
        if "exact_layers" in settings:
            command.extend(["--exact-layers",json.dumps(settings["exact_layers"])])
        if "encoding" in settings:
            command.extend(["--encoding",settings["encoding"]])
        result = subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace",
                                env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        if result.returncode:
            raise ValueError(f"{path.name} 识别失败，请检查图层、单位及 DXF 依赖。\n"+
                             (result.stderr or result.stdout).strip().split("dxf_rooms.py: error: ")[-1][-900:])
        if result.stderr:
            (work/"warnings.txt").write_text(result.stderr, encoding="utf-8")
        path = work/"rooms.json"
        ext = ".json"
    if ext == ".json":
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
        rows = obj.get("rooms") if isinstance(obj, dict) else None
        if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
            raise ValueError(f"{path.name} 缺 rooms 数组或房间为空")
    elif ext == ".csv":
        rows = read_csv(path, ["name", "area_m2"])
    else:
        raise ValueError("仅支持 DXF、rooms.json 或房间 CSV，DWG 请先转 DXF")
    seen = set()
    for i, row in enumerate(rows, 1):
        tag = f"{path.name} 第 {i} 条 "
        row["_index"] = i
        for k in ["name", "floor", "room_id"]:
            row[k] = str(row.get(k) if row.get(k) is not None else "").strip()
        if not row["name"]:
            raise ValueError(tag+"房间名为空")
        key = (norm(row["floor"]), norm(row["room_id"]))
        if key[1] and key in seen:
            raise ValueError(tag+"同层编号重复")
        seen.add(key)
        row["area_m2"] = number(row.get("area_m2"), tag+"面积", positive=True)
        for k in TRACK:
            if row.get(k) in ("", None):
                row[k] = None
            elif k == "counts":
                if not isinstance(row[k], dict):
                    raise ValueError(tag+"counts 应为图块数量字典")
                row[k] = json.dumps(row[k], sort_keys=True, ensure_ascii=False)
            elif k not in ("system", "space_type"):
                row[k] = number(row[k], tag+k)
        row["_poly"] = None
        if "polygon_m" in row and ext == ".json":
            try:
                from shapely.geometry import Polygon
                geom = Polygon(row["polygon_m"], row.get("holes_m", []))
            except ImportError:
                raise ValueError("带几何的 JSON 需安装 Shapely 2.1 以上版本") from None
            except Exception as exc:
                raise ValueError(tag+"多边形无法解析") from exc
            if geom.is_empty or not geom.is_valid or not geom.area > 0:
                raise ValueError(tag+"多边形无效")
            row["_poly"] = geom
    return rows


def label(row):
    name = norm(row["name"])
    return "" if re.fullmatch(r"room_\d+", name) else name


def pairs(old, new):
    # Never match two different explicit IDs. Geometric checks assume a common origin.
    A, B = set(range(len(old))), set(range(len(new)))
    matches, check_a, check_b = [], {}, {}

    def pair(i, j, reason):
        A.remove(i)
        B.remove(j)
        matches.append((old[i], new[j], reason))

    def same_floor(a, b):
        return norm(a["floor"]) == norm(b["floor"])

    def ids(r):
        return norm(r["floor"]), norm(r["room_id"])

    by_id = {ids(b): j for j, b in enumerate(new) if b["room_id"]}
    for i, a in enumerate(old):
        if a["room_id"] and ids(a) in by_id:
            pair(i, by_id[ids(a)], "同层编号")
    names_a, names_b = defaultdict(list), defaultdict(list)
    for rows, indexes, names in ((old, A, names_a), (new, B, names_b)):
        for i in indexes:
            if label(rows[i]):
                names[norm(rows[i]["floor"]), label(rows[i])].append(i)
    left, right = defaultdict(list), defaultdict(list)
    targets = [j for j in sorted(B) if new[j]["_poly"] is not None]
    if targets and any(old[i]["_poly"] is not None for i in A):
        from shapely import STRtree
        tree = STRtree([new[j]["_poly"] for j in targets])
        for i in sorted(A):
            poly = old[i]["_poly"]
            if poly is None:
                continue
            for idx in tree.query(poly):
                j = targets[idx]
                if not same_floor(old[i], new[j]):
                    continue
                other = new[j]["_poly"]
                overlap = poly.intersection(other).area
                if overlap / min(poly.area, other.area) < 0.30:
                    continue
                ratio = overlap / (poly.area + other.area - overlap)
                left[i].append((j, ratio))
                right[j].append(i)
    for i, candidates in left.items():
        j, ratio = candidates[0]
        if (len(candidates) == len(right[j]) == 1 and ratio >= 0.6 and
                not (old[i]["room_id"] and new[j]["room_id"])):
            pair(i, j, f"同层轮廓重合 {ratio:.1%}")
        else:
            check_a[i] = "轮廓交叠，核对拆分、合并或改号"
            for j, _ in candidates:
                check_b[j] = check_a[i]
    for key in names_a.keys() & names_b.keys():
        orig, revised = names_a[key], names_b[key]
        i, j = orig[0], revised[0]
        if (len(orig) == len(revised) == 1 and i in A and j in B
                and i not in check_a and j not in check_b
                and not (old[i]["room_id"] and new[j]["room_id"])
                and (old[i]["_poly"] is None or new[j]["_poly"] is None)):
            pair(i, j, "同层唯一名称")
        else:
            for k in orig:
                check_a.setdefault(k, "同名房间存在歧义，检查编号和坐标")
            for k in revised:
                check_b.setdefault(k, "同名房间存在歧义，检查编号和坐标")
    for i in sorted(A):
        matches.append((old[i], None, check_a.get(i, "")))
    for j in sorted(B):
        matches.append((None, new[j], check_b.get(j, "")))
    return matches


def compare(old, new, tolerance=0.1):
    result = []
    for a, b, reason in pairs(old, new):
        notes, actions = [], []
        delta = None
        if not a or not b:
            if reason or (not label(a or b) and not (a or b)["room_id"]):
                status, advice = "待匹配", "检查房名、坐标及拆分合并"
            else:
                status = "疑似新增" if b else "疑似删除"
                advice = "先排查改名、漏识别，再核对热区"
        else:
            delta = round(b["area_m2"]-a["area_m2"], 8)
            if abs(delta) > tolerance:
                notes.append(f"面积 {delta:+g} m²")
                actions.append("复核面积与负荷")
            if norm(a["room_id"]) != norm(b["room_id"]):
                notes.append("房间编号缺项或变化")
                actions.append("确认房间对应关系")
            if (a["_poly"] is None) != (b["_poly"] is None):
                notes.append("仅一版有轮廓")
                actions.append("单独核对几何")
            if label(a) != label(b):
                notes.append("名称变化")
                actions.append("核实用途")
            p, q = a["_poly"], b["_poly"]
            if p is not None and q is not None:
                if p.symmetric_difference(q).area > tolerance + 1e-9:
                    notes.append("轮廓或位置变化")
                    actions.append("核对图纸原点与热区边界")
            for k, title in TRACK.items():
                before, after = a[k], b[k]
                if before == after:
                    continue
                if k == "model_area_m2" and None not in (before, after) and abs(before-after) <= tolerance+1e-9:
                    continue
                text = lambda x: "未填" if x is None else str(x)
                notes.append(f"{title} {text(before)} → {text(after)}")
                if k == "people":
                    actions.append("复核人数、新风和内热")
                elif k in ("installed_w", "counts", "lamp_hint_w"):
                    actions.append("查图块及照明表")
                else:
                    actions.append("复核模型参数")
            status = "有变化" if notes else "未见变化"
            advice = "；".join(dict.fromkeys(actions))
        result.append([status, (a or b)["floor"], (a or {}).get("room_id"), (b or {}).get("room_id"),
                       (a or {}).get("name"), (b or {}).get("name"), (a or {}).get("area_m2"),
                       (b or {}).get("area_m2"), delta, reason, "；".join(notes), advice,
                       (a or {}).get("_index"), (b or {}).get("_index")])
    return sorted(result, key=lambda row: (row[0] == "未见变化", row[12] or 10**9, row[13] or 0))


def run(old, new, dest, settings):
    before, after = [load(path, dest/name, settings) for path, name in ((old, "old"), (new, "new"))]
    result = compare(before, after, settings["tolerance"])
    save(dest/"changes.csv", HEADER, result)
    return result