"""Building revision manager: keep all revisions of each building together, auto-recognize
new drops of an existing building, diff Rev A -> Rev B, and carry over manual edits.

Usage:
  # Register a new version of a building (auto-matches existing projects by room fingerprint!)
  python project_hub.py ingest <workspace_dir> <new_rooms.csv> [--project 项目名] [--params old_edited_params.xlsx]

  # Direct diff between any two *_rooms.csv files
  python project_hub.py diff <revA_rooms.csv> <revB_rooms.csv> [--out diff.xlsx]
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import shutil
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import room_params


def _read_rooms(path: Path) -> List[Dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return [
            r for r in csv.DictReader(f)
            if (r.get("name") or "").strip() and (r.get("name") or "").strip().upper() != "TOTAL"
        ]


def _num(val: Optional[str]) -> float:
    try:
        return float(str(val or "").strip())
    except ValueError:
        return 0.0


def _opt_num(val: Optional[str]) -> Optional[float]:
    s = str(val or "").strip()
    if s == "":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _is_auto_room_id(rid: str) -> bool:
    """Sequential RM000001 IDs from cad2ies.py are local to one export, not persistent across revisions."""
    return bool(re.fullmatch(r"RM\d{6}", (rid or "").strip()))


def _room_keys(rows: Sequence[Dict[str, str]]) -> Dict[Tuple[str, str, int], Dict[str, str]]:
    """Stable per-room key: (floor, name, occurrence_index) ordered by area descending."""
    by_fn: Dict[Tuple[str, str], List[Dict[str, str]]] = defaultdict(list)
    for r in rows:
        fl = (r.get("floor") or "F1").strip()
        nm = (r.get("name") or "").strip()
        by_fn[(fl, nm)].append(r)
    out: Dict[Tuple[str, str, int], Dict[str, str]] = {}
    for (fl, nm), group in by_fn.items():
        group_sorted = sorted(group, key=lambda x: (-_num(x.get("area_m2")), x.get("room_id", "")))
        for idx, rec in enumerate(group_sorted, start=1):
            out[(fl, nm, idx)] = rec
    return out


def _fingerprint(rows: Sequence[Dict[str, str]]) -> Counter:
    return Counter(((r.get("floor") or "F1").strip(), (r.get("name") or "").strip()) for r in rows)


def _similarity(fp_a: Counter, fp_b: Counter) -> float:
    if not fp_a or not fp_b:
        return 0.0
    inter = sum((fp_a & fp_b).values())
    union = sum((fp_a | fp_b).values())
    return inter / union if union else 0.0


def _rows_to_records(rows: Sequence[Dict[str, str]]) -> List[Dict[str, object]]:
    out: List[Dict[str, object]] = []
    for i, r in enumerate(rows):
        out.append({
            "idx": i,
            "floor": (r.get("floor") or "F1").strip(),
            "name": (r.get("name") or "").strip(),
            "room_id": (r.get("room_id") or "").strip(),
            "area_m2": _num(r.get("area_m2")),
            "cx_m": _opt_num(r.get("cx_m")),
            "cy_m": _opt_num(r.get("cy_m")),
            "edits": {},
        })
    return out


def diff_revisions(
    rev_a_csv: Path | str,
    rev_b_csv: Path | str,
    out_xlsx: Path | str | None = None,
    area_tol_m2: float = 0.5,
    area_tol_pct: float = 2.0,
) -> Dict[str, object]:
    """Compare Rev A rooms.csv vs Rev B rooms.csv using 1-to-1 ID/position matching -> diff + Excel + text summary."""
    pa, pb = Path(rev_a_csv), Path(rev_b_csv)
    rows_a = _read_rooms(pa)
    rows_b = _read_rooms(pb)
    recs_a = _rows_to_records(rows_a)

    matched_b_to_a, _skipped = _match_rooms_1to1(recs_a, rows_b)
    matched_a = set(matched_b_to_a.values())

    # Identify unmatched (floor, name) pairs that exist on both sides as unresolved duplicates -> AMBIGUOUS
    unmatched_a_fn = Counter(
        ((r.get("floor") or "F1").strip(), (r.get("name") or "").strip())
        for i, r in enumerate(rows_a) if i not in matched_a
    )
    unmatched_b_fn = Counter(
        ((r.get("floor") or "F1").strip(), (r.get("name") or "").strip())
        for j, r in enumerate(rows_b) if j not in matched_b_to_a
    )
    ambiguous_fns = {fn for fn in unmatched_a_fn if fn in unmatched_b_fn}

    diff_rows: List[Dict[str, object]] = []
    counts = Counter()

    # 1. Matched 1-to-1 pairs
    for j, i in sorted(matched_b_to_a.items()):
        ra, rb = rows_a[i], rows_b[j]
        fl = (rb.get("floor") or ra.get("floor") or "F1").strip()
        nm = (rb.get("name") or ra.get("name") or "").strip()
        aa = _num(ra.get("area_m2"))
        ab = _num(rb.get("area_m2"))
        delta = ab - aa
        pct = (delta / aa * 100.0) if aa > 0 else (100.0 if ab > 0 else 0.0)
        if abs(delta) >= area_tol_m2 or abs(pct) >= area_tol_pct:
            status = "AREA_CHANGED"
        else:
            status = "UNCHANGED"
        counts[status] += 1
        diff_rows.append({
            "status": status,
            "floor": fl,
            "name": nm,
            "old_room_id": (ra.get("room_id") or "").strip(),
            "new_room_id": (rb.get("room_id") or "").strip(),
            "old_area_m2": round(aa, 2),
            "new_area_m2": round(ab, 2),
            "delta_m2": round(delta, 2),
            "delta_pct": round(pct, 1),
        })

    # 2. Unmatched old rooms (REMOVED or AMBIGUOUS)
    for i, ra in enumerate(rows_a):
        if i in matched_a:
            continue
        fl = (ra.get("floor") or "F1").strip()
        nm = (ra.get("name") or "").strip()
        aa = _num(ra.get("area_m2"))
        status = "AMBIGUOUS" if (fl, nm) in ambiguous_fns else "REMOVED"
        counts[status] += 1
        diff_rows.append({
            "status": status,
            "floor": fl,
            "name": nm,
            "old_room_id": (ra.get("room_id") or "").strip(),
            "new_room_id": "",
            "old_area_m2": round(aa, 2),
            "new_area_m2": "",
            "delta_m2": "" if status == "AMBIGUOUS" else round(-aa, 2),
            "delta_pct": "",
        })

    # 3. Unmatched new rooms (ADDED or AMBIGUOUS)
    for j, rb in enumerate(rows_b):
        if j in matched_b_to_a:
            continue
        fl = (rb.get("floor") or "F1").strip()
        nm = (rb.get("name") or "").strip()
        ab = _num(rb.get("area_m2"))
        status = "AMBIGUOUS" if (fl, nm) in ambiguous_fns else "ADDED"
        counts[status] += 1
        diff_rows.append({
            "status": status,
            "floor": fl,
            "name": nm,
            "old_room_id": "",
            "new_room_id": (rb.get("room_id") or "").strip(),
            "old_area_m2": "",
            "new_area_m2": round(ab, 2),
            "delta_m2": "" if status == "AMBIGUOUS" else round(ab, 2),
            "delta_pct": "",
        })

    # Put changed/ambiguous rows first so the user sees changes immediately
    order = {"AMBIGUOUS": 0, "ADDED": 1, "REMOVED": 2, "AREA_CHANGED": 3, "UNCHANGED": 4}
    diff_rows.sort(key=lambda r: (order[str(r["status"])], str(r["floor"]), str(r["name"]), str(r["old_room_id"]), str(r["new_room_id"])))

    xlsx_path: Optional[Path] = None
    txt_path: Optional[Path] = None
    if out_xlsx:
        xlsx_path = Path(out_xlsx)
        xlsx_path.parent.mkdir(parents=True, exist_ok=True)
        _write_diff_xlsx(xlsx_path, diff_rows, counts, pa.name, pb.name)
        txt_path = xlsx_path.with_name(xlsx_path.stem + "_摘要.txt")
        _write_diff_txt(txt_path, diff_rows, counts, pa.name, pb.name)

    return {
        "counts": dict(counts),
        "rows": diff_rows,
        "out_xlsx": str(xlsx_path) if xlsx_path else "",
        "out_txt": str(txt_path) if txt_path else "",
    }


def _write_diff_xlsx(out_xlsx: Path, rows: List[Dict[str, object]], counts: Counter, name_a: str, name_b: str) -> None:
    import openpyxl
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Rev_Diff"
    cols = ["status", "floor", "name", "old_room_id", "new_room_id", "old_area_m2", "new_area_m2", "delta_m2", "delta_pct"]
    ws.append(cols)
    hdr_fill = PatternFill("solid", fgColor="D9E1F2")
    fills = {
        "AMBIGUOUS": PatternFill("solid", fgColor="F8CBAD"),
        "ADDED": PatternFill("solid", fgColor="E2EFDA"),
        "REMOVED": PatternFill("solid", fgColor="FCE4D6"),
        "AREA_CHANGED": PatternFill("solid", fgColor="FFF2CC"),
    }
    bold = Font(bold=True)
    for i in range(1, len(cols) + 1):
        c = ws.cell(row=1, column=i)
        c.font = bold
        c.fill = hdr_fill

    for r_i, row in enumerate(rows, start=2):
        ws.append([row[k] for k in cols])
        fl = fills.get(str(row["status"]))
        if fl:
            for i in range(1, len(cols) + 1):
                ws.cell(row=r_i, column=i).fill = fl

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:I{max(1, len(rows) + 1)}"
    for i, w in enumerate([15, 8, 22, 12, 12, 13, 13, 11, 11], start=1):
        ws.column_dimensions[get_column_letter(i)].width = w

    ws2 = wb.create_sheet("Summary")
    ws2.append(["项", "数值"])
    ws2["A1"].font = ws2["B1"].font = bold
    ws2["A1"].fill = ws2["B1"].fill = hdr_fill
    for k, v in [
        ("旧版文件", name_a),
        ("新版文件", name_b),
        ("新增房间 (ADDED)", counts.get("ADDED", 0)),
        ("删除房间 (REMOVED)", counts.get("REMOVED", 0)),
        ("面积变化 (AREA_CHANGED)", counts.get("AREA_CHANGED", 0)),
        ("无变化 (UNCHANGED)", counts.get("UNCHANGED", 0)),
    ]:
        ws2.append([k, v])
    ws2.column_dimensions["A"].width = 26
    ws2.column_dimensions["B"].width = 28
    wb.save(out_xlsx)


def _write_diff_txt(out_txt: Path, rows: List[Dict[str, object]], counts: Counter, name_a: str, name_b: str) -> None:
    lines = [
        f"【图纸改版对比】{name_a} -> {name_b}",
        f"新增 {counts.get('ADDED', 0)} 间 | 删除 {counts.get('REMOVED', 0)} 间 | 面积变化 {counts.get('AREA_CHANGED', 0)} 间 | 无变化 {counts.get('UNCHANGED', 0)} 间",
        "",
    ]
    for status, title in [("ADDED", "新增房间"), ("REMOVED", "删除房间"), ("AREA_CHANGED", "面积变化")]:
        items = [r for r in rows if r["status"] == status]
        if not items:
            continue
        lines.append(f"== {title} ({len(items)}) ==")
        for r in items[:25]:
            if status == "ADDED":
                lines.append(f"  + [{r['floor']}] {r['name']}: {r['new_area_m2']} m²")
            elif status == "REMOVED":
                lines.append(f"  - [{r['floor']}] {r['name']}: 原 {r['old_area_m2']} m²")
            else:
                lines.append(f"  ~ [{r['floor']}] {r['name']}: {r['old_area_m2']} -> {r['new_area_m2']} m² ({r['delta_m2']:+} m², {r['delta_pct']:+}%)")
    out_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _load_prev_records(
    prev_params_file: Path,
    prev_rooms_file: Optional[Path] = None,
) -> List[Dict[str, object]]:
    """Read previous revision rooms + confirmed manual edits, enriched with centroid coordinates."""
    if not prev_params_file.exists():
        return []
    rows: List[Dict[str, str]] = []
    if prev_params_file.suffix.lower() == ".xlsx":
        import openpyxl
        # Read formulas (data_only=False) so manual constants (e.g. 12 or 0) typed into Q
        # are cleanly distinguished from untouched default-density formulas ('=IF(...)').
        wb = openpyxl.load_workbook(prev_params_file, data_only=False)
        ws = wb["Rooms"] if "Rooms" in wb.sheetnames else wb.active
        headers = [str(c.value or "").strip() for c in ws[1]]
        for r in ws.iter_rows(min_row=2, values_only=True):
            row_dict = {headers[i]: ("" if r[i] is None else str(r[i])) for i in range(min(len(headers), len(r)))}
            row_dict["_from_xlsx"] = "1"
            rows.append(row_dict)
    else:
        with prev_params_file.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))

    param_rows = [
        r for r in rows
        if (r.get("name") or "").strip() and (r.get("name") or "").strip().upper() != "TOTAL"
    ]
    geom_rows = _read_rooms(prev_rooms_file) if (prev_rooms_file and prev_rooms_file.exists()) else []

    # Join same-version rooms.csv to params rows for centroid coordinates (cx_m, cy_m)
    geom_by_id: Dict[str, Dict[str, str]] = {}
    id_counts = Counter((gr.get("room_id") or "").strip() for gr in geom_rows if (gr.get("room_id") or "").strip())
    for gr in geom_rows:
        grid = (gr.get("room_id") or "").strip()
        if grid and id_counts[grid] == 1:
            geom_by_id[grid] = gr

    exact_order = (
        len(param_rows) == len(geom_rows)
        and all(
            (p.get("room_id") or "").strip() == (g.get("room_id") or "").strip()
            and (p.get("name") or "").strip() == (g.get("name") or "").strip()
            for p, g in zip(param_rows, geom_rows)
        )
    )

    records: List[Dict[str, object]] = []
    for i, r in enumerate(param_rows):
        nm = (r.get("name") or "").strip()
        fl = (r.get("floor") or "F1").strip()
        rid = (r.get("room_id") or "").strip()
        rec: Dict[str, str] = {}
        st_val = (r.get("space_type") or "").strip()
        if st_val and not st_val.startswith("="):
            rec["space_type"] = st_val
        ppl_val = (r.get("people") or "").strip()
        if r.get("_from_xlsx") == "1":
            # In Excel, any literal non-formula value in Q (including 0) is a manual override;
            # untouched default-density cells start with '=' and are ignored.
            if ppl_val != "" and not ppl_val.startswith("="):
                rec["people"] = ppl_val
        elif (r.get("people_from") or "").strip() == "manual" and ppl_val != "":
            rec["people"] = ppl_val
        inst_val = (r.get("installed_w") or "").strip()
        if inst_val != "" and not inst_val.startswith("="):
            rec["installed_w"] = inst_val

        g_src = geom_rows[i] if exact_order else geom_by_id.get(rid, r)
        records.append({
            "idx": i,
            "floor": fl,
            "name": nm,
            "room_id": rid,
            "area_m2": _num(r.get("area_m2") or g_src.get("area_m2")),
            "cx_m": _opt_num(g_src.get("cx_m")),
            "cy_m": _opt_num(g_src.get("cy_m")),
            "edits": rec,
        })
    return records


def _match_rooms_1to1(
    prev_records: Sequence[Dict[str, object]],
    new_rows: Sequence[Dict[str, str]],
) -> Tuple[Dict[int, int], List[str]]:
    """Strict 1-to-1 room matching across revisions (shared by carry-over and diff_revisions).

    1. Unique non-auto room_id with consistent (floor, name).
    2. Geometry centroid (cx_m, cy_m) + (floor, name) within room-scale tolerance.
    3. Globally unique (floor, name) fallback ONLY when geometry is unavailable.
    Never reuses a consumed old room record and leaves conflicts/ambiguous rooms unmatched.
    """
    matched_idx: Dict[int, int] = {}
    used_prev: set[int] = set()
    skipped_ambiguous: List[str] = []

    prev_stable_counts = Counter(
        str(p["room_id"]) for p in prev_records
        if p["room_id"] and not _is_auto_room_id(str(p["room_id"]))
    )
    new_stable_counts = Counter(
        (r.get("room_id") or "").strip() for r in new_rows
        if (r.get("room_id") or "").strip() and not _is_auto_room_id((r.get("room_id") or "").strip())
    )
    prev_by_stable_id = {
        str(p["room_id"]): p for p in prev_records
        if p["room_id"] and not _is_auto_room_id(str(p["room_id"])) and prev_stable_counts[str(p["room_id"])] == 1
    }

    prev_fn_counts = Counter((str(p["floor"]), str(p["name"])) for p in prev_records)
    new_fn_counts = Counter(((r.get("floor") or "F1").strip(), (r.get("name") or "").strip()) for r in new_rows)

    # Pass 1: unique persistent (non-auto) room_id with matching (floor, name)
    for ni, r in enumerate(new_rows):
        rid = (r.get("room_id") or "").strip()
        fl = (r.get("floor") or "F1").strip()
        nm = (r.get("name") or "").strip()
        if rid and not _is_auto_room_id(rid) and new_stable_counts[rid] == 1 and rid in prev_by_stable_id:
            pr = prev_by_stable_id[rid]
            if (str(pr["floor"]), str(pr["name"])) == (fl, nm):
                pidx = int(pr["idx"])
                matched_idx[ni] = pidx
                used_prev.add(pidx)

    # Pass 2: geometry (cx_m, cy_m) + (floor, name) strict 1-to-1 matching
    new_by_fn: Dict[Tuple[str, str], List[Tuple[int, float, float, float]]] = defaultdict(list)
    prev_by_fn_xy: Dict[Tuple[str, str], List[Tuple[int, float, float, float]]] = defaultdict(list)
    for ni, r in enumerate(new_rows):
        if ni in matched_idx:
            continue
        nx, ny = _opt_num(r.get("cx_m")), _opt_num(r.get("cy_m"))
        if nx is not None and ny is not None:
            fn = ((r.get("floor") or "F1").strip(), (r.get("name") or "").strip())
            new_by_fn[fn].append((ni, nx, ny, _num(r.get("area_m2"))))
    for p in prev_records:
        pidx = int(p["idx"])
        if pidx in used_prev:
            continue
        px, py = p["cx_m"], p["cy_m"]
        if px is not None and py is not None:
            fn = (str(p["floor"]), str(p["name"]))
            prev_by_fn_xy[fn].append((pidx, float(px), float(py), float(p["area_m2"])))

    for fn, n_list in new_by_fn.items():
        p_list = prev_by_fn_xy.get(fn, [])
        if not p_list:
            continue
        pairs: List[Tuple[float, int, int]] = []
        for ni, nx, ny, na in n_list:
            for pidx, px, py, pa in p_list:
                tol = max(0.5, min(2.0, 0.35 * math.sqrt(max(min(na, pa), 0.1))))
                d = math.hypot(nx - px, ny - py)
                if d <= tol:
                    pairs.append((d, ni, pidx))
        pairs.sort(key=lambda t: t[0])
        # Reject exact distance ties to avoid arbitrary selection
        tied_new: set[int] = set()
        tied_prev: set[int] = set()
        for i in range(len(pairs) - 1):
            d1, n1, p1 = pairs[i]
            d2, n2, p2 = pairs[i + 1]
            if abs(d1 - d2) <= 1e-3 and (n1 == n2 or p1 == p2):
                tied_new.update((n1, n2))
                tied_prev.update((p1, p2))
        for d, ni, pidx in pairs:
            if ni in matched_idx or pidx in used_prev or ni in tied_new or pidx in tied_prev:
                continue
            matched_idx[ni] = pidx
            used_prev.add(pidx)

    # Pass 3: globally unique (floor, name) fallback ONLY when coordinates are unavailable
    prev_by_unique_fn = {
        (str(p["floor"]), str(p["name"])): p
        for p in prev_records
        if prev_fn_counts[(str(p["floor"]), str(p["name"]))] == 1
    }
    for ni, r in enumerate(new_rows):
        if ni in matched_idx:
            continue
        fl = (r.get("floor") or "F1").strip()
        nm = (r.get("name") or "").strip()
        rid = (r.get("room_id") or "").strip()
        fn = (fl, nm)
        n_has_xy = _opt_num(r.get("cx_m")) is not None and _opt_num(r.get("cy_m")) is not None
        if new_fn_counts[fn] == 1 and fn in prev_by_unique_fn:
            pr = prev_by_unique_fn[fn]
            pidx = int(pr["idx"])
            p_has_xy = pr["cx_m"] is not None and pr["cy_m"] is not None
            if pidx in used_prev:
                skipped_ambiguous.append(f"[{fl}] {nm} ({rid or 'no-id'})")
            elif n_has_xy and p_has_xy:
                skipped_ambiguous.append(f"[{fl}] {nm} ({rid or 'no-id'}): position shifted")
            else:
                matched_idx[ni] = pidx
                used_prev.add(pidx)
        elif fn in prev_fn_counts and (new_fn_counts[fn] > 1 or prev_fn_counts[fn] > 1):
            skipped_ambiguous.append(f"[{fl}] {nm} ({rid or 'no-id'})")

    return matched_idx, skipped_ambiguous


def _match_prev_records(
    prev_records: Sequence[Dict[str, object]],
    new_rows: Sequence[Dict[str, str]],
) -> Tuple[Dict[int, Dict[str, str]], List[str]]:
    matched_idx, skipped_ambiguous = _match_rooms_1to1(prev_records, new_rows)
    edits_by_new_idx: Dict[int, Dict[str, str]] = {}
    for ni, pidx in matched_idx.items():
        edits = prev_records[pidx]["edits"]
        if isinstance(edits, dict) and edits:
            edits_by_new_idx[ni] = edits
    return edits_by_new_idx, skipped_ambiguous


def ingest_revision(
    workspace_dir: Path | str,
    new_rooms_csv: Path | str,
    project_name: str = "",
    match_threshold: float = 0.4,
    confirm_match: bool = False,
    custom_keywords_csv: Path | str | None = None,
) -> Dict[str, object]:
    """Archive an incoming *_rooms.csv, diff against the previous revision, and safely carry over edits.

    When project_name is omitted and an existing project looks similar, this returns
    status='NEEDS_CONFIRMATION' (with 0 carry-over) unless confirm_match=True, so a
    different building with similar generic room names never silently inherits another project's data.
    """
    ws = Path(workspace_dir).resolve()
    ws.mkdir(parents=True, exist_ok=True)
    src = Path(new_rooms_csv).resolve()
    new_rows = _read_rooms(src)
    new_fp = _fingerprint(new_rows)

    # 1. Auto-match against existing projects in workspace if project_name not forced
    matched_proj = project_name.strip()
    matched_score = 1.0 if matched_proj else 0.0
    if not matched_proj:
        best_p, best_s = "", 0.0
        for pdir in sorted(ws.iterdir()):
            idx_file = pdir / "project.json"
            if not pdir.is_dir() or not idx_file.exists():
                continue
            meta = json.loads(idx_file.read_text(encoding="utf-8"))
            old_fp = Counter({tuple(k.split("||", 1)): v for k, v in meta.get("fingerprint", {}).items()})
            score = _similarity(old_fp, new_fp)
            if score > best_s:
                best_s, best_p = score, pdir.name
        if best_s >= match_threshold:
            if not confirm_match:
                return {
                    "status": "NEEDS_CONFIRMATION",
                    "reason": "similar_project",
                    "project": "",
                    "suggested_project": best_p,
                    "similarity": round(best_s, 2),
                    "matched_existing": False,
                    "carried_over_rooms": 0,
                    "learned_keywords": [],
                    "version": "",
                    "version_dir": "",
                    "params_xlsx": "",
                    "diff": None,
                }
            matched_proj, matched_score = best_p, best_s
        else:
            candidate_proj = src.stem.removesuffix("_rooms")
            # Guard #16: never silently merge a low-similarity file into an existing project
            # that happens to share the same filename stem (e.g. floor_rooms.csv from another building).
            if (ws / candidate_proj / "project.json").exists() and not confirm_match:
                return {
                    "status": "NEEDS_CONFIRMATION",
                    "reason": "name_collision",
                    "project": "",
                    "suggested_project": candidate_proj,
                    "similarity": round(best_s, 2),
                    "matched_existing": False,
                    "carried_over_rooms": 0,
                    "learned_keywords": [],
                    "version": "",
                    "version_dir": "",
                    "params_xlsx": "",
                    "diff": None,
                }
            matched_proj = candidate_proj

    pdir = ws / matched_proj
    pdir.mkdir(parents=True, exist_ok=True)
    idx_file = pdir / "project.json"
    meta = json.loads(idx_file.read_text(encoding="utf-8")) if idx_file.exists() else {"project": matched_proj, "versions": []}

    ver_no = len(meta["versions"]) + 1
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    ver_tag = f"v{ver_no:02d}_{stamp}"
    vdir = pdir / ver_tag
    vdir.mkdir(parents=True, exist_ok=True)

    # Load previous revision rooms + manual edits and match 1-to-1 across revisions
    prev_ver = meta["versions"][-1] if meta["versions"] else None
    carried = 0
    skipped_ambiguous: List[str] = []
    learned: List[Tuple[str, str]] = []
    prev_records: List[Dict[str, object]] = []
    if prev_ver:
        prev_dir = pdir / prev_ver["tag"]
        prev_params = prev_dir / "params.xlsx" if (prev_dir / "params.xlsx").exists() else prev_dir / "params.csv"
        prev_rooms_path = prev_dir / "rooms.csv"
        if prev_params.exists():
            learned = room_params.learn_from_params(prev_params, custom_csv=custom_keywords_csv)
            prev_records = _load_prev_records(prev_params, prev_rooms_path)

    dest_rooms = vdir / "rooms.csv"
    if prev_records and new_rows:
        matched_edits, skipped_ambiguous = _match_prev_records(prev_records, new_rows)
        base_cols = list(new_rows[0].keys())
        for extra in ("space_type", "people", "installed_w"):
            if extra not in base_cols:
                base_cols.append(extra)
        with dest_rooms.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=base_cols)
            w.writeheader()
            for ni, r in enumerate(new_rows):
                row = dict(r)
                src_edits = matched_edits.get(ni)
                if src_edits:
                    for k, v in src_edits.items():
                        if not (row.get(k) or "").strip():
                            row[k] = v
                    carried += 1
                w.writerow(row)
    else:
        shutil.copy2(src, dest_rooms)

    # Generate params.csv + params.xlsx + checklist in this version folder
    pstats = room_params.generate_params(dest_rooms, vdir / "params.csv", custom_csv=custom_keywords_csv)

    # Diff against previous version if one exists
    diff_res = None
    if prev_ver:
        prev_rooms = pdir / prev_ver["tag"] / "rooms.csv"
        if prev_rooms.exists():
            diff_out = vdir / f"{prev_ver['tag']}_vs_{ver_tag}_变更对比.xlsx"
            diff_res = diff_revisions(prev_rooms, dest_rooms, out_xlsx=diff_out)

    meta["versions"].append({
        "tag": ver_tag,
        "source": src.name,
        "rooms": len(new_rows),
        "created_at": datetime.now().isoformat(timespec="seconds"),
    })
    meta["fingerprint"] = {f"{fl}||{nm}": cnt for (fl, nm), cnt in new_fp.items()}
    idx_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "status": "OK",
        "project": matched_proj,
        "version": ver_tag,
        "matched_existing": prev_ver is not None,
        "similarity": round(matched_score, 2),
        "carried_over_rooms": carried,
        "skipped_ambiguous": skipped_ambiguous,
        "learned_keywords": learned,
        "version_dir": str(vdir),
        "params_xlsx": pstats.get("out_xlsx", ""),
        "diff": diff_res,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Building project revision manager & Rev A vs Rev B diff")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_in = sub.add_parser("ingest", help="归档新版 *_rooms.csv（自动推荐已有项目，确认后归档、对比与继承）")
    p_in.add_argument("workspace", help="项目库根目录")
    p_in.add_argument("rooms_csv", help="新版的 *_rooms.csv")
    p_in.add_argument("--project", default="", help="手动指定项目名")
    p_in.add_argument("--confirm", action="store_true", help="非交互模式下自动确认归入推荐的已有项目")

    p_df = sub.add_parser("diff", help="直接对比两份 *_rooms.csv 的房间增删与面积变化")
    p_df.add_argument("rev_a")
    p_df.add_argument("rev_b")
    p_df.add_argument("--out", default="变更对比.xlsx")

    a = ap.parse_args()
    if a.cmd == "ingest":
        res = ingest_revision(a.workspace, a.rooms_csv, project_name=a.project, confirm_match=a.confirm)
        if res.get("status") == "NEEDS_CONFIRMATION":
            sug = res["suggested_project"]
            if res.get("reason") == "name_collision":
                print(f"[请确认] 同名项目「{sug}」已存在，但房间相似度仅 {res['similarity']:.0%}（可能是另一栋楼的同名文件）。")
                ans = input(f"请输入新项目名称以独立建档（或输入 yes 强制归入「{sug}」）：").strip()
                if not ans:
                    print("[已取消] 未输入项目名，未修改原项目历史。")
                    return 2
                chosen = sug if ans.lower() == "yes" else ans
            else:
                print(f"[请确认] 检测到已有相似项目「{sug}」（房间相似度 {res['similarity']:.0%}）。")
                ans = input(f"回车归入「{sug}」，或输入新项目名称以独立建档：").strip()
                chosen = sug if not ans else ans
            res = ingest_revision(a.workspace, a.rooms_csv, project_name=chosen, confirm_match=True)
        tag = f"归入已有项目（相似度 {res['similarity']:.0%}）" if res["matched_existing"] else "新建项目"
        print(f"[项目归档] {res['project']} / {res['version']}（{tag}）")
        print(f"  目录: {res['version_dir']}")
        if res["carried_over_rooms"]:
            print(f"  已安全继承上一版手工填写: {res['carried_over_rooms']} 间")
        if res.get("skipped_ambiguous"):
            print(f"  同名且无唯一编号、保留空值待核对: {', '.join(res['skipped_ambiguous'][:10])}")
        if res["learned_keywords"]:
            print(f"  已自动记住公司新词: {res['learned_keywords']}")
        if res["diff"]:
            print(f"  变更统计: {res['diff']['counts']}")
            print(f"  变更对比表: {res['diff']['out_xlsx']}")
        return 0
    if a.cmd == "diff":
        res = diff_revisions(a.rev_a, a.rev_b, out_xlsx=a.out)
        print(f"[改版对比] {res['counts']} -> {res['out_xlsx']}")
        return 0
    return 1


if __name__ == "__main__":
    try:
        import error_log
        raise SystemExit(error_log.run_with_logging("project_hub", main))
    except ImportError:
        raise SystemExit(main())
