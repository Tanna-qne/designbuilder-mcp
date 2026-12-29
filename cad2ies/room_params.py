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


def _load_custom_keywords(custom_csv: Path) -> Dict[str, str]:
    """Load learned company keywords: {keyword_lower: space_type}."""
    if not custom_csv.exists():
        return {}
    out: Dict[str, str] = {}
    for row in _read_csv(custom_csv):
        kw = (row.get("keyword") or "").strip().lower()
        st = (row.get("space_type") or "").strip()
        if kw and st:
            out[kw] = st
    return out


def _classify(
    name: str,
    lpd_map: Dict[str, Dict[str, str]],
    custom_kw: Optional[Dict[str, str]] = None,
) -> Tuple[str, str]:
    """Longest keyword wins; learned company keywords beat generic ones on equal length."""
    low = name.lower()
    best_st, best_kw, best_is_custom = "", "", False
    if custom_kw:
        for k, st in custom_kw.items():
            if k and k in low and len(k) > len(best_kw):
                best_st, best_kw, best_is_custom = st, k, True
    for st, row in lpd_map.items():
        for kw in (row.get("keywords") or "").split(";"):
            k = kw.strip().lower()
            if k and k in low and len(k) > len(best_kw):
                best_st, best_kw, best_is_custom = st, k, False
    if best_st and best_is_custom:
        return best_st, f"{best_kw} [公司词库]"
    return best_st, best_kw


def learn_from_params(
    edited_file: Path | str,
    custom_csv: Path | str | None = None,
    lpd_csv: Path | str | None = None,
) -> List[Tuple[str, str]]:
    """Learn newly filled/corrected room_name -> space_type pairs into tables/custom_keywords.csv."""
    from datetime import date
    src = Path(edited_file)
    c_path = Path(custom_csv) if custom_csv else HERE / "tables" / "custom_keywords.csv"
    l_path = Path(lpd_csv) if lpd_csv else HERE / "tables" / "lpd_90_1.csv"
    lpd_map = {r["space_type"]: r for r in _read_csv(l_path)} if l_path.exists() else {}
    existing = _load_custom_keywords(c_path)

    rows: List[Dict[str, str]] = []
    if src.suffix.lower() == ".xlsx":
        import openpyxl
        wb = openpyxl.load_workbook(src, data_only=True)
        ws = wb["Rooms"] if "Rooms" in wb.sheetnames else wb.active
        headers = [str(c.value or "").strip() for c in ws[1]]
        for r in ws.iter_rows(min_row=2, values_only=True):
            rows.append({headers[i]: ("" if r[i] is None else str(r[i])) for i in range(min(len(headers), len(r)))})
    else:
        rows = _read_csv(src)

    learned: List[Tuple[str, str]] = []
    for row in rows:
        name = (row.get("name") or "").strip()
        st = (row.get("space_type") or "").strip()
        if not name or name.upper() == "TOTAL" or not st:
            continue
        # Strip floor prefix like "1F " or "(Core)" so keyword stays reusable across floors
        clean_kw = re.sub(r"^(?:F\d+|\d+F|\d+层)[\s\-_]+", "", name, flags=re.I)
        clean_kw = re.sub(r"\s*\((?:Core|Perim-[A-Z0-9]+)\)$", "", clean_kw).strip()
        if len(clean_kw) < 2:
            continue
        cur_st, _ = _classify(clean_kw, lpd_map, existing)
        if cur_st == st:
            continue
        key = clean_kw.lower()
        existing[key] = st
        learned.append((clean_kw, st))

    if learned:
        c_path.parent.mkdir(parents=True, exist_ok=True)
        old_rows = _read_csv(c_path) if c_path.exists() else []
        merged = {(r.get("keyword") or "").strip().lower(): r for r in old_rows if r.get("keyword")}
        today = date.today().isoformat()
        for kw, st in learned:
            merged[kw.lower()] = {"keyword": kw, "space_type": st, "added_on": today, "note": f"learned from {src.name}"}
        with c_path.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["keyword", "space_type", "added_on", "note"])
            w.writeheader()
            for r in merged.values():
                w.writerow(r)
    return learned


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


def _write_xlsx(
    out_xlsx: Path,
    out_rows: List[Dict[str, object]],
    lpd_map: Dict[str, Dict[str, str]],
    oa_map: Dict[str, Dict[str, str]],
    ez: float,
) -> Optional[Path]:
    try:
        import openpyxl
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError:
        return None

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Rooms"

    # Sheet 2: Editable ASHRAE coefficient table
    wt = wb.create_sheet("Tables_90_1_62_1")
    t_cols = [
        "space_type", "lpd_w_per_ft2", "rp_cfm_per_person",
        "ra_cfm_per_ft2", "default_people_per_1000ft2", "source_note",
    ]
    header_fill = PatternFill("solid", fgColor="D9E1F2")
    warn_fill = PatternFill("solid", fgColor="FCE4D6")
    total_fill = PatternFill("solid", fgColor="F2F2F2")
    bold_font = Font(bold=True)

    wt.append(t_cols)
    for col_i in range(1, len(t_cols) + 1):
        c = wt.cell(row=1, column=col_i)
        c.font = bold_font
        c.fill = header_fill
    all_types = list(dict.fromkeys(list(lpd_map.keys()) + list(oa_map.keys())))
    for st in all_types:
        lr = lpd_map.get(st, {})
        orow = oa_map.get(st, {})
        wt.append([
            st,
            _num(lr.get("lpd_w_per_ft2")),
            _num(orow.get("rp_cfm_per_person")),
            _num(orow.get("ra_cfm_per_ft2")),
            _num(orow.get("default_people_per_1000ft2")),
            lr.get("source_note") or orow.get("source_note") or "",
        ])
    t_last = max(2, len(all_types) + 1)
    wt.freeze_panes = "A2"
    wt.auto_filter.ref = f"A1:F{t_last}"
    for i, w in enumerate([24, 15, 18, 15, 26, 36], start=1):
        wt.column_dimensions[get_column_letter(i)].width = w

    # Sheet 1: Rooms with live formulas
    cols = [
        "floor", "room_id", "name", "area_m2", "area_ft2",
        "conditioned", "exposure", "zone_id", "perimeter_hint",
        "space_type", "classified_by",
        "lpd_w_ft2", "lpd_w_m2", "allowance_w", "installed_w", "lighting_ok",
        "people", "people_from", "rp_cfm_p", "ra_cfm_ft2",
        "vbz_cfm", "ez", "voz_cfm", "voz_l_s",
    ]
    ws.append(cols)
    for col_i in range(1, len(cols) + 1):
        c = ws.cell(row=1, column=col_i)
        c.font = bold_font
        c.fill = header_fill
        c.alignment = Alignment(horizontal="center")

    def _idx_expr(col_letter: str, row_num: int) -> str:
        rng = f"Tables_90_1_62_1!${col_letter}$2:${col_letter}${t_last}"
        keys = f"Tables_90_1_62_1!$A$2:$A${t_last}"
        return f'IF(J{row_num}="","",IFERROR(IF(INDEX({rng},MATCH(J{row_num},{keys},0))="","",INDEX({rng},MATCH(J{row_num},{keys},0))),""))'

    for offset, row in enumerate(out_rows, start=2):
        r = offset
        is_manual_people = row.get("people_from") == "manual" and row.get("people") != ""
        dens_idx = _idx_expr("E", r)
        # Keep full precision in formulas (matching CSV) and control display decimals via number_format.
        raw_area = row.get("_area_m2_raw", row["area_m2"])
        raw_people = row.get("_people_raw", row["people"])
        people_cell = raw_people if is_manual_people else f'=IF({dens_idx}="","",{dens_idx}*E{r}/1000)'
        values = [
            row["floor"],
            row["room_id"],
            row["name"],
            raw_area,
            f"=D{r}*10.7639",
            row["conditioned"],
            row["exposure"],
            row["zone_id"],
            row["perimeter_hint"],
            row["space_type"],
            row["classified_by"],
            f"={_idx_expr('B', r)}",
            f'=IF(L{r}="","",L{r}*10.7639)',
            f'=IF(L{r}="","",L{r}*E{r})',
            row["installed_w"] if row["installed_w"] != "" else None,
            f'=IF(OR(N{r}="",O{r}=""),"",IF(O{r}<=N{r},"YES","NO"))',
            people_cell,
            row["people_from"],
            f"={_idx_expr('C', r)}",
            f"={_idx_expr('D', r)}",
            f'=IF(OR(Q{r}="",S{r}="",T{r}=""),"",S{r}*Q{r}+T{r}*E{r})',
            ez,
            f'=IF(U{r}="","",U{r}/V{r})',
            f'=IF(W{r}="","",W{r}*0.471947)',
        ]
        ws.append(values)
        for col_i, fmt in [(4, "0.00"), (5, "0.0"), (13, "0.00"), (14, "0"), (17, "0.0"), (21, "0"), (23, "0"), (24, "0.0")]:
            ws.cell(row=r, column=col_i).number_format = fmt
        if not row["space_type"]:
            for col_i in range(1, len(cols) + 1):
                ws.cell(row=r, column=col_i).fill = warn_fill

    last_r = len(out_rows) + 1
    tot_r = last_r + 1
    n_rooms = len(out_rows)
    ws.cell(row=tot_r, column=3, value="TOTAL").font = bold_font
    if out_rows:
        ws.cell(row=tot_r, column=4, value=f'=IF(COUNT(D2:D{last_r})=0,"",SUM(D2:D{last_r}))')
        ws.cell(row=tot_r, column=5, value=f'=IF(COUNT(E2:E{last_r})=0,"",SUM(E2:E{last_r}))')
        ws.cell(row=tot_r, column=14, value=f'=IF(COUNT(N2:N{last_r})=0,"",SUM(N2:N{last_r}))')
        ws.cell(row=tot_r, column=15, value=f'=IF(COUNT(O2:O{last_r})=0,"",SUM(O2:O{last_r}))')
        ws.cell(row=tot_r, column=16, value=f'=IF(AND(COUNT(O2:O{last_r})>0,COUNT(O2:O{last_r})<{n_rooms}),"已填 "&COUNT(O2:O{last_r})&"/{n_rooms} 间小计","")')
        ws.cell(row=tot_r, column=22, value=f'=IF(AND(COUNT(W2:W{last_r})>0,COUNT(W2:W{last_r})<{n_rooms}),"已填 "&COUNT(W2:W{last_r})&"/{n_rooms} 间小计","")')
        ws.cell(row=tot_r, column=23, value=f'=IF(COUNT(W2:W{last_r})=0,"",SUM(W2:W{last_r}))')
        ws.cell(row=tot_r, column=24, value=f'=IF(COUNT(X2:X{last_r})=0,"",SUM(X2:X{last_r}))')
        for col_i, fmt in [(4, "0.0"), (5, "0.0"), (14, "0"), (15, "0"), (23, "0"), (24, "0.0")]:
            ws.cell(row=tot_r, column=col_i).number_format = fmt
    for col_i in range(1, len(cols) + 1):
        c = ws.cell(row=tot_r, column=col_i)
        c.font = bold_font
        c.fill = total_fill

    ws.freeze_panes = "D2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{max(1, last_r)}"
    widths = [7, 12, 22, 10, 10, 11, 12, 26, 20, 20, 24, 10, 10, 12, 12, 11, 9, 14, 10, 10, 10, 6, 10, 10]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w

    # Sheet 3: Zone summary
    wz = wb.create_sheet("Zone_Summary")
    z_cols = ["floor", "zone_id", "space_type", "exposure", "conditioned", "room_count", "area_m2"]
    wz.append(z_cols)
    for col_i in range(1, len(z_cols) + 1):
        c = wz.cell(row=1, column=col_i)
        c.font = bold_font
        c.fill = header_fill
    grouped: Dict[Tuple[str, str, str, str, str], List[float]] = {}
    for row in out_rows:
        key = (
            str(row["floor"]), str(row["zone_id"]), str(row["space_type"]),
            str(row["exposure"]), str(row["conditioned"]),
        )
        grouped.setdefault(key, []).append(float(row["area_m2"]))
    for key in sorted(grouped.keys()):
        areas = grouped[key]
        wz.append([key[0], key[1], key[2], key[3], key[4], len(areas), round(sum(areas), 2)])
    wz.freeze_panes = "A2"
    wz.auto_filter.ref = f"A1:G{max(1, len(grouped) + 1)}"
    for i, w in enumerate([8, 28, 22, 14, 12, 11, 12], start=1):
        wz.column_dimensions[get_column_letter(i)].width = w

    out_xlsx.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_xlsx)
    return out_xlsx


def _write_confirm_checklist(
    out_txt: Path,
    out_rows: List[Dict[str, object]],
    unmatched: List[str],
    zone_count: int,
    missing_tables: Sequence[str],
) -> Path:
    """Write a short, ready-to-paste Chinese message for confirming open items with a mentor."""
    from collections import defaultdict
    total_rooms = len(out_rows)
    total_area = sum(float(r["area_m2"]) for r in out_rows)
    classified = total_rooms - len(unmatched)

    unmatched_grp: Dict[str, List[float]] = defaultdict(list)
    big_rooms: List[Tuple[str, float]] = []
    for r in out_rows:
        if not r["space_type"]:
            unmatched_grp[str(r["name"])].append(float(r["area_m2"]))
        if r.get("perimeter_hint"):
            big_rooms.append((f"{r['floor']} {r['name']}", float(r["area_m2"])))

    lines = [
        "【给导师的确认消息草稿（可直接复制修改）】",
        "",
        f"老师您好，模型和房间清单我先整理了一版（共 {total_rooms} 个空间，合计 {total_area:.1f} m²，已自动归类 {classified} 间，初步合并为 {zone_count} 个建议热区）。有几个项目口径想跟您确认一下：",
        "",
    ]
    item_no = 1
    if unmatched_grp:
        parts = []
        for nm, areas in sorted(unmatched_grp.items(), key=lambda kv: (-len(kv[1]), -sum(kv[1]))):
            parts.append(f"「{nm}」({len(areas)} 间，共 {sum(areas):.1f} m²)")
        lines.append(
            f"{item_no}. 未自动匹配的空间类型：" + "、".join(parts[:8]) +
            (" 等" if len(parts) > 8 else "") +
            "。请问按项目口径应该归到哪一类（例如储藏/卫生间/无空调），还是直接并入相邻空间？"
        )
        item_no += 1
    if big_rooms:
        sample = "、".join(f"{nm} ({a:.0f} m²)" for nm, a in big_rooms[:5])
        lines.append(
            f"{item_no}. 大面积空调空间：{sample}" +
            (" 等" if len(big_rooms) > 5 else "") +
            "。请问是否需要按 4.5 m 进深切分周边区和核心区？"
        )
        item_no += 1
    if missing_tables:
        lines.append(
            f"{item_no}. 规范版本确认：请问本项目照明功率限值和最小新风量是按 ASHRAE 90.1 / 62.1 的哪个版本（2010 / 2016 / 2019）？会议室、大堂等空间的人数是按建筑图还是按规范默认密度？"
        )
        item_no += 1
    lines.append(
        f"{item_no}. 模板与围护：请问咱们公司项目库里对应的热模板和外墙/外窗构造名称是哪几个？我已准备好 Excel 对照表，确认后我直接批量导入 IES VE。"
    )
    lines.extend(["", "谢谢老师！"])
    out_txt.parent.mkdir(parents=True, exist_ok=True)
    out_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_txt


def generate_params(
    rooms_csv: Path | str,
    out_csv: Path | str,
    lpd_csv: Path | str | None = None,
    oa_csv: Path | str | None = None,
    ez: float = 0.8,
    write_xlsx: bool = True,
    custom_csv: Path | str | None = None,
) -> Dict[str, object]:
    rooms_path = Path(rooms_csv)
    out_path = Path(out_csv)
    lpd_path = Path(lpd_csv) if lpd_csv else HERE / "tables" / "lpd_90_1.csv"
    oa_path = Path(oa_csv) if oa_csv else HERE / "tables" / "oa_62_1.csv"
    custom_path = Path(custom_csv) if custom_csv else HERE / "tables" / "custom_keywords.csv"

    lpd_map = {r["space_type"]: r for r in _read_csv(lpd_path)} if lpd_path.exists() else {}
    oa_map = {r["space_type"]: r for r in _read_csv(oa_path)} if oa_path.exists() else {}
    custom_kw = _load_custom_keywords(custom_path)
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
            st, kw = _classify(name, lpd_map, custom_kw)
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
            "_area_m2_raw": area_m2,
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
            "_people_raw": people if people is not None else "",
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
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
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

    out_xlsx_path: Optional[Path] = None
    if write_xlsx:
        xlsx_target = out_path.with_suffix(".xlsx")
        try:
            out_xlsx_path = _write_xlsx(xlsx_target, out_rows, lpd_map, oa_map, ez)
        except Exception as ex:
            print(f"[提示] Excel 生成跳过（CSV 不受影响）: {ex}")

    checklist_path: Optional[Path] = None
    try:
        chk_target = out_path.with_name(out_path.stem.removesuffix("_params") + "_待确认清单.txt")
        checklist_path = _write_confirm_checklist(chk_target, out_rows, unmatched, len(zones), sorted(missing_tables))
    except Exception as ex:
        print(f"[提示] 待确认清单生成跳过: {ex}")

    return {
        "rooms": len(out_rows),
        "classified": len(out_rows) - len(unmatched),
        "unmatched": unmatched,
        "zones": len(zones),
        "missing_tables": sorted(missing_tables),
        "out_csv": str(out_path),
        "out_xlsx": str(out_xlsx_path) if out_xlsx_path else "",
        "out_checklist": str(checklist_path) if checklist_path else "",
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="rooms.csv -> space type, thermal zones, 90.1 LPD & 62.1 OA CSV")
    ap.add_argument("rooms_csv", nargs="?", help="cad2ies 输出的 *_rooms.csv（或任何含 name,area_m2 的 CSV）")
    ap.add_argument("--learn", default="", help="从改好的 *_params.xlsx / .csv 自动记住公司新关键词到 tables/custom_keywords.csv")
    ap.add_argument("--lpd", default="", help="ASHRAE 90.1 LPD 表路径（默认 tables/lpd_90_1.csv）")
    ap.add_argument("--oa", default="", help="ASHRAE 62.1 新风表路径（默认 tables/oa_62_1.csv）")
    ap.add_argument("--ez", type=float, default=0.8, help="送风效率 Ez（冷风吊顶 1.0，热风吊顶 0.8）")
    ap.add_argument("--out", default="", help="输出 CSV 路径（默认 <输入>_params.csv）")
    a = ap.parse_args()

    if a.learn:
        learned = learn_from_params(a.learn, lpd_csv=a.lpd or None)
        if learned:
            print(f"[公司词库] 已记住 {len(learned)} 条新关键词（下次所有项目自动生效）:")
            for kw, st in learned:
                print(f"  {kw} -> {st}")
        else:
            print("[公司词库] 没有发现新的未收录关键词。")
        if not a.rooms_csv:
            return 0
    if not a.rooms_csv:
        ap.error("请提供 rooms_csv，或使用 --learn 参数")

    inp = Path(a.rooms_csv).resolve()
    out = Path(a.out).resolve() if a.out else inp.with_name(inp.stem.removesuffix("_rooms") + "_params.csv")
    stats = generate_params(inp, out, lpd_csv=a.lpd or None, oa_csv=a.oa or None, ez=a.ez)
    print(f"[参数表] {stats['rooms']} 间 | 已分类 {stats['classified']} 间 | 建议热区 {stats['zones']} 个 -> {out}")
    if stats.get("out_xlsx"):
        print(f"  [动态公式 Excel] {stats['out_xlsx']}")
    if stats["unmatched"]:
        print(f"  未匹配（可在 space_type 列手填）: {', '.join(stats['unmatched'][:15])}")
    if stats["missing_tables"]:
        print("  系数表尚有空值（按项目指定版本填入 tables/*.csv 后重跑即可自动算出 W 与 L/s）")
    return 0


if __name__ == "__main__":
    try:
        import error_log
        raise SystemExit(error_log.run_with_logging("room_params", main))
    except ImportError:
        raise SystemExit(main())
