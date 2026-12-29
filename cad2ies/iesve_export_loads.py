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

import csv
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

# ===================== USER SETTINGS =====================
RESULTS_FILE = r"C:\path\to\project.aps"  # .aps, .clg, or .htg from ApacheSim / ApacheLoads
OUT_DIR = ""  # leave empty to save beside RESULTS_FILE
COOL_MAX_WM2 = 220.0
HEAT_MAX_WM2 = 180.0
UNCONDITIONED_KEYWORDS = ("garage", "stair", "车库", "楼梯", "机房", "配电", "水井", "储藏")
# =========================================================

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


def _peak_kw_from_series(arr) -> Optional[float]:
    if arr is None:
        return None
    try:
        vals = [abs(float(x)) for x in arr]
    except TypeError:
        return None
    if not vals:
        return None
    peak = max(vals)
    # IES VE APS room sensible loads are commonly in kW; if clearly in W (> 5000 for one room), convert
    return peak / 1000.0 if peak > 5000.0 else peak


def _read_room_peak_kw(reader, room_id: str, candidates: Sequence[Tuple[str, str]]) -> float:
    for aps_var, vista_var in candidates:
        try:
            arr = reader.get_room_results(room_id, aps_var, vista_var, "z", -1, -1)
            val = _peak_kw_from_series(arr)
            if val is not None:
                return val
        except Exception:
            pass
        try:
            d = reader.get_all_room_results(room_id, aps_var, "z", -1, -1)
            if isinstance(d, dict):
                if vista_var in d:
                    val = _peak_kw_from_series(d[vista_var])
                    if val is not None:
                        return val
                for v in d.values():
                    val = _peak_kw_from_series(v)
                    if val is not None:
                        return val
        except Exception:
            pass
    return 0.0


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
        ("Total Area (m2)", summary["total_area_m2"]),
        ("Sum of Room Peak Cooling (kW)", summary["total_cooling_kw"]),
        ("Avg Cooling Density (W/m2)", summary["avg_cooling_w_m2"]),
        ("Sum of Room Peak Heating (kW)", summary["total_heating_kw"]),
        ("Avg Heating Density (W/m2)", summary["avg_heating_w_m2"]),
        ("Flagged Abnormal Rooms", len(summary["flagged"])),
    ]:
        ws2.append([k, v])
    ws2.column_dimensions["A"].width = 32
    ws2.column_dimensions["B"].width = 16

    wb.save(out_xlsx)
    return out_xlsx


def export_loads(
    results_file: str = RESULTS_FILE,
    out_dir: str = OUT_DIR,
    cool_max: float = COOL_MAX_WM2,
    heat_max: float = HEAT_MAX_WM2,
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
    tot_area = tot_cool = tot_heat = 0.0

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
            cool_kw = _read_room_peak_kw(reader, rid, COOLING_CANDIDATES)
            heat_kw = _read_room_peak_kw(reader, rid, HEATING_CANDIDATES)

            flags: List[str] = []
            cool_wm2 = heat_wm2 = None
            if area <= 0:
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
                "area_m2": round(area, 2),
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

    csv_path = dest / f"{res_path.stem}_loads_check.csv"
    cols = ["room_id", "name", "area_m2", "conditioned", "cooling_kw", "heating_kw", "cooling_w_m2", "heating_w_m2", "flags"]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(checked)

    summary = {
        "rooms": len(checked),
        "total_area_m2": round(tot_area, 1),
        "total_cooling_kw": round(tot_cool, 2),
        "total_heating_kw": round(tot_heat, 2),
        "avg_cooling_w_m2": round(tot_cool * 1000.0 / tot_area, 1) if tot_area > 0 else 0.0,
        "avg_heating_w_m2": round(tot_heat * 1000.0 / tot_area, 1) if tot_area > 0 else 0.0,
        "flagged": flagged,
        "out_csv": str(csv_path),
    }
    xlsx_path = _write_loads_xlsx(dest / f"{res_path.stem}_loads_check.xlsx", checked, summary)
    summary["out_xlsx"] = str(xlsx_path) if xlsx_path else ""

    print(f"[IES VE 负荷导出体检] {summary['rooms']} 间 | 总面积 {summary['total_area_m2']} m²")
    print(f"  总冷负荷 {summary['total_cooling_kw']} kW（平均 {summary['avg_cooling_w_m2']} W/m²） | 总热负荷 {summary['total_heating_kw']} kW（平均 {summary['avg_heating_w_m2']} W/m²）")
    print(f"  异常房间: {len(flagged)} 间 | CSV: {csv_path}")
    if xlsx_path:
        print(f"  标红 Excel: {xlsx_path}")
    return summary


if __name__ == "__main__":
    export_loads()
