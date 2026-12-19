"""Count mapped inserts by insertion point. Never infer design quantities automatically."""
from collections import Counter
import json
from pathlib import Path
import re
import math

from shapely import STRtree
from shapely.geometry import Point

KINDS = ("desk", "chair", "table", "wc", "urinal", "rack", "light")


def rules(path):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    result = []
    for rule in data:
        kind = rule["kind"]
        watts = rule.get("watts")
        if kind not in KINDS or (watts is not None and
                (kind != "light" or not math.isfinite(watts) or watts <= 0)):
            raise ValueError(f"Bad mapping: {rule}")
        result.append((re.compile(rule["pattern"], re.I), kind, watts))
    return result


def assign(inserts, faces, rooms, scale):
    index = STRtree(faces)
    unmatched = []
    for item in inserts:
        pt = Point(item["x_m"] / scale, item["y_m"] / scale)
        ids = index.query(pt, predicate="within")
        if len(ids) == 1:
            rooms[ids[0]].setdefault("blocks", []).append(item)
        else:
            unmatched.append(item)
    for r in rooms:
        items = r.get("blocks", [])
        r["counts"] = dict(Counter(i["kind"] for i in items))
        lamps = [i["watts"] for i in items if i["kind"] == "light"]
        if lamps and None not in lamps:
            r["lamp_hint_w"] = round(sum(lamps), 4)
    return unmatched
