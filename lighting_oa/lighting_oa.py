"""Offline room lighting and outdoor air worksheet. Project coefficients required."""
import argparse
from collections import Counter
import hashlib
import csv
from datetime import date
import json
import math
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
FT2_PER_M2 = 10.7639
LS_PER_CFM = 0.471947
COLS = ("name area_m2 area_ft2 space_type classified_by lpd_w_ft2 lpd_w_m2 "
        "allowance_w installed_w lighting_ok people people_from rp_cfm_p ra_cfm_ft2 "
        "vbz_cfm ez voz_cfm voz_l_s oa_type floor system exhaust_rate_cfm "
        "exhaust_units exhaust_cfm exhaust_from source_row status review").split()
TOTALS = ("area_m2", "allowance_w", "installed_w", "voz_cfm", "voz_l_s", "exhaust_cfm")
# Same default as dxf_import/rooms_to_gbxml.py --outdoor, so both outputs cover the same rooms.
OUTDOOR = r"DECK|PORCH|COVERED|BALCONY|阳台|露台"


def read_csv(path, required):
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fields = [s.strip() for s in reader.fieldnames or []]
        if not set(required) <= set(fields) or len(fields) != len(set(fields)):
            raise ValueError(f"{path}: require unique headers including {required}")
        reader.fieldnames = fields
        rows = []
        for r in reader:
            if None in r:
                raise ValueError(f"{path}:{reader.line_num}: too many columns, check commas")
            rows.append({k: (v or "").strip() for k, v in r.items()})
        return rows


def table(path, *fields):
    result = {}
    for r in read_csv(path, ("space_type", *fields)):
        key = r["space_type"]
        if not key or key in result:
            raise ValueError(f"{path}: missing or duplicate space_type {key!r}")
        result[key] = r
    return result


def keyword_hit(kw, name):
    """Latin keywords match whole words (plural s/es and trailing room numbers allowed),
    so "lab" no longer hits "Collaboration" and "tea" no longer hits "Teaching".
    Keywords without Latin letters (Chinese) still match as substrings."""
    if not re.search(r"[a-z]", kw):
        return kw in name
    return re.search(rf"(?<![a-z]){re.escape(kw)}(?:e?s)?(?![a-z])", name) is not None


def classify(name, lpd):
    folded = name.casefold()
    hits = []
    for st, row in lpd.items():
        for word in row["keywords"].split(";"):
            kw = word.strip().casefold()
            if not kw:
                continue
            pattern = re.escape(kw)
            if re.search(r"[a-z]", kw):
                pattern = rf"(?<![a-z]){pattern}(?:e?s)?(?![a-z])"
            hits.extend((m.start(), m.end(), st, kw) for m in re.finditer(pattern, folded))
    if not hits:
        return "", "NOT MATCHED"
    # Suppress substrings in a longer label, but not independent uses elsewhere.
    separate = [h for h in hits if not any(a <= h[0] and h[1] <= b and b-a > h[1]-h[0]
                                            for a, b, *_ in hits)]
    if len({h[2] for h in separate}) != 1:
        return "", "AMBIGUOUS"
    _, _, st, kw = max(separate, key=lambda h: len(h[3]))
    return st, f'keyword "{kw}"'


def candidates(name, lpd):
    """Every type any keyword points to, shown in the Excel review sheet."""
    folded = name.casefold()
    return sorted({st for st, row in lpd.items() for w in row["keywords"].split(";")
                   if (kw := w.strip().casefold()) and keyword_hit(kw, folded)})


def read_review(path, lpd, oa, key, numbered):
    """Confirmed types picked in the Review Required sheet of an earlier .xlsx result."""
    import openpyxl
    from contextlib import closing
    with closing(openpyxl.load_workbook(path, read_only=True, data_only=False, keep_links=False)) as book:
        return confirmed_rows(book, path, lpd, oa, key, dict(numbered))


def confirmed_rows(book, path, lpd, oa, key, rooms):
    if "Lists" not in book or book["Lists"]["D1"].value != key:
        raise ValueError("Input, standard or tables changed. Regenerate the review workbook.")
    if "Review Required" not in book.sheetnames:
        raise ValueError(f"{path}: no Review Required sheet")
    it = book["Review Required"].iter_rows(values_only=True)
    head = [str(c or "").strip() for c in next(it, ())]
    need = ("Source row", "Room", "Current type", "Confirm space_type", "Confirm OA type")
    if not set(need) <= set(head):
        raise ValueError(f"{path}: Review Required sheet lacks {need}; regenerate the .xlsx")
    col = {k: head.index(k) for k in need}
    out = {}
    for row in it:
        get = lambda k: str(row[col[k]] or "").strip() if col[k] < len(row) else ""
        name, st, ot = get("Room"), get("Confirm space_type"), get("Confirm OA type")
        if not name or not (st or ot):
            continue
        index = int(get("Source row"))
        if index not in rooms or name != field(rooms[index], "name") or index in out:
            raise ValueError("Invalid, duplicate or mismatched source row")
        st = st or get("Current type")
        if st not in lpd:
            raise ValueError(f"{path}: {name}: space_type {st!r} not in LPD table")
        if ot and ot not in oa:
            raise ValueError(f"{path}: {name}: OA type {ot!r} not in OA table")
        out[index] = dict(name=name, space_type=st, oa_type=ot)
    return out


def load_fixtures(path, kinds):
    """Use (room name, optional source row) to avoid reusing a count twice."""
    result = {}
    for r in read_csv(path, ("room",)):
        total, parts = 0, []
        for k in kinds:
            raw = r.get(k) or "0"
            try:
                v = int(raw)
            except ValueError:
                v = -1
            if v < 0:
                raise ValueError(f"{path}: {r['room']}: invalid {k}={raw!r}")
            total += v
            if v:
                parts.append(f"{k} {v}")
        key = (r["room"], r.get("source_row", ""))
        if key in result:
            raise ValueError(f"Duplicate fixture key {key}. Regenerate from the current plan.")
        result[key] = (total, ", ".join(parts))
    return result


HISTORY_COLS = ("name", "space_type", "oa_type", "standard", "confirmed_on")


def history_key(name):
    """Case/space-insensitive, trailing room numbers dropped: Focus Room 1 == focus room."""
    s = " ".join(name.casefold().split())
    return re.sub(r"[\s_#-]*\d+[a-z]?$", "", s) or s


def load_history(path, standard=""):
    """Only reuse unambiguous confirmations from this standard and project file."""
    if path is None or not path.exists():
        return {}
    result = {}
    latest = {}
    for r in read_csv(path, ("name", "space_type")):
        if r["name"] and r["space_type"] and field(r, "standard") == standard:
            latest[r["name"]] = r
    conflicts = set()
    for r in latest.values():
        k = history_key(r["name"])
        if k in result and any(field(result[k], f) != field(r, f) for f in ("space_type", "oa_type")):
            conflicts.add(k)
        result[k] = r
    for k in conflicts:
        result.pop(k)
    return result


def remember(path, rooms, history, standard):
    """Append rooms whose space_type was typed by hand. Identical entries are skipped."""
    new = []
    for r in rooms:
        name, st, oa_type = field(r, "name"), field(r, "space_type"), field(r, "oa_type")
        if not name or not st:
            continue
        old = history.get(history_key(name))
        if old and field(old, "space_type") == st and field(old, "oa_type") == oa_type:
            continue
        entry = dict(name=name, space_type=st, oa_type=oa_type, standard=standard,
                     confirmed_on=date.today().isoformat())
        history[history_key(name)] = entry
        new.append(entry)
    if new:
        exists = path.exists() and path.stat().st_size > 0
        with path.open("a", encoding="utf-8" if exists else "utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=HISTORY_COLS)
            if not exists:
                w.writeheader()
            w.writerows({k: csv_value(v) for k, v in e.items()} for e in new)
    return len(new)


def field(row, key):
    v = row.get(key)
    return "" if v is None else str(v).strip()


def number(raw, label, errors, *, positive=False, optional=False):
    if not raw:
        if not optional:
            errors.append(f"missing {label}")
        return None
    try:
        value = float(raw)
        if math.isfinite(value) and (value > 0 if positive else value >= 0):
            return value
    except ValueError:
        pass
    errors.append(f"invalid {label}={raw!r}")
    return None


def needs_exhaust(name, typ, air):
    return bool(re.search(r"exhaust|排风|排气|卫生间|洗手间|厕所|男厕|女厕|\b(?:wc|toilet|restroom)\d*\b",
                          " ".join((name, typ, field(air, "source_note"))), re.I))


def calculate(r, index, lpd, oa, default_ez, history=None):
    errors = []
    name = field(r, "name")
    if not name:
        errors.append("missing name")
    raw = re.sub(r"\s*(?:m\^?2|m²|㎡|平方米)$", "", field(r, "area_m2"), flags=re.I)
    area = number(raw, "area_m2", errors, positive=True)
    ft = area * FT2_PER_M2 if area is not None else None
    st = field(r, "space_type")
    # Priority: typed in this input > confirmed earlier (history) > keyword rules.
    hist = (history or {}).get(history_key(name)) if name and not st else None
    if st:
        how = "manual"
    elif hist:
        st = hist["space_type"]
        how = f'history "{hist["name"]}" {field(hist, "confirmed_on")}'.strip()
        if st not in lpd:
            errors.append(f"history type {st!r} not in LPD table - update history or set space_type")
    else:
        st, how = classify(name, lpd)
    if not st:
        errors.append(how + " - set space_type")
    oa_type = field(r, "oa_type") or (field(hist, "oa_type") if hist else "") or st
    light = lpd.get(st, {})
    air = oa.get(oa_type, {})
    lp = number(field(light, "lpd_w_per_ft2"), "LPD", errors)
    inst = number(field(r, "installed_w"), "installed_w", errors, optional=True)
    allow = lp * ft if None not in (lp, ft) else None
    ok = ("YES" if inst <= allow else "NO") if None not in (inst, allow) else ""
    rp = number(field(air, "rp_cfm_per_person"), "Rp", errors)
    ra = number(field(air, "ra_cfm_per_ft2"), "Ra", errors)
    ez = number(field(r, "ez") or str(default_ez), "Ez", errors, positive=True)
    people = None
    src = ""
    if field(r, "people"):
        people = number(field(r, "people"), "people", errors)
        src = "given"
    elif rp == 0:
        src = "not required (Rp=0)"
    elif rp is not None:
        density = number(field(air, "default_people_per_1000ft2"), "people or density", errors)
        if None not in (density, ft):
            people, src = density * ft / 1000, "default density"
    vbz = voz = None
    if None not in (rp, ra, ft) and (people is not None or rp == 0):
        vbz = rp * (people or 0) + ra * ft
        if ez is not None:
            voz = vbz / ez

    # Project-specific unit basis (e.g. fixtures or ft²), never infer it from OA.
    rate = units = exhaust = None
    if field(r, "exhaust_rate_cfm") or field(r, "exhaust_units"):
        rate = number(field(r, "exhaust_rate_cfm"), "exhaust_rate_cfm", errors)
        units = number(field(r, "exhaust_units"), "exhaust_units", errors)
        if None not in (rate, units):
            exhaust = rate * units
    elif needs_exhaust(name, oa_type, air):
        errors.append("check exhaust requirements")

    return dict(name=name, area_m2=area, area_ft2=ft, space_type=st, classified_by=how,
                lpd_w_ft2=lp, lpd_w_m2=lp * FT2_PER_M2 if lp is not None else None,
                allowance_w=allow, installed_w=inst, lighting_ok=ok, people=people,
                people_from=src, rp_cfm_p=rp, ra_cfm_ft2=ra, vbz_cfm=vbz, ez=ez,
                voz_cfm=voz, voz_l_s=voz * LS_PER_CFM if voz is not None else None,
                oa_type=oa_type, floor=field(r, "floor"), system=field(r, "system"),
                exhaust_rate_cfm=rate, exhaust_units=units, exhaust_cfm=exhaust,
                source_row=index, status="REVIEW" if errors else "OK", review=" | ".join(errors))


def sanity(row, r, a):
    """Plausibility checks on user input. Each hit marks the row REVIEW with the reason.
    A limit of 0 disables that check. Estimated (default density) people are not checked."""
    notes = []
    area, people = row["area_m2"], row["people"]
    if area and people and row["people_from"] == "given":
        density = people / area
        if a.max_density and density > a.max_density:
            notes.append(f"check: {density:.2f} people/m2 > {a.max_density}")
        if a.min_density and density < a.min_density:
            notes.append(f"check: {density:.3f} people/m2 < {a.min_density}")
    if a.max_lpd_ratio and row["installed_w"] and row["allowance_w"] and \
            row["installed_w"] > a.max_lpd_ratio * row["allowance_w"]:
        notes.append(f"check: installed > {a.max_lpd_ratio}x allowance")
    if a.max_area and area and area > a.max_area:
        notes.append(f"check: area {area:g} m2 > {a.max_area}, ft2 entered as m2?")
    model = field(r, "model_area_m2")
    try:
        model = float(model) if model else None
    except ValueError:
        model = None
    if a.area_diff and area and model and math.isfinite(model) and model > 0 \
            and abs(model - area) / area > a.area_diff:
        notes.append(f"check: model_area_m2 {model:g} differs from area_m2 by >{a.area_diff:.0%}")
    if notes:
        row["status"] = "REVIEW"
        row["review"] = " | ".join(filter(None, [row["review"], *notes]))


def summary(rows):
    total = {"name": "TOTAL"}
    for key in TOTALS:
        values = [r[key] for r in rows]
        total[key] = None if None in values else math.fsum(values)
    missing = any(r["review"] for r in rows)
    total["status"] = "INCOMPLETE" if missing else "OK"
    if missing:
        total["review"] = "Check REVIEW rows. Blank totals are unavailable."
    if not missing and None not in (total["installed_w"], total["allowance_w"]):
        total["lighting_ok"] = "YES" if total["installed_w"] <= total["allowance_w"] else "NO"
    return total


def csv_value(v):
    if isinstance(v, float):
        return round(v, 6)
    if isinstance(v, str) and v.startswith(("=", "+", "-", "@")):
        return "'" + v
    return v


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("rooms", type=Path)
    ap.add_argument("--lpd", type=Path, default=HERE / "tables/lpd_90_1.csv")
    ap.add_argument("--oa", type=Path, default=HERE / "tables/oa_62_1.csv")
    ap.add_argument("--ez", type=float, default=0.8)
    ap.add_argument("--out", type=Path, default=Path("lighting_oa_result.csv"))
    ap.add_argument("--strict", action="store_true", help="exit 1 after writing if review is required")
    ap.add_argument("--exclude", default=None,
                    help="regex of room names left out (balconies, porches). Default: DXF outdoor "
                         "names for .json input, none for CSV. Use '' to disable")
    ap.add_argument("--history", type=Path, default=None,
                    help="project CSV of manually confirmed room types, reused for matching names")
    ap.add_argument("--remember", action="store_true",
                    help="append rooms with a hand-typed space_type to --history")
    ap.add_argument("--standard", default="", help="label saved with remembered rooms, e.g. 90.1-2019/62.1-2016")
    ap.add_argument("--apply_review", type=Path, default=None,
                    help="earlier .xlsx result: save types confirmed in its Review Required sheet "
                         "to --history, then recalculate")
    ap.add_argument("--fixtures", type=Path, default=None,
                    help="fixtures_by_room.csv from dxf_fixtures.py: exhaust units come from the drawing "
                         "for rooms without typed exhaust inputs")
    ap.add_argument("--exhaust_fixtures", default="toilet,urinal",
                    help="fixture types counted as exhaust units (comma separated)")
    ap.add_argument("--exhaust_rate", type=float, default=None,
                    help="cfm per counted fixture, project-specific (e.g. 62.1 Table 6.5 basis)")
    g = ap.add_argument_group("plausibility checks (0 disables)")
    g.add_argument("--max_density", type=float, default=1.0, help="given people per m2, upper")
    g.add_argument("--min_density", type=float, default=0.02, help="given people per m2, lower (people>0)")
    g.add_argument("--max_lpd_ratio", type=float, default=3.0, help="installed / allowance")
    g.add_argument("--max_area", type=float, default=5000.0, help="m2 for a single room")
    g.add_argument("--area_diff", type=float, default=0.15, help="relative area_m2 vs model_area_m2 (DXF)")
    a = ap.parse_args()
    for key in ("max_density", "min_density", "max_lpd_ratio", "max_area", "area_diff"):
        v = getattr(a, key)
        if not math.isfinite(v) or v < 0:
            ap.error(f"--{key} must be finite and >= 0")
    if not math.isfinite(a.ez) or a.ez <= 0:
        ap.error("--ez must be finite and positive")
    if a.exhaust_rate is not None and (not math.isfinite(a.exhaust_rate) or a.exhaust_rate < 0):
        ap.error("--exhaust_rate must be finite and >= 0")
    if a.exhaust_rate is not None and a.fixtures is None:
        ap.error("--exhaust_rate needs --fixtures")
    if (a.remember or a.apply_review) and a.history is None:
        ap.error("--remember and --apply_review need --history FILE")
    if a.history is not None and a.history.resolve() in {p.resolve() for p in (a.rooms, a.lpd, a.oa, a.out)}:
        ap.error("--history must be a separate file")
    if a.apply_review and a.history.resolve() == a.apply_review.resolve():
        ap.error("Keep review workbook and history separate")
    if a.fixtures and a.fixtures.resolve() in {p.resolve() for p in (a.out, a.history) if p}:
        ap.error("Keep fixture data separate from output and history")
    if a.out.resolve() in {p.resolve() for p in (a.rooms, a.lpd, a.oa)}:
        ap.error("Choose a separate output file")
    if a.out.suffix.lower() not in (".csv", ".xlsx"):
        ap.error("--out must end in .csv or .xlsx")
    try:
        lpd = table(a.lpd, "keywords", "lpd_w_per_ft2")
        oa = table(a.oa, "rp_cfm_per_person", "ra_cfm_per_ft2", "default_people_per_1000ft2")
        is_json = a.rooms.suffix.lower() == ".json"
        if is_json:
            data = json.loads(a.rooms.read_text(encoding="utf-8-sig"))
            rooms = data.get("rooms") if isinstance(data, dict) else None
        else:
            rooms = read_csv(a.rooms, ("name", "area_m2"))
        if not isinstance(rooms, list) or not rooms or not all(isinstance(r, dict) for r in rooms):
            raise ValueError("Expected a non-empty room list")
        all_names = Counter(field(r, "name") for r in rooms)
        pattern = OUTDOOR if a.exclude is None and is_json else (a.exclude or "")
        try:
            skip = re.compile(pattern, re.I) if pattern else None
        except re.error as exc:
            raise ValueError(f"Invalid --exclude: {exc}")
        numbered = list(enumerate(rooms, 1 if is_json else 2))
        is_out = lambda r: bool(skip and skip.search(field(r, "name")))
        excluded = [(i, field(r, "name")) for i, r in numbered if is_out(r)]
        numbered = [(i, r) for i, r in numbered if not is_out(r)]
        if not numbered:
            raise ValueError("All rooms excluded. Check --exclude")
        rooms = [r for _, r in numbered]
        # Exhaust units from the drawing. Typed inputs always win; a room absent from the
        # fixture file has none drawn (the file covers the whole plan).
        sources = ["input" if field(r, "exhaust_rate_cfm") or field(r, "exhaust_units") else ""
                   for r in rooms]
        unmatched = []
        if a.fixtures:
            kinds = [k.strip() for k in a.exhaust_fixtures.split(",") if k.strip()]
            if not kinds:
                raise ValueError("--exhaust_fixtures is empty")
            fx = load_fixtures(a.fixtures, kinds)
            keys = {(field(r, "name"), str(i)) for i, r in numbered}
            usable = keys | {(n, "") for n, count in all_names.items() if count == 1}
            unmatched = [n for (n, idx), (c, _) in fx.items() if c and (n, idx) not in usable]
            for k, (i, r) in enumerate(numbered):
                if sources[k]:
                    continue
                name = field(r, "name")
                item = fx.get((name, str(i)))
                if item is None and all_names[name] == 1:
                    item = fx.get((name, ""))
                elif item is None and (name, "") in fx:
                    sources[k] = "ambiguous fixture room name"
                    continue
                count, desc = item or (0, "")
                if count:
                    r["exhaust_units"] = str(count)
                    if a.exhaust_rate is not None:
                        r["exhaust_rate_cfm"] = str(a.exhaust_rate)
                sources[k] = f"drawing: {desc}" if count else "drawing: none"
        history = load_history(a.history, a.standard)
        a.review_key = hashlib.sha256(json.dumps(
            [numbered, lpd, oa, a.standard, a.ez, sources], sort_keys=True).encode()).hexdigest()
        edits = read_review(a.apply_review, lpd, oa, a.review_key, numbered) if a.apply_review else {}
        rows = []
        for (i, r), src in zip(numbered, sources):
            # A workbook choice belongs to this source row, not all rooms with a similar name.
            effective = {**r, **edits.get(i, {})}
            if i in edits and not edits[i]["oa_type"]:
                effective["oa_type"] = field(r, "oa_type")
            row = calculate(effective, i, lpd, oa, a.ez, history)
            if i in edits:
                row["classified_by"] = "history: confirmed review row"
            if src == "drawing: none" and not needs_exhaust(
                    row["name"], row["oa_type"], oa.get(row["oa_type"], {})):
                row.update(exhaust_rate_cfm=0, exhaust_units=0, exhaust_cfm=0)
            rows.append(row)
        for row, r, src in zip(rows, rooms, sources):
            row["exhaust_from"] = src
            if src == "ambiguous fixture room name":
                row["status"] = "REVIEW"
                row["review"] = " | ".join(filter(None, [row["review"], src]))
            if src == "drawing: none" and row["exhaust_cfm"] is None:
                row["status"] = "REVIEW"
                row["review"] = " | ".join(filter(None, [row["review"], "no exhaust fixtures found in drawing"]))
            sanity(row, r, a)
        for key, inputs in (("installed_w", ("installed_w",)),
                            ("exhaust_cfm", ("exhaust_rate_cfm", "exhaust_units"))):
            if any(field(r, k) for r in rooms for k in inputs):
                for row in rows:
                    if row[key] is None:
                        row["status"] = "REVIEW"
                        row["review"] = (row["review"] + " | incomplete " + key).lstrip(" |")
        for row in rows:
            if any(isinstance(v, float) and not math.isfinite(v) for v in row.values()):
                raise ValueError(f"Numeric overflow at row {row['source_row']}")
        a.out.parent.mkdir(parents=True, exist_ok=True)
        if a.out.suffix.lower() == ".xlsx":
            from workbook import write_book
            a.review_lists = (list(lpd), list(oa))
            a.review_candidates = {row["source_row"]: "; ".join(candidates(row["name"], lpd))
                                   for row in rows if row["review"]}
            write_book(a, rows, FT2_PER_M2, LS_PER_CFM)
        else:
            with a.out.open("w", encoding="utf-8-sig", newline="") as f:
                w = csv.DictWriter(f, fieldnames=COLS)
                w.writeheader()
                for row in [*rows, summary(rows)]:
                    w.writerow({k: csv_value(v) for k, v in row.items()})
        repeated = Counter(history_key(x["name"]) for x in edits.values())
        safe = [x for x in edits.values() if repeated[history_key(x["name"])] == 1
                and all_names[x["name"]] == 1]
        applied = remember(a.history, safe, history, a.standard) if safe else 0
        saved = remember(a.history, rooms, history, a.standard) if a.remember else 0
    except (ValueError, OSError, csv.Error, ImportError) as exc:
        ap.error(str(exc))
    issues = [r for r in rows if r["review"]]
    print(f"{len(rows)} rooms, {len(issues)} require review -> {a.out}")
    for i, name in excluded:
        print(f"excluded {i} {name} (matches --exclude, not in totals)")
    used = sum(r["classified_by"].startswith("history") for r in rows)
    if a.history is not None:
        print(f"history: {used} rooms matched from {a.history}")
    if a.fixtures:
        drawn = sum(s.startswith("drawing: ") and s != "drawing: none" for s in sources)
        print(f"fixtures: exhaust units from drawing for {drawn} rooms ({a.exhaust_fixtures})")
        if drawn and a.exhaust_rate is None:
            print("  no --exhaust_rate: those rooms need exhaust_rate_cfm", file=sys.stderr)
        for n in unmatched:
            print(f"  WARNING: fixtures in {n!r} not matched to any input room", file=sys.stderr)
    if a.apply_review:
        print(f"review: {applied} confirmed rooms saved from {a.apply_review} -> {a.history}")
    if a.remember:
        print(f"remembered {saved} new or changed rooms -> {a.history}")
    for r in issues:
        print(f"{r['source_row']} {r['name']}: {r['review']}", file=sys.stderr)
    if (issues or unmatched) and a.strict:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
