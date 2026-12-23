"""IES VE Python API starter script: apply cad2ies *_params.csv inside IES VE.

NOTE: This is a starter template for when IES VE is installed. It has NOT been
executed offline because it requires IES VE's built-in Python environment
(`import iesve`). Verify method signatures against your installed IES VE
version's Python API reference before running on a production model.

Usage inside IES VE (Tools -> Python Script Editor):
  1. Import <project>.gem via File -> Import -> BIM File.
  2. Edit PARAMS_CSV and TEMPLATE_MAP below to match your project templates.
  3. Set DRY_RUN = True first to print planned assignments; then set False.
"""
from __future__ import annotations

import csv
from pathlib import Path

# --- Configure these 3 items in IES VE ---
PARAMS_CSV = r"C:\path\to\project_params.csv"
DRY_RUN = True
# Map cad2ies space_type -> exact thermal template name in your VE Building Template Manager
TEMPLATE_MAP = {
    "Office - open plan": "Office - Open Plan",
    "Office - enclosed": "Office - Enclosed",
    "Conference/meeting": "Conference",
    "Corridor": "Corridor",
    "Lobby": "Lobby",
    "Restroom": "Restroom",
    "Dormitory": "Dormitory",
}


def load_params(csv_path: str) -> tuple[dict[str, dict], dict[str, dict]]:
    by_id: dict[str, dict] = {}
    by_name: dict[str, dict] = {}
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


def main() -> None:
    import iesve  # type: ignore

    by_id, by_name = load_params(PARAMS_CSV)
    project = iesve.VEProject.get_current_project()
    model = project.models[0]
    bodies = model.get_bodies(include_shading=False)

    matched = 0
    unmatched: list[str] = []
    for body in bodies:
        bid = getattr(body, "id", "") or ""
        bname = getattr(body, "name", "") or ""
        row = by_id.get(bid) or by_name.get(bname)
        if row is None:
            unmatched.append(f"{bid} ({bname})")
            continue
        matched += 1
        st = (row.get("space_type") or "").strip()
        zone_id = (row.get("zone_id") or "").strip()
        tpl_name = TEMPLATE_MAP.get(st, "")
        print(f"[MATCH] {bid} '{bname}' -> type='{st}', zone='{zone_id}', template='{tpl_name or '(none)'}'")
        if not DRY_RUN:
            # Verify exact IES VE API method names for your VE version before enabling:
            # - Room grouping: use iesve.VERoomGroups / body grouping API
            # - Thermal template assignment: body.set_thermal_template(tpl_obj)
            # - Custom LPD / OA attributes: set via body.get_room_data() / VEApacheAPI
            pass

    print(f"\nDone (DRY_RUN={DRY_RUN}): matched={matched}, unmatched={len(unmatched)}")
    if unmatched:
        print("Unmatched bodies:", ", ".join(unmatched[:20]))


if __name__ == "__main__":
    main()
