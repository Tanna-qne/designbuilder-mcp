"""IES VE Python API script: batch-apply cad2ies rooms, groups, templates, and facade constructions.

Built against the official IES VE Python API (`iesve`):
  - VEProject.get_current_project() / project.thermal_templates(assigned=False)
  - VEModel.get_bodies(selectedOnly=False) / assign_thermal_template_to_rooms()
  - iesve.RoomGroups: create_grouping_scheme / create_room_group / assign_rooms_to_group
  - VEBody.get_surfaces() / surface.orientation / body.assign_construction() / rebuild_adjacencies()

NOTE: Tested offline with a mock `iesve` module; NOT yet executed inside a live
IES VE installation. Always run with DRY_RUN = True first to print your project's
exact template/construction names and preview every assignment safely.

Usage inside IES VE (Tools -> Python Script Editor):
  1. Import <project>.gem via File -> Import -> BIM File.
  2. Set PARAMS_CSV to your <project>_params.csv path.
  3. Run once with DRY_RUN = True: it prints all thermal templates and constructions
     already in your VE project, plus how each room will be grouped & assigned.
  4. Fill TEMPLATE_MAP and (optionally) FACADE_WALL_CONSTRUCTIONS / FACADE_GLAZING_CONSTRUCTIONS,
     set DRY_RUN = False, and run again.
"""
from __future__ import annotations

import csv
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# ===================== USER SETTINGS =====================
PARAMS_CSV = r"C:\path\to\project_params.csv"
DRY_RUN = True  # True = print plan & list VE templates only (safe); False = apply changes

# 1) Create a Room Grouping Scheme in VE using `zone_id` from *_params.csv
CREATE_ZONE_GROUPS = True
GROUP_SCHEME_NAME = "cad2ies_Zones"

# 2) Map cad2ies `space_type` -> exact Thermal Template name in VE Building Template Manager
TEMPLATE_MAP: Dict[str, str] = {
    "Office - open plan": "Office - Open Plan",
    "Office - enclosed": "Office - Enclosed",
    "Conference/meeting": "Conference",
    "Corridor": "Corridor",
    "Lobby": "Lobby",
    "Restroom": "Restroom",
    "Dormitory": "Dormitory",
}

# 3) Optional: assign constructions by exterior facade orientation ("N", "E", "S", "W", or "*")
#    Leave a dict empty {} to skip construction assignment.
#    Values can be either the construction ID or exact description name in VE CDB.
FACADE_WALL_CONSTRUCTIONS: Dict[str, str] = {
    # "N": "EXT_WALL_STD",
    # "S": "EXT_WALL_STD",
}
FACADE_GLAZING_CONSTRUCTIONS: Dict[str, str] = {
    # "N": "EXT_GLZ_NORTH",
    # "S": "EXT_GLZ_LOWE_SOUTH",
    # "E": "EXT_GLZ_LOWE_EW",
    # "W": "EXT_GLZ_LOWE_EW",
}
# =========================================================

PALETTE = [
    (90, 143, 214), (230, 168, 76), (59, 214, 113), (242, 116, 107),
    (155, 114, 207), (56, 217, 245), (217, 130, 181), (132, 165, 157),
]


def load_params(csv_path: str) -> Tuple[Dict[str, dict], Dict[str, dict]]:
    by_id: Dict[str, dict] = {}
    by_name: Dict[str, dict] = {}
    with Path(csv_path).open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            name = (row.get("name") or "").strip()
            if not name or name.upper() == "TOTAL":
                continue
            rid = (row.get("room_id") or "").strip()
            if rid:
                by_id[rid] = row
            by_name[name] = row
    return by_id, by_name


def _cardinal_from_deg(deg: float) -> str:
    """Convert IES VE surface orientation (degrees clockwise from North) to N/E/S/W."""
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


def _load_cdb_constructions(iesve_mod) -> Dict[str, object]:
    """Build {id_or_name: construction_obj} from the active VE Constructions Database."""
    out: Dict[str, object] = {}
    try:
        db = iesve_mod.VECdbDatabase.get_current_database()
        projects = db.get_projects() if hasattr(db, "get_projects") else []
        for proj in projects:
            for cid, cobj in (proj.get_constructions() or {}).items():
                out[str(cid)] = cobj
                cname = getattr(cobj, "description", None) or getattr(cobj, "name", None)
                if cname:
                    out[str(cname)] = cobj
    except Exception as ex:
        print(f"[Note] Could not list CDB constructions automatically: {ex}")
    return out


def apply_params(
    params_csv: str = PARAMS_CSV,
    dry_run: bool = DRY_RUN,
    create_zone_groups: bool = CREATE_ZONE_GROUPS,
    group_scheme_name: str = GROUP_SCHEME_NAME,
    template_map: Optional[Dict[str, str]] = None,
    wall_constructions: Optional[Dict[str, str]] = None,
    glazing_constructions: Optional[Dict[str, str]] = None,
    iesve_mod=None,
) -> Dict[str, int]:
    if iesve_mod is None:
        import iesve as iesve_mod  # type: ignore

    tmap = TEMPLATE_MAP if template_map is None else template_map
    wmap = FACADE_WALL_CONSTRUCTIONS if wall_constructions is None else wall_constructions
    gmap = FACADE_GLAZING_CONSTRUCTIONS if glazing_constructions is None else glazing_constructions

    by_id, by_name = load_params(params_csv)
    project = iesve_mod.VEProject.get_current_project()
    if not project:
        raise RuntimeError("No active IES VE project open.")
    model = project.models[0]

    # 1. Inspect available thermal templates in the project
    templates_by_name: Dict[str, object] = {}
    try:
        raw_tpls = project.thermal_templates(assigned=False) or {}
        for tpl in raw_tpls.values():
            tname = getattr(tpl, "name", "")
            if tname:
                templates_by_name[tname] = tpl
    except Exception as ex:
        print(f"[Note] Could not read thermal_templates: {ex}")

    print(f"=== IES VE Batch Apply (DRY_RUN={dry_run}) ===")
    print(f"Available VE Thermal Templates ({len(templates_by_name)}): {sorted(templates_by_name.keys())}")

    # 2. Match VE room bodies to *_params.csv
    all_bodies = model.get_bodies(selectedOnly=False)
    room_type = getattr(getattr(iesve_mod, "VEBody_type", None), "room", None)
    rooms = [b for b in all_bodies if room_type is None or getattr(b, "type", room_type) == room_type]

    by_zone: Dict[str, List[str]] = defaultdict(list)
    by_template: Dict[str, List[str]] = defaultdict(list)
    matched = 0
    unmatched: List[str] = []

    for body in rooms:
        bid = str(getattr(body, "id", "") or "")
        bname = str(getattr(body, "name", "") or "")
        row = by_id.get(bid) or by_name.get(bname)
        if row is None:
            unmatched.append(f"{bid} ({bname})")
            continue
        matched += 1
        st = (row.get("space_type") or "").strip()
        zid = (row.get("zone_id") or "").strip()
        if zid:
            by_zone[zid].append(bid)
        tpl_name = tmap.get(st, "")
        if tpl_name:
            by_template[tpl_name].append(bid)

    print(f"Matched rooms: {matched}/{len(rooms)} (unmatched: {len(unmatched)})")
    if unmatched:
        print("  Unmatched:", ", ".join(unmatched[:15]))

    # 3. Room Groups by zone_id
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

    # 4. Thermal Templates by space_type
    tpl_assigned_rooms = 0
    if by_template:
        print(f"\n[2/3 Thermal Templates] {len(by_template)} template mappings")
        for tpl_name, rids in sorted(by_template.items()):
            tpl_obj = templates_by_name.get(tpl_name)
            if tpl_obj is None:
                print(f"  [SKIP] Template '{tpl_name}' not found in VE project ({len(rids)} rooms)")
                continue
            print(f"  Assign '{tpl_name}' -> {len(rids)} rooms")
            if not dry_run:
                model.assign_thermal_template_to_rooms(tpl_obj, rids)
            tpl_assigned_rooms += len(rids)

    # 5. Facade Constructions by exterior wall/glazing orientation (optional)
    surf_assigned = 0
    if wmap or gmap:
        print("\n[3/3 Facade Constructions by orientation]")
        cdb = _load_cdb_constructions(iesve_mod)
        for body in rooms:
            for surf in (body.get_surfaces() or []):
                props = surf.get_properties() if hasattr(surf, "get_properties") else {}
                stype = str(props.get("type", getattr(surf, "type", ""))).lower()
                is_ext = "ext" in stype or bool(props.get("is_external", False))
                if not is_ext:
                    continue
                ori_deg = props.get("orientation", getattr(surf, "orientation", None))
                if ori_deg is None:
                    continue
                card = _cardinal_from_deg(float(ori_deg))
                is_glz = any(k in stype for k in ("glaz", "win", "open"))
                target_name = _lookup_dir(gmap if is_glz else wmap, card)
                if not target_name:
                    continue
                cobj = cdb.get(target_name, target_name)
                if not dry_run:
                    body.assign_construction(cobj, surf)
                surf_assigned += 1
        print(f"  Exterior surfaces matched: {surf_assigned}")
        if not dry_run and surf_assigned > 0 and hasattr(model, "rebuild_adjacencies"):
            model.rebuild_adjacencies()

    print(f"\nFinished (DRY_RUN={dry_run}).")
    return {
        "matched_rooms": matched,
        "unmatched_rooms": len(unmatched),
        "groups": groups_created,
        "template_assigned_rooms": tpl_assigned_rooms,
        "facade_surfaces": surf_assigned,
    }


if __name__ == "__main__":
    apply_params()
