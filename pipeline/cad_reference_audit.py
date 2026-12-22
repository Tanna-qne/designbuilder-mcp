"""Reproduce the local reference and LoRA smoke checks without model dependencies."""
import argparse
import math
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
    """Read the top-level walls array. Recover only its complete prefix on EOF."""
    raw = text.strip()
    fenced = re.fullmatch(r"\x60{3}(?:json)?\s*(.*?)\s*\x60{3}",raw,re.S|re.I)
    body = fenced[1] if fenced else raw
    decoder = json.JSONDecoder()
    valid, truncated, rows = False,False,[]
    try:
        obj = json.loads(body)
        valid = True
        if isinstance(obj,dict) and isinstance(obj.get("walls"),list):
            rows = obj["walls"]
    except ValueError:
        # Parse keys and values, skipping escaped strings and nested metadata.
        def space(i):
            while i<len(body) and body[i].isspace():
                i+=1
            return i
        i=1
        try:
            while body.startswith("{"):
                key,i=decoder.raw_decode(body,space(i))
                i=space(i)
                if not isinstance(key,str) or not body.startswith(":",i):
                    break
                i=space(i+1)
                if key=="walls" and body.startswith("[",i):
                    i=space(i+1)
                    while i<len(body) and body[i]!="]":
                        try:
                            row,i=decoder.raw_decode(body,i)
                        except ValueError:
                            truncated=body[i]=="{"
                            break
                        rows.append(row)
                        i=space(i)
                        if not body.startswith(",",i):
                            break
                        i=space(i+1)
                    break
                _,i=decoder.raw_decode(body,i)
                i=space(i)
                if not body.startswith(",",i):
                    break
                i+=1
        except ValueError:
            pass
    segments = [r for r in rows if isinstance(r,dict) and "id" in r
                and all(isinstance(r.get(k),list) and len(r[k])==2
                        and all(type(n) in (int,float) and math.isfinite(n) for n in r[k])
                        for k in ("start","end"))]
    return dict(json_valid=valid and fenced is None, fenced=bool(fenced), parsed=valid,
                complete_segments=len(segments), truncated_segment=truncated,
                zero_length=[r["id"] for r in segments if r["start"]==r["end"]])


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