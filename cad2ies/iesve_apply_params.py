"""IES VE Python API script: batch-apply cad2ies rooms, groups, templates, and facade constructions.

Zero code-editing workflow for template mapping:
  Step 1: Set PARAMS_CSV below (keep DRY_RUN = True) and run once inside IES VE
          (Tools -> Python Script Editor).
          -> It reads all Thermal Templates & Constructions already in your VE project,
             auto-guesses the closest match for each space_type, and writes a tiny
             Excel-openable file `iesve_mapping.csv` next to your *_params.csv.
  Step 2: Open `iesve_mapping.csv` in Excel (only ~8 rows!), check/tweak the
          `ve_target` column (all available VE names are listed right in the file),
          and save.
  Step 3: Change DRY_RUN = False below and run again -> applies Room Groups,
          Thermal Templates, and (optional) Facade Constructions in one click!

Built against the official IES VE Python API (`iesve`). Tested offline with a
mock `iesve` module; verify with DRY_RUN = True first inside live IES VE.
"""
from __future__ import annotations

import csv
import re
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

# ===================== ONLY 2 SETTINGS TO TOUCH =====================
PARAMS_CSV = r"C:\path\to\project_params.csv"
DRY_RUN = True  # Step 1: True (generates iesve_mapping.csv safely) -> Step 3: False (applies)
# ====================================================================

CREATE_ZONE_GROUPS = True
GROUP_SCHEME_NAME = "cad2ies_Zones"

PALETTE = [
    (90, 143, 214), (230, 168, 76), (59, 214, 113), (242, 116, 107),
    (155, 114, 207), (56, 217, 245), (217, 130, 181), (132, 165, 157),
]


def _is_auto_room_id(rid: str) -> bool:
    """Sequential RM000001 IDs from cad2ies.py are local to one export and can shift across revisions."""
    return bool(re.fullmatch(r"RM\d{6}", (rid or "").strip()))


def load_params(csv_path: str) -> Tuple[Dict[str, dict], Dict[str, dict], Dict[str, int], set[str], Dict[str, List[dict]]]:
    """Load *_params.csv safely:
    - by_id: only unique room_ids (duplicates recorded in dup_ids)
    - by_unique_name: only names that appear exactly once (duplicates recorded in dup_names)
    """
    raw_by_id: Dict[str, List[dict]] = defaultdict(list)
    raw_by_name: Dict[str, List[dict]] = defaultdict(list)
    type_counts: Dict[str, int] = defaultdict(int)
    with Path(csv_path).open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            name = (row.get("name") or "").strip()
            if not name or name.upper() == "TOTAL":
                continue
            rid = (row.get("room_id") or "").strip()
            if rid:
                raw_by_id[rid].append(row)
            raw_by_name[name].append(row)
            st = (row.get("space_type") or "").strip()
            if st:
                type_counts[st] += 1
    dup_ids = {k for k, v in raw_by_id.items() if len(v) > 1}
    by_id = {k: v[0] for k, v in raw_by_id.items() if len(v) == 1}
    by_unique_name = {k: v[0] for k, v in raw_by_name.items() if len(v) == 1}
    dup_names = {k: v for k, v in raw_by_name.items() if len(v) > 1}
    return by_id, by_unique_name, dict(type_counts), dup_ids, dup_names


def _tokens(s: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", s.lower()) if len(t) >= 2}


def fuzzy_match_template(space_type: str, available_names: Sequence[str]) -> str:
    """Pick the closest VE template name by case-insensitive exact match or token overlap."""
    if not space_type or not available_names:
        return ""
    low = space_type.strip().lower()
    for cand in available_names:
        if cand.strip().lower() == low:
            return cand
    st_toks = _tokens(space_type)
    if not st_toks:
        return ""
    best_name, best_score = "", 0.0
    for cand in available_names:
        ct = _tokens(cand)
        if not ct:
            continue
        inter = len(st_toks & ct)
        if inter == 0:
            continue
        # Recall on space_type tokens + small Jaccard tie-breaker
        score = inter / len(st_toks) + 0.25 * (inter / len(st_toks | ct))
        if score > best_score:
            best_score, best_name = score, cand
    return best_name if best_score >= 0.45 else ""


def _cardinal_from_deg(deg: float) -> str:
    d = deg % 360.0
    if d < 45.0 or d >= 315.0:
        return "N"
    if d < 135.0:
        return "E"
    if d < 225.0:
        return "S"
    return "W"


def _lookup_dir(mapping: Dict[str, str], direction: str) -> Optional[str]:
    if not mapping:
        return None
    d = direction.upper()
    return mapping.get(d) or mapping.get("*")


def _load_cdb_constructions(iesve_mod) -> Tuple[Dict[str, object], List[str]]:
    out: Dict[str, object] = {}
    names: List[str] = []
    try:
        db = iesve_mod.VECdbDatabase.get_current_database()
        projects = db.get_projects() if hasattr(db, "get_projects") else []
        for proj in projects:
            for cid, cobj in (proj.get_constructions() or {}).items():
                cid_s = str(cid)
                out[cid_s] = cobj
                cname = getattr(cobj, "description", None) or getattr(cobj, "name", None)
                if cname:
                    out[str(cname)] = cobj
                    names.append(f"{cid_s} ({cname})")
                else:
                    names.append(cid_s)
    except Exception as ex:
        print(f"[Note] Could not list CDB constructions automatically: {ex}")
    return out, sorted(set(names))


def write_mapping_csv(
    mapping_csv: Path,
    type_counts: Dict[str, int],
    ve_templates: Sequence[str],
    ve_constructions: Sequence[str],
) -> Path:
    """Create a simple Excel-editable mapping CSV with auto-guessed VE template names."""
    tpl_hint = " | ".join(ve_templates) if ve_templates else "(run inside IES VE to list project templates)"
    cdb_hint = " | ".join(ve_constructions[:20]) if ve_constructions else "(optional: paste VE construction ID)"
    cols = ["kind", "cad2ies_key", "room_count", "ve_target", "available_in_ve"]
    with mapping_csv.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for st, cnt in sorted(type_counts.items(), key=lambda kv: (-kv[1], kv[0])):
            guess = fuzzy_match_template(st, ve_templates)
            w.writerow({
                "kind": "template",
                "cad2ies_key": st,
                "room_count": cnt,
                "ve_target": guess,
                "available_in_ve": tpl_hint,
            })
        for kind, dirs in [("facade_wall", ["*", "N", "S", "E", "W"]), ("facade_glazing", ["*", "N", "S", "E", "W"])]:
            for d in dirs:
                w.writerow({
                    "kind": kind,
                    "cad2ies_key": d,
                    "room_count": "",
                    "ve_target": "",
                    "available_in_ve": cdb_hint,
                })
    return mapping_csv


def read_mapping_csv(mapping_csv: Path) -> Tuple[Dict[str, str], Dict[str, str], Dict[str, str]]:
    tmap: Dict[str, str] = {}
    wmap: Dict[str, str] = {}
    gmap: Dict[str, str] = {}
    with mapping_csv.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            kind = (row.get("kind") or "").strip().lower()
            key = (row.get("cad2ies_key") or "").strip()
            target = (row.get("ve_target") or "").strip()
            if not key or not target:
                continue
            if kind == "template":
                tmap[key] = target
            elif kind == "facade_wall":
                wmap[key.upper()] = target
            elif kind == "facade_glazing":
                gmap[key.upper()] = target
    return tmap, wmap, gmap


def apply_params(
    params_csv: str = PARAMS_CSV,
    dry_run: bool = DRY_RUN,
    mapping_csv: Optional[str] = None,
    create_zone_groups: bool = CREATE_ZONE_GROUPS,
    group_scheme_name: str = GROUP_SCHEME_NAME,
    template_map: Optional[Dict[str, str]] = None,
    wall_constructions: Optional[Dict[str, str]] = None,
    glazing_constructions: Optional[Dict[str, str]] = None,
    apply_facade_to_all_rooms: bool = False,
    iesve_mod=None,
) -> Dict[str, object]:
    if iesve_mod is None:
        import iesve as iesve_mod  # type: ignore

    p_path = Path(params_csv)
    m_path = Path(mapping_csv) if mapping_csv else p_path.with_name("iesve_mapping.csv")

    by_id, by_unique_name, type_counts, dup_ids, dup_names = load_params(str(p_path))
    if dup_ids:
        print(f"[警告] CSV 中存在重复 room_id（已跳过写入，请核对）: {sorted(dup_ids)}")
    project = iesve_mod.VEProject.get_current_project()
    if not project:
        raise RuntimeError("No active IES VE project open.")
    model = project.models[0]

    # 1. Inspect available thermal templates & constructions in the VE project
    templates_by_name: Dict[str, object] = {}
    try:
        raw_tpls = project.thermal_templates(assigned=False) or {}
        for tpl in raw_tpls.values():
            tname = getattr(tpl, "name", "")
            if tname:
                templates_by_name[tname] = tpl
    except Exception as ex:
        print(f"[Note] Could not read thermal_templates: {ex}")
    ve_tpl_names = sorted(templates_by_name.keys())
    cdb_map, ve_cdb_names = _load_cdb_constructions(iesve_mod)

    # 2. Load or auto-create iesve_mapping.csv (so user never edits Python dicts)
    if template_map is None and wall_constructions is None and glazing_constructions is None:
        if not m_path.exists():
            write_mapping_csv(m_path, type_counts, ve_tpl_names, ve_cdb_names)
            print(f"[已生成对照表] {m_path}")
            print("  用 Excel 打开核对 ve_target 列（已自动猜好最接近的模板名），保存后把 DRY_RUN 改成 False 重跑即可。")
        tmap, wmap, gmap = read_mapping_csv(m_path)
    else:
        tmap = template_map or {}
        wmap = wall_constructions or {}
        gmap = glazing_constructions or {}

    print(f"=== IES VE Batch Apply (DRY_RUN={dry_run}) ===")
    print(f"VE Thermal Templates ({len(ve_tpl_names)}): {ve_tpl_names}")

    # 3. Match VE room bodies to *_params.csv
    all_bodies = model.get_bodies(selectedOnly=False)
    room_type = getattr(getattr(iesve_mod, "VEBody_type", None), "room", None)
    rooms = [b for b in all_bodies if room_type is None or getattr(b, "type", room_type) == room_type]

    by_zone: Dict[str, List[str]] = defaultdict(list)
    by_template: Dict[str, List[str]] = defaultdict(list)
    matched = 0
    unmatched: List[str] = []
    ambiguous: List[str] = []

    # Two-pass strict 1-to-1 matching:
    # Pass 1 binds unique room_id matches and consumes those CSV rows so no second
    # VE room with the same name can borrow an already-bound record.
    # Pass 2 falls back to name ONLY when unique on BOTH CSV and VE sides and unconsumed.
    body_info = [
        (body, str(getattr(body, "id", "") or ""), str(getattr(body, "name", "") or ""))
        for body in rooms
    ]
    ve_id_counts: Dict[str, int] = defaultdict(int)
    ve_name_counts: Dict[str, int] = defaultdict(int)
    for _body, bid, bname in body_info:
        if bid:
            ve_id_counts[bid] += 1
        if bname:
            ve_name_counts[bname] += 1

    used_csv_rows: set[int] = set()
    conflicted_csv_rows: set[int] = set()
    has_auto_id_mismatch = False
    matched_bodies: List[object] = []
    deferred: List[Tuple[object, str, str]] = []

    def _bind(body_obj: object, bid: str, row: Dict[str, str]) -> None:
        nonlocal matched
        used_csv_rows.add(id(row))
        matched_bodies.append(body_obj)
        matched += 1
        st = (row.get("space_type") or "").strip()
        zid = (row.get("zone_id") or "").strip()
        if zid:
            by_zone[zid].append(bid)
        tpl_name = tmap.get(st, "")
        if tpl_name:
            by_template[tpl_name].append(bid)

    for body_obj, bid, bname in body_info:
        if bid in dup_ids:
            ambiguous.append(f"{bid} ({bname}): duplicate room_id in CSV")
            continue
        if bid and ve_id_counts[bid] > 1:
            ambiguous.append(f"{bid} ({bname}): duplicate room_id in VE model")
            continue
        row = by_id.get(bid)
        if row is not None:
            csv_name = (row.get("name") or "").strip()
            # Guard against applying an older revision's CSV with shifted sequential RM000001 IDs
            if (
                _is_auto_room_id(bid)
                and bname
                and csv_name
                and bname != bid
                and bname.strip().lower() != csv_name.strip().lower()
            ):
                has_auto_id_mismatch = True
                conflicted_csv_rows.add(id(row))
                ambiguous.append(
                    f"{bid} (VE='{bname}' vs CSV='{csv_name}'): auto room_id name mismatch — "
                    f"CSV may be from another revision; re-export params from current model"
                )
                continue
            _bind(body_obj, bid, row)
        else:
            deferred.append((body_obj, bid, bname))

    for body_obj, bid, bname in deferred:
        if bname in dup_names:
            cands = [f"{c.get('floor','')}:{c.get('room_id','')}:{c.get('zone_id','')}" for c in dup_names[bname]]
            ambiguous.append(f"{bid} ({bname}): ambiguous name in CSV ({', '.join(cands)})")
            continue
        row = by_unique_name.get(bname)
        if row is None:
            unmatched.append(f"{bid} ({bname})")
            continue
        if id(row) in conflicted_csv_rows or (
            has_auto_id_mismatch and _is_auto_room_id(str(row.get("room_id") or ""))
        ):
            ambiguous.append(
                f"{bid} ({bname}): skipped because CSV auto room_ids conflict with current VE model revision"
            )
            continue
        if id(row) in used_csv_rows:
            ambiguous.append(
                f"{bid} ({bname}): CSV row already bound by room_id ({row.get('room_id', '')})"
            )
            continue
        if ve_name_counts[bname] > 1:
            ambiguous.append(
                f"{bid} ({bname}): duplicate room name in VE model ({ve_name_counts[bname]} rooms)"
            )
            continue
        _bind(body_obj, bid, row)

    print(f"Matched rooms: {matched}/{len(rooms)} (unmatched: {len(unmatched)}, ambiguous/conflict: {len(ambiguous)})")
    for msg in ambiguous[:15]:
        print(f"  [SKIP CONFLICT] {msg}")

    # 4. Room Groups by zone_id
    groups_created = 0
    if create_zone_groups and by_zone:
        print(f"\n[1/3 Room Groups] Scheme '{group_scheme_name}': {len(by_zone)} groups")
        rg = None if dry_run else iesve_mod.RoomGroups()
        scheme = None if dry_run else rg.create_grouping_scheme(group_scheme_name)
        for idx, (zid, rids) in enumerate(sorted(by_zone.items())):
            print(f"  Group '{zid}': {len(rids)} rooms")
            if not dry_run:
                gh = rg.create_room_group(scheme, zid, PALETTE[idx % len(PALETTE)])
                rg.assign_rooms_to_group(scheme, gh, rids)
            groups_created += 1

    # 5. Thermal Templates by space_type
    tpl_assigned_rooms = 0
    if by_template:
        print(f"\n[2/3 Thermal Templates] {len(by_template)} mappings")
        for tpl_name, rids in sorted(by_template.items()):
            tpl_obj = templates_by_name.get(tpl_name)
            if tpl_obj is None:
                print(f"  [SKIP] Template '{tpl_name}' not found in VE project ({len(rids)} rooms)")
                continue
            print(f"  Assign '{tpl_name}' -> {len(rids)} rooms")
            if not dry_run:
                model.assign_thermal_template_to_rooms(tpl_obj, rids)
            tpl_assigned_rooms += len(rids)

    # 6. Facade Constructions by orientation (optional, restricted to matched rooms & whitelisted wall/glazing types)
    surf_assigned = 0
    if wmap or gmap:
        print("\n[3/3 Facade Constructions by orientation]")
        if has_auto_id_mismatch and not apply_facade_to_all_rooms:
            print("  [SKIP] Cross-revision CSV conflict detected; skipping facade construction writes.")
        else:
            facade_rooms = rooms if apply_facade_to_all_rooms else matched_bodies
            non_wall_tokens = ("roof", "floor", "ground", "ceiling", "slab", "door", "partition", "internal", "int_")
            for body in facade_rooms:
                for surf in (body.get_surfaces() or []):
                    props = surf.get_properties() if hasattr(surf, "get_properties") else {}
                    stype = str(props.get("type", getattr(surf, "type", ""))).strip().lower()
                    is_ext = ("ext" in stype or bool(props.get("is_external", False))) and not any(
                        tok in stype for tok in ("internal", "int_", "partition")
                    )
                    if not is_ext:
                        continue
                    is_glz = any(k in stype for k in ("glaz", "win")) and not any(
                        tok in stype for tok in ("roof", "floor", "ground", "ceiling", "slab", "door")
                    )
                    is_wall = ("wall" in stype) and not any(tok in stype for tok in non_wall_tokens) and not is_glz
                    if not is_glz and not is_wall:
                        continue
                    ori_deg = props.get("orientation", getattr(surf, "orientation", None))
                    if ori_deg is None:
                        continue
                    card = _cardinal_from_deg(float(ori_deg))
                    target_name = _lookup_dir(gmap if is_glz else wmap, card)
                    if not target_name:
                        continue
                    cobj = cdb_map.get(target_name, target_name)
                    if not dry_run:
                        body.assign_construction(cobj, surf)
                    surf_assigned += 1
            print(f"  Exterior wall/glazing surfaces matched: {surf_assigned}")
            if not dry_run and surf_assigned > 0 and hasattr(model, "rebuild_adjacencies"):
                model.rebuild_adjacencies()

    print(f"\nFinished (DRY_RUN={dry_run}).")
    return {
        "matched_rooms": matched,
        "unmatched_rooms": len(unmatched),
        "ambiguous_rooms": len(ambiguous),
        "duplicate_ids": sorted(dup_ids),
        "groups": groups_created,
        "template_assigned_rooms": tpl_assigned_rooms,
        "facade_surfaces": surf_assigned,
        "mapping_csv": str(m_path) if m_path.exists() else "",
    }


if __name__ == "__main__":
    try:
        import error_log
        raise SystemExit(error_log.run_with_logging("iesve_apply_params", apply_params))
    except ImportError:
        apply_params()
