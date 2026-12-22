"""Reproduce the local reference and LoRA smoke checks without model dependencies."""
import argparse
import hashlib
from itertools import combinations
import json
from pathlib import Path
import re
from zipfile import ZipFile


def references(archive):
    """Compare rectangular contact with declared interior links, deduped by SVG."""
    cases = []
    seen = set()
    with ZipFile(archive) as files:
        names = set(files.namelist())
        for graph in sorted(n for n in names if n.endswith("/graph.json")):
            prefix = graph[:-len("graph.json")]
            paths = [n for n in names if n.startswith(prefix) and n.endswith(".svg")
                     and "/" not in n[len(prefix):]]
            if len(paths) != 1 or prefix+"plan.json" not in names:
                continue
            digest = hashlib.sha256(files.read(paths[0])).hexdigest()
            if digest in seen:
                continue
            seen.add(digest)
            floors = json.loads(files.read(prefix+"plan.json"))
            if len(floors) != 1:
                raise ValueError("Expected one storey")
            rect = {}
            for room in floors[0]:
                x, y, w, h = (float(room[k]) for k in ("left","top","width","height"))
                if room["label"] in rect or min(w,h) <= 0:
                    raise ValueError("Invalid reference room")
                rect[room["label"]] = (x, y-h, x+w, y)
            contacts, overlaps = [], []
            for a,b in combinations(sorted(rect), 2):
                x,y,u,v = rect[a]
                X,Y,U,V = rect[b]
                dx,dy = min(u,U)-max(x,X),min(v,V)-max(y,Y)
                if min(dx,dy) > .011:
                    overlaps.append((a,b))
                elif abs(min(dx,dy)) <= .011 < max(dx,dy):
                    contacts.append((a,b))
            links = {tuple(sorted((t["source"],t["target"])))
                     for t in json.loads(files.read(graph))["links"]
                     if not t["details"]["external"]}
            cases.append(dict(case=prefix.rstrip("/").split("/")[-1], svg_hash=digest,
                              rectangles=rect, contacts=contacts, overlaps=overlaps,
                              links=sorted(links), orphan=sorted(links-set(contacts))))
    if not cases:
        raise ValueError("No SVG + plan + graph cases")
    return cases


def smoke(text):
    """Audit completed segments even when generation stops inside an object."""
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    rows = []
    decoder = json.JSONDecoder()
    for start in re.finditer(r'\{\s*"id"\s*:', text):
        try:
            item, _ = decoder.raw_decode(text, start.start())
        except ValueError:
            continue
        if "start" in item and "end" in item:
            rows.append(item)
    return dict(json_valid=data is not None, complete_segments=len(rows),
                zero_length=[row["id"] for row in rows if row["start"] == row["end"]])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("archive", type=Path)
    cli.add_argument("--prediction", type=Path)
    cli.add_argument("--save-local", type=Path)
    opts = cli.parse_args()
    cases = references(opts.archive)
    print("cases",len(cases),{k:sum(len(c[k]) for c in cases)
          for k in ("rectangles","contacts","links","overlaps","orphan")})
    if opts.prediction:
        print(smoke(opts.prediction.read_text("utf8")))
    if opts.save_local:
        opts.save_local.write_text(json.dumps(cases,indent=2),"utf8")