"""Room list -> ASHRAE 90.1 lighting power allowance + ASHRAE 62.1 outdoor air.

Input: a CSV room list (export from IES VE / Excel / dxf_rooms.py rooms.json)
  required columns: name, area_m2
  optional columns: space_type (manual override), people (design occupants),
                    installed_w (installed lighting watts)
Tables (fill from the standard you are using; empty cells are reported):
  tables/lpd_90_1.csv   space_type, keywords, lpd_w_per_ft2
  tables/oa_62_1.csv    space_type, rp_cfm_per_person, ra_cfm_per_ft2, default_people_per_1000ft2

Formulas
  Lighting (space-by-space method): allowance_W = LPD (W/ft2) x area (ft2)
  Outdoor air (ventilation rate procedure):
      Vbz = Rp x Pz + Ra x Az        (breathing zone outdoor air)
      Voz = Vbz / Ez                 (zone outdoor air, Ez = distribution effectiveness)

Output: <out>.csv (opens in Excel, Chinese OK) with every assumption written out,
        so a colleague can check each row.
Runs offline. Nothing is sent anywhere.
"""
import argparse, csv, json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
FT2_PER_M2 = 10.7639
LS_PER_CFM = 0.471947

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("rooms", help="rooms .csv, or rooms.json from dxf_rooms.py")
ap.add_argument("--lpd", default=os.path.join(HERE, "tables", "lpd_90_1.csv"))
ap.add_argument("--oa", default=os.path.join(HERE, "tables", "oa_62_1.csv"))
ap.add_argument("--ez", type=float, default=0.8,
                help="zone air distribution effectiveness (0.8 = ceiling supply of warm air; 1.0 = ceiling supply of cool air)")
ap.add_argument("--out", default="lighting_oa_result.csv")
a = ap.parse_args()


def read_csv(p):
    with open(p, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def num(s):
    try:
        return float(str(s).strip()) if str(s).strip() != "" else None
    except ValueError:
        return None


lpd = {r["space_type"]: r for r in read_csv(a.lpd)}
oa = {r["space_type"]: r for r in read_csv(a.oa)}

# rooms
if a.rooms.lower().endswith(".json"):
    rooms = [{"name": r["name"], "area_m2": r["area_m2"]} for r in json.load(open(a.rooms, encoding="utf-8"))["rooms"]]
else:
    rooms = read_csv(a.rooms)


def classify(name):
    """Return (space_type, matched keyword). Longest keyword wins, so 'open office' beats 'office'."""
    n = name.lower()
    best = (None, "")
    for st, row in lpd.items():
        for kw in row["keywords"].split(";"):
            kw = kw.strip().lower()
            if kw and kw in n and len(kw) > len(best[1]):
                best = (st, kw)
    return best


out, missing = [], set()
tot = {"area": 0, "allow": 0, "inst": 0, "voz": 0}
for r in rooms:
    name = r.get("name", "").strip()
    area_m2 = num(r.get("area_m2"))
    if not name or area_m2 is None:
        continue
    area_ft2 = area_m2 * FT2_PER_M2
    st = (r.get("space_type") or "").strip()
    how = "manual"
    if not st:
        st, kw = classify(name)
        how = f'keyword "{kw}"' if st else "NOT MATCHED - set space_type by hand"
    row = {"name": name, "area_m2": round(area_m2, 2), "area_ft2": round(area_ft2, 1),
           "space_type": st or "", "classified_by": how}

    # lighting
    L = num(lpd.get(st, {}).get("lpd_w_per_ft2")) if st else None
    if st and L is None:
        missing.add(f"90.1 LPD: {st}")
    allow = L * area_ft2 if L is not None else None
    inst = num(r.get("installed_w"))
    row.update({"lpd_w_ft2": L, "lpd_w_m2": round(L * FT2_PER_M2, 2) if L is not None else None,
                "allowance_w": round(allow, 0) if allow is not None else None,
                "installed_w": inst,
                "lighting_ok": ("YES" if inst <= allow else "NO") if (inst is not None and allow is not None) else ""})

    # outdoor air
    o = oa.get(st, {}) if st else {}
    rp, ra, dens = num(o.get("rp_cfm_per_person")), num(o.get("ra_cfm_per_ft2")), num(o.get("default_people_per_1000ft2"))
    people = num(r.get("people"))
    people_src = "given"
    if people is None and dens is not None:
        people, people_src = dens * area_ft2 / 1000, "default density"
    if st and (rp is None or ra is None):
        missing.add(f"62.1 Rp/Ra: {st}")
    if rp is not None and ra is not None and people is not None:
        vbz = rp * people + ra * area_ft2
        voz = vbz / a.ez
        row.update({"people": round(people, 1), "people_from": people_src, "rp_cfm_p": rp, "ra_cfm_ft2": ra,
                    "vbz_cfm": round(vbz, 0), "ez": a.ez, "voz_cfm": round(voz, 0), "voz_l_s": round(voz * LS_PER_CFM, 1)})
        tot["voz"] += voz
    tot["area"] += area_m2
    tot["allow"] += allow or 0
    tot["inst"] += inst or 0
    out.append(row)

cols = ["name", "area_m2", "area_ft2", "space_type", "classified_by",
        "lpd_w_ft2", "lpd_w_m2", "allowance_w", "installed_w", "lighting_ok",
        "people", "people_from", "rp_cfm_p", "ra_cfm_ft2", "vbz_cfm", "ez", "voz_cfm", "voz_l_s"]
with open(a.out, "w", encoding="utf-8-sig", newline="") as f:
    w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    for row in out:
        w.writerow(row)
    w.writerow({"name": "TOTAL", "area_m2": round(tot["area"], 1), "allowance_w": round(tot["allow"]),
                "installed_w": round(tot["inst"]) or None, "voz_cfm": round(tot["voz"]),
                "voz_l_s": round(tot["voz"] * LS_PER_CFM, 1)})

print(f"{len(out)} rooms -> {a.out}")
un = [r["name"] for r in out if not r["space_type"]]
if un:
    print("NOT MATCHED (add space_type column or a keyword):", ", ".join(un))
if missing:
    print("Table values still empty (fill tables/*.csv from the standard):")
    for m in sorted(missing):
        print("  -", m)
