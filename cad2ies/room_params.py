"""cad2ies rooms.csv -> space type, thermal zone suggestion, ASHRAE 90.1 LPD & 62.1 OA table.

Connects cad2ies geometry export directly to the downstream Excel tables that
dominate energy-modeling internships (room zoning, lighting power allowance,
and outdoor air calculation).

Runs 100% offline using only Python stdlib. Nothing leaves your computer.
"""
from __future__ import annotations

import argparse
import csv
import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
FT2_PER_M2 = 10.7639
LS_PER_CFM = 0.471947


def _read_csv(path: Path) -> List[Dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _num(val: Optional[str]) -> Optional[float]:
    if val is None:
        return None
    s = str(val).strip()
    if s == "":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_") or "Unmatched"


def _classify(name: str, lpd_map: Dict[str, Dict[str, str]]) -> Tuple[str, str]:
    """Longest keyword wins so 'open office' beats 'office'."""
    low = name.lower()
    best_st, best_kw = "", ""
    for st, row in lpd_map.items():
        for kw in (row.get("keywords") or "").split(";"):
            k = kw.strip().lower()
            if k and k in low and len(k) > len(best_kw):
                best_st, best_kw = st, k
    return best_st, best_kw


def _suggest_zone_id(
    floor: str,
    room_id: str,
    space_type: str,
    conditioned: str,
    exposure: str,
) -> str:
    """Group rooms on the same floor sharing space_type, conditioned flag, and single exposure.

    Multi-orientation or unclassified rooms stay in their own zone so nothing is mis-grouped.
    """
    exp = (exposure or "").strip()
    if not space_type or not exp or exp.startswith("Multi("):
        return f"{floor}_{room_id}"
    cond_tag = "Cond" if (conditioned or "Yes").strip().lower() in ("yes", "true", "1") else "Uncond"
    tag = _slug(space_type)
    if cond_tag == "Uncond":
        return f"{floor}_{tag}_{cond_tag}"
    return f"{floor}_{tag}_{_slug(exp)}"


def generate_params(
    rooms_csv: Path | str,
    out_csv: Path | str,
    lpd_csv: Path | str | None = None,
    oa_csv: Path | str | None = None,
    ez: float = 0.8,
) -> Dict[str, object]:
    rooms_path = Path(rooms_csv)
    out_path = Path(out_csv)
    lpd_path = Path(lpd_csv) if lpd_csv else HERE / "tables" / "lpd_90_1.csv"
    oa_path = Path(oa_csv) if oa_csv else HERE / "tables" / "oa_62_1.csv"

    lpd_map = {r["space_type"]: r for r in _read_csv(lpd_path)} if lpd_path.exists() else {}
    oa_map = {r["space_type"]: r for r in _read_csv(oa_path)} if oa_path.exists() else {}
    rooms = _read_csv(rooms_path)

    out_rows: List[Dict[str, object]] = []
    zones = set()
    unmatched: List[str] = []
    missing_tables = set()
    tot_area = 0.0
    tot_allow = 0.0
    tot_inst = 0.0
    tot_voz_cfm = 0.0
    has_allow = False
    has_inst = False
    has_voz = False

    for r in rooms:
        name = (r.get("name") or "").strip()
        if not name or name.upper() == "TOTAL":
            continue
        area_m2 = _num(r.get("area_m2"))
        if area_m2 is None:
            continue
        floor = (r.get("floor") or "F1").strip()
        room_id = (r.get("room_id") or "").strip()
        conditioned = (r.get("conditioned") or "Yes").strip()
        exposure = (r.get("exposure") or "").strip()
        perimeter_hint = (r.get("perimeter_hint") or "").strip()
        area_ft2 = area_m2 * FT2_PER_M2

        manual_st = (r.get("space_type") or "").strip()
        if manual_st:
            st, how = manual_st, "manual"
        else:
            st, kw = _classify(name, lpd_map)
            how = f'keyword "{kw}"' if st else "UNMATCHED - fill space_type"
            if not st:
                unmatched.append(name)

        zone_id = _suggest_zone_id(floor, room_id, st, conditioned, exposure)
        zones.add(zone_id)

        # ASHRAE 90.1 lighting
        lpd_val = _num(lpd_map.get(st, {}).get("lpd_w_per_ft2")) if st else None
        if st and lpd_val is None:
            missing_tables.add(f"90.1 LPD: {st}")
        allow_w = lpd_val * area_ft2 if lpd_val is not None else None
        inst_w = _num(r.get("installed_w"))
        if allow_w is not None:
            has_allow = True
            tot_allow += allow_w
        if inst_w is not None:
            has_inst = True
            tot_inst += inst_w

        # ASHRAE 62.1 outdoor air
        o = oa_map.get(st, {}) if st else {}
        rp = _num(o.get("rp_cfm_per_person"))
        ra = _num(o.get("ra_cfm_per_ft2"))
        dens = _num(o.get("default_people_per_1000ft2"))
        people = _num(r.get("people"))
        people_from = "manual" if people is not None else ""
        if people is None and dens is not None:
            people = dens * area_ft2 / 1000.0
            people_from = "default density"
        if st and (rp is None or ra is None):
            missing_tables.add(f"62.1 Rp/Ra: {st}")

        vbz_cfm = voz_cfm = voz_ls = None
        if rp is not None and ra is not None and people is not None:
            vbz_cfm = rp * people + ra * area_ft2
            voz_cfm = vbz_cfm / ez
            voz_ls = voz_cfm * LS_PER_CFM
            has_voz = True
            tot_voz_cfm += voz_cfm

        tot_area += area_m2
        out_rows.append({
            "floor": floor,
            "room_id": room_id,
            "name": name,
            "area_m2": round(area_m2, 2),
            "area_ft2": round(area_ft2, 1),
            "conditioned": conditioned,
            "exposure": exposure,
            "zone_id": zone_id,
            "perimeter_hint": perimeter_hint,
            "space_type": st,
            "classified_by": how,
            "lpd_w_ft2": lpd_val,
            "lpd_w_m2": round(lpd_val * FT2_PER_M2, 2) if lpd_val is not None else "",
            "allowance_w": round(allow_w, 0) if allow_w is not None else "",
            "installed_w": inst_w if inst_w is not None else "",
            "lighting_ok": ("YES" if inst_w <= allow_w else "NO") if (inst_w is not None and allow_w is not None) else "",
            "people": round(people, 1) if people is not None else "",
            "people_from": people_from,
            "rp_cfm_p": rp if rp is not None else "",
            "ra_cfm_ft2": ra if ra is not None else "",
            "vbz_cfm": round(vbz_cfm, 0) if vbz_cfm is not None else "",
            "ez": ez if vbz_cfm is not None else "",
            "voz_cfm": round(voz_cfm, 0) if voz_cfm is not None else "",
            "voz_l_s": round(voz_ls, 1) if voz_ls is not None else "",
        })

    cols = [
        "floor", "room_id", "name", "area_m2", "area_ft2",
        "conditioned", "exposure", "zone_id", "perimeter_hint",
        "space_type", "classified_by",
        "lpd_w_ft2", "lpd_w_m2", "allowance_w", "installed_w", "lighting_ok",
        "people", "people_from", "rp_cfm_p", "ra_cfm_ft2",
        "vbz_cfm", "ez", "voz_cfm", "voz_l_s",
    ]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for row in out_rows:
            w.writerow(row)
        w.writerow({
            "name": "TOTAL",
            "area_m2": round(tot_area, 1),
            "area_ft2": round(tot_area * FT2_PER_M2, 1),
            "zone_id": f"{len(zones)} zones",
            "allowance_w": round(tot_allow, 0) if has_allow else "",
            "installed_w": round(tot_inst, 0) if has_inst else "",
            "voz_cfm": round(tot_voz_cfm, 0) if has_voz else "",
            "voz_l_s": round(tot_voz_cfm * LS_PER_CFM, 1) if has_voz else "",
        })

    return {
        "rooms": len(out_rows),
        "classified": len(out_rows) - len(unmatched),
        "unmatched": unmatched,
        "zones": len(zones),
        "missing_tables": sorted(missing_tables),
        "out_csv": str(out_path),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="rooms.csv -> space type, thermal zones, 90.1 LPD & 62.1 OA CSV")
    ap.add_argument("rooms_csv", help="cad2ies 输出的 *_rooms.csv（或任何含 name,area_m2 的 CSV）")
    ap.add_argument("--lpd", default="", help="ASHRAE 90.1 LPD 表路径（默认 tables/lpd_90_1.csv）")
    ap.add_argument("--oa", default="", help="ASHRAE 62.1 新风表路径（默认 tables/oa_62_1.csv）")
    ap.add_argument("--ez", type=float, default=0.8, help="送风效率 Ez（冷风吊顶 1.0，热风吊顶 0.8）")
    ap.add_argument("--out", default="", help="输出 CSV 路径（默认 <输入>_params.csv）")
    a = ap.parse_args()

    inp = Path(a.rooms_csv).resolve()
    out = Path(a.out).resolve() if a.out else inp.with_name(inp.stem.removesuffix("_rooms") + "_params.csv")
    stats = generate_params(inp, out, lpd_csv=a.lpd or None, oa_csv=a.oa or None, ez=a.ez)
    print(f"[参数表] {stats['rooms']} 间 | 已分类 {stats['classified']} 间 | 建议热区 {stats['zones']} 个 -> {out}")
    if stats["unmatched"]:
        print(f"  未匹配（可在 space_type 列手填）: {', '.join(stats['unmatched'][:15])}")
    if stats["missing_tables"]:
        print("  系数表尚有空值（按项目指定版本填入 tables/*.csv 后重跑即可自动算出 W 与 L/s）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
