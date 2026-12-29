"""Two lean offline checks for energy-modeling internships:

1. uvalue: compute wall/roof/floor U-values (W/m2K) from material layers CSV.
   python check_tools.py uvalue layers.csv [--out uvalues.csv]

2. loads: inspect room cooling/heating peak loads and flag abnormal rooms.
   python check_tools.py loads loads.csv [--cool-max 220] [--heat-max 180] [--out loads_check.csv]

Runs 100% offline using only Python stdlib. Nothing leaves your computer.
"""
from __future__ import annotations

import argparse
import csv
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Typical thermal conductivity lambda [W/(m·K)] (GB 50176 typical reference values; verify against project specs)
TYPICAL_LAMBDA: List[Tuple[Tuple[str, ...], float, str]] = [
    (("挤塑", "xps"), 0.030, "XPS"),
    (("聚苯", "eps"), 0.039, "EPS"),
    (("岩棉", "矿棉", "mineral wool", "rock wool"), 0.042, "岩棉/矿棉"),
    (("玻璃棉", "glass wool"), 0.042, "玻璃棉"),
    (("聚氨酯", "pur", "pir"), 0.024, "聚氨酯"),
    (("加气混凝土", "alc", "aac", "加气块"), 0.22, "加气混凝土"),
    (("钢筋混凝土", "reinforced concrete"), 1.74, "钢筋混凝土"),
    (("细石混凝土", "普通混凝土", "混凝土", "concrete"), 1.51, "混凝土"),
    (("水泥砂浆", "抹灰", "砂浆", "plaster", "mortar"), 0.93, "水泥砂浆/抹灰"),
    (("石膏板", "gypsum", "drywall"), 0.33, "石膏板"),
    (("粘土砖", "实心砖", "砌块", "brick"), 0.81, "砖/砌块"),
    (("花岗岩", "石材", "granite", "stone"), 2.90, "石材"),
    (("瓷砖", "面砖", "tile"), 1.30, "瓷砖"),
    (("防水", "卷材", "membrane", "bitumen"), 0.17, "防水卷材"),
    (("木材", "木板", "wood", "timber"), 0.14, "木材"),
]

# Standard surface thermal resistances [m2·K/W] (Rsi, Rse)
SURFACE_R: Dict[str, Tuple[float, float]] = {
    "wall": (0.13, 0.04),
    "roof": (0.10, 0.04),
    "floor": (0.17, 0.04),
}


def _read_csv(path: Path) -> List[Dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _num(val: Optional[str]) -> Optional[float]:
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _lookup_conductivity(material: str) -> Tuple[Optional[float], Optional[float], str]:
    """Return (conductivity_w_mk, fixed_r_m2k_w, source_note)."""
    low = material.lower()
    if any(k in low for k in ("空气层", "air gap", "air cavity", "空腔")):
        return None, 0.18, "typical_lookup(air_gap)"
    for keys, lam, label in TYPICAL_LAMBDA:
        if any(k in low for k in keys):
            return lam, None, f"typical_lookup({label})"
    return None, None, "MISSING"


def compute_uvalues(layers_csv: Path | str, out_csv: Path | str | None = None) -> List[Dict[str, object]]:
    rows = _read_csv(Path(layers_csv))
    grouped: Dict[str, List[Dict[str, str]]] = defaultdict(list)
    for r in rows:
        name = (r.get("construction") or "").strip()
        if name:
            grouped[name].append(r)

    results: List[Dict[str, object]] = []
    for cname, clayers in grouped.items():
        etype = (clayers[0].get("element_type") or "wall").strip().lower()
        if etype in ("外墙", "墙", "interiorwall", "exteriorwall"):
            etype = "wall"
        elif etype in ("屋面", "屋顶", "flat_roof"):
            etype = "roof"
        elif etype in ("楼板", "地面", "slab"):
            etype = "floor"
        rsi, rse = SURFACE_R.get(etype, SURFACE_R["wall"])

        total_t_mm = 0.0
        total_r = rsi + rse
        sources: List[str] = []
        missing_mats: List[str] = []
        for lr in clayers:
            mat = (lr.get("material") or "").strip()
            t_mm = _num(lr.get("thickness_mm")) or 0.0
            lam = _num(lr.get("conductivity_w_mk"))
            total_t_mm += t_mm
            if lam is not None and lam > 0:
                total_r += (t_mm / 1000.0) / lam
                sources.append("given")
            else:
                l_val, fixed_r, src = _lookup_conductivity(mat)
                if fixed_r is not None:
                    total_r += fixed_r
                    sources.append(src)
                elif l_val is not None and l_val > 0:
                    total_r += (t_mm / 1000.0) / l_val
                    sources.append(src)
                else:
                    missing_mats.append(mat or "unnamed")
                    sources.append("MISSING")

        u_val = (1.0 / total_r) if (total_r > 0 and not missing_mats) else None
        results.append({
            "construction": cname,
            "element_type": etype,
            "layers": len(clayers),
            "thickness_mm": round(total_t_mm, 1),
            "rsi_m2k_w": rsi,
            "rse_m2k_w": rse,
            "total_r_m2k_w": round(total_r, 3) if not missing_mats else "",
            "u_w_m2k": round(u_val, 3) if u_val is not None else "",
            "source": "missing:" + ";".join(missing_mats) if missing_mats else (
                "given" if all(s == "given" for s in sources) else "mixed/typical_lookup"
            ),
        })

    if out_csv:
        cols = ["construction", "element_type", "layers", "thickness_mm", "rsi_m2k_w", "rse_m2k_w", "total_r_m2k_w", "u_w_m2k", "source"]
        out_p = Path(out_csv)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        with out_p.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            w.writerows(results)
    return results


def _get_kw(row: Dict[str, str], kw_col: str, w_col: str) -> Optional[float]:
    v = _num(row.get(kw_col))
    if v is not None:
        return v
    vw = _num(row.get(w_col))
    if vw is not None:
        return vw / 1000.0
    return None


def check_loads(
    loads_csv: Path | str,
    cool_max: float = 220.0,
    heat_max: float = 180.0,
    out_csv: Path | str | None = None,
) -> Dict[str, object]:
    rows = _read_csv(Path(loads_csv))
    checked: List[Dict[str, object]] = []
    flagged: List[Dict[str, object]] = []
    tot_area = 0.0
    tot_cool = 0.0
    tot_heat = 0.0

    for r in rows:
        name = (r.get("name") or r.get("room_id") or "").strip()
        if not name or name.upper() == "TOTAL":
            continue
        rid = (r.get("room_id") or "").strip()
        area = _num(r.get("area_m2"))
        cool_kw = _get_kw(r, "cooling_kw", "cooling_w") or 0.0
        heat_kw = _get_kw(r, "heating_kw", "heating_w") or 0.0
        cond_raw = (r.get("conditioned") or "Yes").strip().lower()
        cond = cond_raw not in ("no", "false", "0", "否")

        flags: List[str] = []
        cool_wm2: Optional[float] = None
        heat_wm2: Optional[float] = None
        if area is None or area <= 0:
            flags.append("ZERO_OR_MISSING_AREA")
        else:
            tot_area += area
            tot_cool += cool_kw
            tot_heat += heat_kw
            cool_wm2 = cool_kw * 1000.0 / area
            heat_wm2 = heat_kw * 1000.0 / area
            if cond and cool_wm2 <= 0.1:
                flags.append("ZERO_COOLING")
            if cool_wm2 > cool_max:
                flags.append(f"HIGH_COOLING>{cool_max:g}")
            if heat_wm2 > heat_max:
                flags.append(f"HIGH_HEATING>{heat_max:g}")

        rec = {
            "room_id": rid,
            "name": name,
            "area_m2": round(area, 2) if area is not None else "",
            "conditioned": "Yes" if cond else "No",
            "cooling_kw": round(cool_kw, 2),
            "heating_kw": round(heat_kw, 2),
            "cooling_w_m2": round(cool_wm2, 1) if cool_wm2 is not None else "",
            "heating_w_m2": round(heat_wm2, 1) if heat_wm2 is not None else "",
            "flags": "; ".join(flags),
        }
        checked.append(rec)
        if flags:
            flagged.append(rec)

    top5 = sorted(
        [x for x in checked if isinstance(x["cooling_w_m2"], (int, float))],
        key=lambda x: -float(x["cooling_w_m2"]),
    )[:5]

    if out_csv:
        cols = ["room_id", "name", "area_m2", "conditioned", "cooling_kw", "heating_kw", "cooling_w_m2", "heating_w_m2", "flags"]
        out_p = Path(out_csv)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        with out_p.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            w.writerows(checked)

    return {
        "rooms": len(checked),
        "total_area_m2": round(tot_area, 1),
        "total_cooling_kw": round(tot_cool, 2),
        "total_heating_kw": round(tot_heat, 2),
        "avg_cooling_w_m2": round(tot_cool * 1000.0 / tot_area, 1) if tot_area > 0 else 0.0,
        "avg_heating_w_m2": round(tot_heat * 1000.0 / tot_area, 1) if tot_area > 0 else 0.0,
        "flagged": flagged,
        "top5": top5,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Offline U-value and peak-load check tools")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_u = sub.add_parser("uvalue", help="从材料层 CSV 计算墙/屋顶/楼板 U 值 (W/m²K)")
    p_u.add_argument("layers_csv")
    p_u.add_argument("--out", default="uvalues.csv")

    p_l = sub.add_parser("loads", help="检查逐室冷热负荷异常 (0 W/m² 或过高)")
    p_l.add_argument("loads_csv")
    p_l.add_argument("--cool-max", type=float, default=220.0)
    p_l.add_argument("--heat-max", type=float, default=180.0)
    p_l.add_argument("--out", default="loads_check.csv")

    a = ap.parse_args()
    if a.cmd == "uvalue":
        res = compute_uvalues(a.layers_csv, a.out)
        print(f"[U值计算] 共 {len(res)} 种构造 -> {a.out}")
        for r in res:
            print(f"  {r['construction']} ({r['element_type']}, {r['thickness_mm']}mm): R={r['total_r_m2k_w']} m²K/W, U={r['u_w_m2k']} W/m²K [{r['source']}]")
        return 0
    if a.cmd == "loads":
        res = check_loads(a.loads_csv, a.cool_max, a.heat_max, a.out)
        print(f"[负荷自检] {res['rooms']} 间 | 总面积 {res['total_area_m2']} m²")
        print(f"  总冷负荷 {res['total_cooling_kw']} kW（平均 {res['avg_cooling_w_m2']} W/m²） | 总热负荷 {res['total_heating_kw']} kW（平均 {res['avg_heating_w_m2']} W/m²）")
        if res["top5"]:
            print("  冷负荷密度 Top 5:")
            for x in res["top5"]:
                print(f"    {x['name']}: {x['cooling_w_m2']} W/m² ({x['cooling_kw']} kW)")
        if res["flagged"]:
            print(f"  异常房间 ({len(res['flagged'])} 间):")
            for x in res["flagged"]:
                print(f"    {x['name']}: {x['flags']} (冷 {x['cooling_w_m2']} / 热 {x['heating_w_m2']} W/m²)")
        else:
            print("  未发现异常房间。")
        print(f"  明细表: {a.out}")
        return 0
    return 1


if __name__ == "__main__":
    try:
        import error_log
        raise SystemExit(error_log.run_with_logging("check_tools", main))
    except ImportError:
        raise SystemExit(main())
