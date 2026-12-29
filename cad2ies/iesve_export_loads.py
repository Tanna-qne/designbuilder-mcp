"""IES VE Python API script: export per-room peak cooling/heating loads & auto-flag anomalies.

Companion to `iesve_apply_params.py`. Run inside IES VE (Tools -> Python Script Editor)
after ApacheSim or ApacheLoads finishes:
  1. Reads room peak cooling & heating loads from the .aps / .clg / .htg file
     using official `iesve.ResultsReader.open(...)` + `get_room_results` / `get_all_room_results`.
  2. Computes W/m² per room and flags abnormal rooms (0 W/m² on conditioned rooms,
     cooling > 220 W/m², heating > 180 W/m²).
  3. Writes `<results>_loads_check.csv` AND (if openpyxl is available) a highlighted
     `<results>_loads_check.xlsx` with abnormal rooms marked in red and a Top-5 summary.

Tested offline with a mock `iesve` module; verify variable names inside live IES VE.
"""
from __future__ import annotations

import argparse
import csv
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

# ===================== USER SETTINGS =====================
RESULTS_FILE = r"C:\path\to\project.aps"  # .aps, .clg, or .htg from ApacheSim / ApacheLoads
BASELINE_APS = ""  # Optional: fill both BASELINE_APS and PROPOSED_APS to auto-build LEED comparison Excel
PROPOSED_APS = ""
OUT_DIR = ""  # leave empty to save beside RESULTS_FILE
COOL_MAX_WM2 = 220.0
HEAT_MAX_WM2 = 180.0
UNCONDITIONED_KEYWORDS = ("garage", "stair", "车库", "楼梯", "机房", "配电", "水井", "储藏")
# =========================================================

ENDUSE_CANDIDATES = [
    ("Heating", ("Room units heating load", "Heating plant sensible load")),
    ("Cooling", ("Room units cooling load", "Cooling plant sensible load")),
    ("Lighting", ("Lighting gain", "Internal lighting gain")),
    ("Equipment", ("Equipment gain", "Miscellaneous gain")),
    ("DHW", ("DHW demand", "DHW heating load")),
    ("Fans", ("System fans energy", "Fans energy")),
    ("Pumps", ("System pumps energy", "Pumps energy")),
]

COOLING_CANDIDATES = [
    ("Cooling plant sensible load", "Cooling plant sensible load"),
    ("Room units cooling load", "Cooling plant sensible load"),
    ("Chiller load", "Chiller load"),
    ("Cooling load", "Cooling load"),
]
HEATING_CANDIDATES = [
    ("Heating plant sensible load", "Heating plant sensible load"),
    ("Room units heating load", "Heating plant sensible load"),
    ("Boiler load", "Boiler load"),
    ("Heating load", "Heating load"),
]


def _peak_kw_from_series(arr, unit: str = "kW") -> Optional[float]:
    """Compute peak magnitude in kW using an explicit unit ('kW' or 'W') — no magic threshold jump."""
    if arr is None:
        return None
    u = (unit or "kW").strip().lower()
    if u == "kw":
        scale = 1.0
    elif u == "w":
        scale = 1.0 / 1000.0
    else:
        raise ValueError(f"Unsupported load series unit: {unit!r} (use 'kW' or 'W')")
    try:
        vals = [abs(float(x)) for x in arr]
    except TypeError:
        return None
    if not vals:
        return None
    return max(vals) * scale


def _read_room_peak_kw(
    reader,
    room_id: str,
    candidates: Sequence[Tuple[str, str]],
    unit: str = "kW",
) -> Optional[float]:
    """Read a room's peak load (kW). Returns None if all requested variables fail (never silently 0)."""
    for aps_var, vista_var in candidates:
        try:
            arr = reader.get_room_results(room_id, aps_var, vista_var, "z", -1, -1)
            val = _peak_kw_from_series(arr, unit=unit)
            if val is not None:
                return val
        except Exception:
            pass
        try:
            d = reader.get_all_room_results(room_id, aps_var, "z", -1, -1)
            if isinstance(d, dict):
                for key in (vista_var, aps_var):
                    if key in d:
                        val = _peak_kw_from_series(d[key], unit=unit)
                        if val is not None:
                            return val
        except Exception:
            pass
    return None


def _write_loads_xlsx(out_xlsx: Path, rows: List[Dict[str, object]], summary: Dict[str, object]) -> Optional[Path]:
    try:
        import openpyxl
        from openpyxl.styles import Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError:
        return None

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Room_Loads"
    cols = ["room_id", "name", "area_m2", "conditioned", "cooling_kw", "heating_kw", "cooling_w_m2", "heating_w_m2", "flags"]
    ws.append(cols)
    hdr_fill = PatternFill("solid", fgColor="D9E1F2")
    flag_fill = PatternFill("solid", fgColor="FCE4D6")
    bold = Font(bold=True)
    for i in range(1, len(cols) + 1):
        c = ws.cell(row=1, column=i)
        c.font = bold
        c.fill = hdr_fill

    for r_i, row in enumerate(rows, start=2):
        ws.append([row.get(k, "") for k in cols])
        if row.get("flags"):
            for i in range(1, len(cols) + 1):
                ws.cell(row=r_i, column=i).fill = flag_fill

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:I{max(1, len(rows) + 1)}"
    for i, w in enumerate([12, 24, 10, 11, 12, 12, 13, 13, 28], start=1):
        ws.column_dimensions[get_column_letter(i)].width = w

    ws2 = wb.create_sheet("Summary")
    ws2.append(["Metric", "Value"])
    ws2["A1"].font = ws2["B1"].font = bold
    ws2["A1"].fill = ws2["B1"].fill = hdr_fill
    for k, v in [
        ("Total Rooms", summary["rooms"]),
        ("Valid Cooling Rooms", summary.get("valid_cool_rooms", summary.get("valid_rooms", summary["rooms"]))),
        ("Valid Heating Rooms", summary.get("valid_heat_rooms", summary.get("valid_rooms", summary["rooms"]))),
        ("Read-Failed Rooms", len(summary.get("read_failed_rooms", []))),
        ("Valid Cooling Area (m2)", summary.get("valid_cool_area_m2", summary["total_area_m2"])),
        ("Valid Heating Area (m2)", summary.get("valid_heat_area_m2", summary["total_area_m2"])),
        ("Sum of Room Peak Cooling (kW, non-coincident)", summary["total_cooling_kw"] if summary["total_cooling_kw"] is not None else "NO DATA"),
        ("Avg Cooling Density (W/m2)", summary["avg_cooling_w_m2"] if summary["avg_cooling_w_m2"] is not None else "NO DATA"),
        ("Sum of Room Peak Heating (kW, non-coincident)", summary["total_heating_kw"] if summary["total_heating_kw"] is not None else "NO DATA"),
        ("Avg Heating Density (W/m2)", summary["avg_heating_w_m2"] if summary["avg_heating_w_m2"] is not None else "NO DATA"),
        ("Flagged Abnormal Rooms", len(summary["flagged"])),
    ]:
        ws2.append([k, v])
    ws2.column_dimensions["A"].width = 44
    ws2.column_dimensions["B"].width = 18

    wb.save(out_xlsx)
    return out_xlsx


def export_loads(
    results_file: str = RESULTS_FILE,
    out_dir: str = OUT_DIR,
    cool_max: float = COOL_MAX_WM2,
    heat_max: float = HEAT_MAX_WM2,
    unit: str = "kW",
    iesve_mod=None,
) -> Dict[str, object]:
    if iesve_mod is None:
        import iesve as iesve_mod  # type: ignore

    res_path = Path(results_file)
    dest = Path(out_dir) if out_dir else res_path.parent
    dest.mkdir(parents=True, exist_ok=True)

    project = iesve_mod.VEProject.get_current_project()
    model = project.models[0]
    all_bodies = model.get_bodies(selectedOnly=False)
    room_type = getattr(getattr(iesve_mod, "VEBody_type", None), "room", None)
    rooms = [b for b in all_bodies if room_type is None or getattr(b, "type", room_type) == room_type]

    checked: List[Dict[str, object]] = []
    flagged: List[Dict[str, object]] = []
    read_failed: List[str] = []
    tot_area = tot_cool = tot_heat = 0.0
    valid_cool_area = valid_heat_area = 0.0
    valid_rooms = valid_cool_rooms = valid_heat_rooms = 0

    with iesve_mod.ResultsReader.open(str(res_path)) as reader:
        for body in rooms:
            rid = str(getattr(body, "id", "") or "")
            name = str(getattr(body, "name", "") or rid)
            area = float(getattr(body, "floor_area", 0.0) or 0.0)
            if area <= 0 and hasattr(body, "get_areas"):
                try:
                    area = float(body.get_areas().get("int_floor_area", 0.0))
                except Exception:
                    area = 0.0
            cond = not any(k in name.lower() for k in UNCONDITIONED_KEYWORDS)
            cool_kw = _read_room_peak_kw(reader, rid, COOLING_CANDIDATES, unit=unit)
            heat_kw = _read_room_peak_kw(reader, rid, HEATING_CANDIDATES, unit=unit)

            flags: List[str] = []
            cool_wm2 = heat_wm2 = None
            if cool_kw is None or heat_kw is None:
                missing_parts = []
                if cool_kw is None:
                    missing_parts.append("COOLING")
                if heat_kw is None:
                    missing_parts.append("HEATING")
                flags.append("READ_FAILED(" + "+".join(missing_parts) + ")")
                read_failed.append(f"{rid} ({name})")
            if area <= 0:
                flags.append("ZERO_OR_MISSING_AREA")
            else:
                if cool_kw is not None and heat_kw is not None:
                    tot_area += area
                    valid_rooms += 1
                if cool_kw is not None:
                    tot_cool += cool_kw
                    valid_cool_area += area
                    valid_cool_rooms += 1
                    cool_wm2 = cool_kw * 1000.0 / area
                    if cond and cool_wm2 <= 0.1:
                        flags.append("ZERO_COOLING")
                    if cool_wm2 > cool_max:
                        flags.append(f"HIGH_COOLING>{cool_max:g}")
                if heat_kw is not None:
                    tot_heat += heat_kw
                    valid_heat_area += area
                    valid_heat_rooms += 1
                    heat_wm2 = heat_kw * 1000.0 / area
                    if heat_wm2 > heat_max:
                        flags.append(f"HIGH_HEATING>{heat_max:g}")

            rec = {
                "room_id": rid,
                "name": name,
                "area_m2": round(area, 2),
                "conditioned": "Yes" if cond else "No",
                "cooling_kw": round(cool_kw, 2) if cool_kw is not None else "",
                "heating_kw": round(heat_kw, 2) if heat_kw is not None else "",
                "cooling_w_m2": round(cool_wm2, 1) if cool_wm2 is not None else "",
                "heating_w_m2": round(heat_wm2, 1) if heat_wm2 is not None else "",
                "flags": "; ".join(flags),
            }
            checked.append(rec)
            if flags:
                flagged.append(rec)

    csv_path = dest / f"{res_path.stem}_loads_check.csv"
    cols = ["room_id", "name", "area_m2", "conditioned", "cooling_kw", "heating_kw", "cooling_w_m2", "heating_w_m2", "flags"]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(checked)

    summary = {
        "rooms": len(checked),
        "valid_rooms": valid_rooms,
        "valid_cool_rooms": valid_cool_rooms,
        "valid_heat_rooms": valid_heat_rooms,
        "valid_cool_area_m2": round(valid_cool_area, 1),
        "valid_heat_area_m2": round(valid_heat_area, 1),
        "read_failed_rooms": read_failed,
        "total_area_m2": round(tot_area, 1),
        "total_cooling_kw": round(tot_cool, 2) if valid_cool_rooms > 0 else None,
        "total_heating_kw": round(tot_heat, 2) if valid_heat_rooms > 0 else None,
        "avg_cooling_w_m2": round(tot_cool * 1000.0 / valid_cool_area, 1) if valid_cool_area > 0 else None,
        "avg_heating_w_m2": round(tot_heat * 1000.0 / valid_heat_area, 1) if valid_heat_area > 0 else None,
        "flagged": flagged,
        "out_csv": str(csv_path),
    }
    xlsx_path = _write_loads_xlsx(dest / f"{res_path.stem}_loads_check.xlsx", checked, summary)
    summary["out_xlsx"] = str(xlsx_path) if xlsx_path else ""

    c_disp = f"{summary['total_cooling_kw']} kW（平均 {summary['avg_cooling_w_m2']} W/m²）" if summary["total_cooling_kw"] is not None else "无有效数据"
    h_disp = f"{summary['total_heating_kw']} kW（平均 {summary['avg_heating_w_m2']} W/m²）" if summary["total_heating_kw"] is not None else "无有效数据"
    print(f"[IES VE 负荷导出体检] 共 {summary['rooms']} 间（冷有效 {valid_cool_rooms} 间 / 热有效 {valid_heat_rooms} 间，读取失败 {len(read_failed)} 间）| 有效面积 {summary['total_area_m2']} m²")
    print(f"  房间峰值之和（非同时峰值）冷 {c_disp} | 热 {h_disp}")
    if read_failed:
        print(f"  [读取失败房间] {', '.join(read_failed[:15])}")
    print(f"  异常房间: {len(flagged)} 间 | CSV: {csv_path}")
    if xlsx_path:
        print(f"  标红 Excel: {xlsx_path}")
    return summary


def _sum_kwh_from_series(arr) -> Optional[float]:
    if arr is None:
        return None
    try:
        vals = [abs(float(x)) for x in arr]
    except TypeError:
        return None
    return sum(vals) if vals else None


def _read_enduse_kwh_from_aps(
    aps_path: Path, rooms, iesve_mod
) -> Tuple[Dict[str, float], List[str], Dict[str, str]]:
    """Read annual end-use kWh from an .aps file without turning read failures into 0.

    Returns (totals, failed_cats, partial_failures):
      - totals: only categories read cleanly (building-level succeeded OR all rooms succeeded;
        explicit 0.0 series IS included).
      - failed_cats: categories where building-level failed and 0 rooms succeeded.
      - partial_failures: categories where building-level failed and only some rooms succeeded.
    """
    totals: Dict[str, float] = {}
    failed_cats: List[str] = []
    partial_failures: Dict[str, str] = {}
    with iesve_mod.ResultsReader.open(str(aps_path)) as reader:
        for cat, (aps_var, vista_var) in ENDUSE_CANDIDATES:
            # Try building-level first ('a'), then sum across all rooms ('z')
            got_bldg = False
            if hasattr(reader, "get_results"):
                try:
                    arr = reader.get_results(aps_var, vista_var, "a", -1, -1)
                    s = _sum_kwh_from_series(arr)
                    if s is not None:
                        totals[cat] = s
                        got_bldg = True
                except Exception:
                    pass
            if got_bldg:
                continue

            if not rooms:
                failed_cats.append(cat)
                continue

            cat_sum = 0.0
            ok_rooms = 0
            failed_room_ids: List[str] = []
            for body in rooms:
                rid = str(getattr(body, "id", "") or "")
                room_val: Optional[float] = None
                for v_try in (aps_var, vista_var):
                    try:
                        arr = reader.get_room_results(rid, v_try, vista_var, "z", -1, -1)
                        s = _sum_kwh_from_series(arr)
                        if s is not None:
                            room_val = s
                            break
                    except Exception:
                        pass
                if room_val is not None:
                    cat_sum += room_val
                    ok_rooms += 1
                else:
                    failed_room_ids.append(rid or "?")

            if ok_rooms == len(rooms):
                totals[cat] = cat_sum
            elif ok_rooms == 0:
                failed_cats.append(cat)
            else:
                partial_failures[cat] = (
                    f"{len(failed_room_ids)}/{len(rooms)} rooms failed "
                    f"({', '.join(failed_room_ids[:5])}{'...' if len(failed_room_ids) > 5 else ''})"
                )
    return totals, failed_cats, partial_failures


def _read_enduse_csv(csv_path: Path) -> Tuple[Dict[str, float], List[str]]:
    out: Dict[str, float] = {}
    dups: List[str] = []
    with csv_path.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            cat = (r.get("category") or r.get("end_use") or "").strip()
            val = (r.get("kwh") or r.get("energy_kwh") or "").strip()
            if not cat:
                continue
            if cat in out:
                dups.append(cat)
            if val != "":
                out[cat] = float(val)
    return out, sorted(set(dups))


def compare_results(
    baseline_file: str | Path,
    proposed_file: str | Path,
    out_xlsx: str | Path,
    total_area_m2: float = 0.0,
    iesve_mod=None,
) -> Dict[str, object]:
    """Compare Baseline vs Proposed energy breakdown (.aps via iesve OR offline .csv) -> Excel + BarChart.

    Distinguishes missing / failed / partially-failed categories from explicit 0 kWh.
    If any category is missing, partially failed, or duplicated on either side (or missing
    on both sides in APS mode), comparable rows are still shown, problem rows are highlighted,
    and whole-building savings_pct is withheld (None) to avoid fake savings.
    """
    bp, pp = Path(baseline_file), Path(proposed_file)
    dup_base: List[str] = []
    dup_prop: List[str] = []
    base_partial: Dict[str, str] = {}
    prop_partial: Dict[str, str] = {}
    if bp.suffix.lower() == ".csv" and pp.suffix.lower() == ".csv":
        base_eu, dup_base = _read_enduse_csv(bp)
        prop_eu, dup_prop = _read_enduse_csv(pp)
        cats = list(dict.fromkeys(list(base_eu.keys()) + list(prop_eu.keys())))
    else:
        if iesve_mod is None:
            import iesve as iesve_mod  # type: ignore
        project = iesve_mod.VEProject.get_current_project()
        model = project.models[0]
        all_bodies = model.get_bodies(selectedOnly=False)
        room_type = getattr(getattr(iesve_mod, "VEBody_type", None), "room", None)
        rooms = [b for b in all_bodies if room_type is None or getattr(b, "type", room_type) == room_type]
        if total_area_m2 <= 0:
            total_area_m2 = sum(float(getattr(b, "floor_area", 0.0) or 0.0) for b in rooms)
        base_eu, _base_failed, base_partial = _read_enduse_kwh_from_aps(bp, rooms, iesve_mod)
        prop_eu, _prop_failed, prop_partial = _read_enduse_kwh_from_aps(pp, rooms, iesve_mod)
        cats = [cat for cat, _ in ENDUSE_CANDIDATES]

    missing_in_baseline = [c for c in cats if c not in base_eu and c not in base_partial]
    missing_in_proposed = [c for c in cats if c not in prop_eu and c not in prop_partial]
    missing_in_both = [c for c in cats if c in missing_in_baseline and c in missing_in_proposed]
    incomplete = bool(
        missing_in_baseline or missing_in_proposed or base_partial or prop_partial or dup_base or dup_prop
    )

    out_p = Path(out_xlsx)
    out_p.parent.mkdir(parents=True, exist_ok=True)

    import openpyxl
    from openpyxl.chart import BarChart, Reference
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "EndUse_Comparison"
    hdr = ["End Use", "Baseline (kWh)", "Proposed (kWh)", "Savings (kWh)", "Savings (%)", "Baseline EUI (kWh/m²)", "Proposed EUI (kWh/m²)"]
    ws.append(hdr)
    bold = Font(bold=True)
    hdr_fill = PatternFill("solid", fgColor="D9E1F2")
    tot_fill = PatternFill("solid", fgColor="E2EFDA")
    miss_fill = PatternFill("solid", fgColor="FCE4D6")
    for i in range(1, len(hdr) + 1):
        c = ws.cell(row=1, column=i)
        c.font = bold
        c.fill = hdr_fill

    tot_b = tot_p = 0.0
    comparable_cats = []
    for idx, cat in enumerate(cats, start=2):
        has_b = cat in base_eu
        has_p = cat in prop_eu
        # Preserve raw precision in Excel cells and format display decimals via number_format (#15)
        bv = base_eu[cat] if has_b else (f"PARTIAL ({base_partial[cat]})" if cat in base_partial else "MISSING")
        pv = prop_eu[cat] if has_p else (f"PARTIAL ({prop_partial[cat]})" if cat in prop_partial else "MISSING")
        if has_b and has_p:
            tot_b += base_eu[cat]
            tot_p += prop_eu[cat]
            comparable_cats.append(cat)
            ws.append([
                cat,
                bv,
                pv,
                f"=B{idx}-C{idx}",
                f'=IF(B{idx}=0,IF(C{idx}=0,0,"N/A"),(B{idx}-C{idx})/B{idx})',
                f"=B{idx}/{total_area_m2}" if total_area_m2 > 0 else "",
                f"=C{idx}/{total_area_m2}" if total_area_m2 > 0 else "",
            ])
            for ci in (2, 3, 4):
                ws.cell(row=idx, column=ci).number_format = "#,##0.0"
            ws.cell(row=idx, column=5).number_format = "0.0%"
            if total_area_m2 > 0:
                ws.cell(row=idx, column=6).number_format = "0.00"
                ws.cell(row=idx, column=7).number_format = "0.00"
        else:
            status_tag = "PARTIAL" if (cat in base_partial or cat in prop_partial) else "MISSING"
            ws.append([cat, bv, pv, "", status_tag, "", ""])
            for col_i in range(1, len(hdr) + 1):
                ws.cell(row=idx, column=col_i).fill = miss_fill

    last_r = len(cats) + 1
    tot_r = last_r + 1
    if not cats:
        ws.append(["NO COMPARABLE DATA", "", "", "", "EMPTY", "", ""])
        for i in range(1, len(hdr) + 1):
            c = ws.cell(row=tot_r, column=i)
            c.font = bold
            c.fill = miss_fill
        chart_anchor = f"A{tot_r + 2}"
    elif incomplete:
        ws.append([
            "TOTAL (INCOMPLETE)",
            tot_b,
            tot_p,
            "",
            "CHECK MISSING",
            "",
            "",
        ])
        for ci in (2, 3):
            ws.cell(row=tot_r, column=ci).number_format = "#,##0.0"
        for i in range(1, len(hdr) + 1):
            c = ws.cell(row=tot_r, column=i)
            c.font = bold
            c.fill = miss_fill
        note_r = tot_r + 1
        msgs = []
        if missing_in_both:
            msgs.append("两侧均缺项: " + ", ".join(missing_in_both))
        only_b = [c for c in missing_in_baseline if c not in missing_in_both]
        only_p = [c for c in missing_in_proposed if c not in missing_in_both]
        if only_b:
            msgs.append("基准侧缺项: " + ", ".join(only_b))
        if only_p:
            msgs.append("方案侧缺项: " + ", ".join(only_p))
        if base_partial:
            msgs.append("基准侧部分房间失败: " + "; ".join(f"{k}({v})" for k, v in base_partial.items()))
        if prop_partial:
            msgs.append("方案侧部分房间失败: " + "; ".join(f"{k}({v})" for k, v in prop_partial.items()))
        if dup_base:
            msgs.append("基准侧重复分项: " + ", ".join(dup_base))
        if dup_prop:
            msgs.append("方案侧重复分项: " + ", ".join(dup_prop))
        ws.cell(row=note_r, column=1, value="警告（暂不出整楼节能率）：" + "；".join(msgs)).font = bold
        chart_anchor = f"A{note_r + 2}"
    else:
        ws.append([
            "TOTAL",
            f"=SUM(B2:B{last_r})",
            f"=SUM(C2:C{last_r})",
            f"=B{tot_r}-C{tot_r}",
            f'=IF(B{tot_r}=0,IF(C{tot_r}=0,0,"N/A"),(B{tot_r}-C{tot_r})/B{tot_r})',
            f"=B{tot_r}/{total_area_m2}" if total_area_m2 > 0 else "",
            f"=C{tot_r}/{total_area_m2}" if total_area_m2 > 0 else "",
        ])
        for ci in (2, 3, 4):
            ws.cell(row=tot_r, column=ci).number_format = "#,##0.0"
        ws.cell(row=tot_r, column=5).number_format = "0.0%"
        if total_area_m2 > 0:
            ws.cell(row=tot_r, column=6).number_format = "0.00"
            ws.cell(row=tot_r, column=7).number_format = "0.00"
        for i in range(1, len(hdr) + 1):
            c = ws.cell(row=tot_r, column=i)
            c.font = bold
            c.fill = tot_fill
        chart_anchor = f"A{tot_r + 2}"

    for i, w in enumerate([18, 16, 16, 15, 15, 21, 21], start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"

    if cats and not incomplete:
        chart = BarChart()
        chart.type = "col"
        chart.title = "Baseline vs Proposed Energy by End Use (kWh)"
        chart.y_axis.title = "kWh/yr"
        data_ref = Reference(ws, min_col=2, max_col=3, min_row=1, max_row=last_r)
        cats_ref = Reference(ws, min_col=1, min_row=2, max_row=last_r)
        chart.add_data(data_ref, titles_from_data=True)
        chart.set_categories(cats_ref)
        chart.width = 18
        chart.height = 10
        ws.add_chart(chart, chart_anchor)

    wb.save(out_p)
    if not cats:
        print(f"[方案对比警告] 两份输入均无任何可比能耗分项 -> {out_p}")
        return {
            "status": "EMPTY",
            "baseline_kwh": 0.0,
            "proposed_kwh": 0.0,
            "savings_kwh": None,
            "savings_pct": None,
            "missing_in_baseline": [],
            "missing_in_proposed": [],
            "missing_in_both": [],
            "partial_in_baseline": {},
            "partial_in_proposed": {},
            "duplicate_categories": [],
            "comparable_categories": [],
            "out_xlsx": str(out_p),
        }
    if incomplete:
        print(
            f"[方案对比警告] 分项不完整或重复，暂不出整楼节能率 | 基准缺={missing_in_baseline} "
            f"方案缺={missing_in_proposed} 部分失败={base_partial or prop_partial} 重复={dup_base + dup_prop} -> {out_p}"
        )
        return {
            "status": "INCOMPLETE",
            "baseline_kwh": round(tot_b, 1),
            "proposed_kwh": round(tot_p, 1),
            "savings_kwh": None,
            "savings_pct": None,
            "missing_in_baseline": missing_in_baseline,
            "missing_in_proposed": missing_in_proposed,
            "missing_in_both": missing_in_both,
            "partial_in_baseline": base_partial,
            "partial_in_proposed": prop_partial,
            "duplicate_categories": sorted(set(dup_base + dup_prop)),
            "comparable_categories": comparable_cats,
            "out_xlsx": str(out_p),
        }

    if tot_b == 0 and tot_p != 0:
        print(f"[方案对比警告] 基准总能耗为 0 kWh、方案为 {tot_p:,.1f} kWh，节能率不可计算（保留绝对变化 {tot_b - tot_p:,.1f} kWh）-> {out_p}")
        return {
            "status": "ZERO_BASELINE",
            "baseline_kwh": round(tot_b, 1),
            "proposed_kwh": round(tot_p, 1),
            "savings_kwh": round(tot_b - tot_p, 1),
            "savings_pct": None,
            "missing_in_baseline": [],
            "missing_in_proposed": [],
            "missing_in_both": [],
            "partial_in_baseline": {},
            "partial_in_proposed": {},
            "duplicate_categories": [],
            "comparable_categories": comparable_cats,
            "out_xlsx": str(out_p),
        }

    sav_pct = ((tot_b - tot_p) / tot_b * 100.0) if tot_b > 0 else 0.0
    print(f"[方案对比] Baseline {tot_b:,.0f} kWh -> Proposed {tot_p:,.0f} kWh | 节能 {tot_b - tot_p:,.0f} kWh ({sav_pct:.1f}%) -> {out_p}")
    return {
        "status": "OK",
        "baseline_kwh": round(tot_b, 1),
        "proposed_kwh": round(tot_p, 1),
        "savings_kwh": round(tot_b - tot_p, 1),
        "savings_pct": round(sav_pct, 2),
        "missing_in_baseline": [],
        "missing_in_proposed": [],
        "missing_in_both": [],
        "partial_in_baseline": {},
        "partial_in_proposed": {},
        "duplicate_categories": [],
        "comparable_categories": comparable_cats,
        "out_xlsx": str(out_p),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="IES VE load exporter & Baseline vs Proposed comparator")
    ap.add_argument("--compare", nargs=2, metavar=("BASELINE", "PROPOSED"), help="离线或 VE 内对比两份分项能耗 (.csv 或 .aps)")
    ap.add_argument("--area", type=float, default=0.0, help="总建筑面积 m²（离线 CSV 对比算 EUI 用）")
    ap.add_argument("--out", default="Baseline_vs_Proposed_对比报告.xlsx")
    a = ap.parse_args()
    if a.compare:
        compare_results(a.compare[0], a.compare[1], a.out, total_area_m2=a.area)
        return 0
    if BASELINE_APS and PROPOSED_APS:
        out_p = Path(OUT_DIR) / "Baseline_vs_Proposed_对比报告.xlsx" if OUT_DIR else Path(PROPOSED_APS).with_name("Baseline_vs_Proposed_对比报告.xlsx")
        compare_results(BASELINE_APS, PROPOSED_APS, out_p)
        return 0
    export_loads()
    return 0


if __name__ == "__main__":
    try:
        import error_log
        raise SystemExit(error_log.run_with_logging("iesve_export_loads", main))
    except ImportError:
        raise SystemExit(main())
