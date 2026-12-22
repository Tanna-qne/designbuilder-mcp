"""Experimental wall reconstruction for review of otherwise rejected drawings.

All tolerances below are in candidate metres. No output here authorizes a scale.
"""
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
import re

from shapely import STRtree
from shapely.geometry import LineString, Polygon
from shapely.ops import polygonize_full, unary_union

import cad_rescue
from cad_calibration import project


def combine(runs, tolerance=.01):
    merged = []
    for a, b in sorted(runs):
        if merged and a <= merged[-1][1]+tolerance:
            merged[-1] = (merged[-1][0],max(merged[-1][1],b))
        else:
            merged.append((a,b))
    return merged


def axes(data, scale):
    """Filter by discipline before choosing a dominant direction."""
    wall = [row for row in data["lines"] if row[4]=="wall"]
    other = [r for r in data["lines"] if r[4]=="other" and not re.search(
        r"MOEBEL|TECHNIK|ELEKTRO|FEUERWEHR|FLUCHT|RETTUNGSWEG|MOJI|WAKU|TEXT|SYMB|ANNO",r[5],re.I)]
    labelled = len(wall) >= 8
    theta, groups = cad_rescue.axes(dict(lines=wall if labelled else wall+other))
    runs = {}
    for axis, group in enumerate(groups):
        levels = defaultdict(list)
        for h,a,b,_ in group:
            if .08 <= (b-a)*scale <= 180:
                levels[round(h*scale,3)].append((round(a*scale,3),round(b*scale,3)))
        for h, spans in levels.items():
            runs[axis,h] = combine(spans)
    return theta, labelled, runs


def centerlines(runs):
    """Score typical widths, then pair parallel runs with majority overlap."""
    candidates, votes = [], Counter()
    for axis in (0,1):
        offsets = sorted(h for d,h in runs if d==axis)
        for h in offsets:
            i,j = bisect_left(offsets,h+.0599),bisect_right(offsets,h+.421)
            if j-i > 120:
                continue
            for k in offsets[i:j]:
                width = round(k-h,3)
                first, second = runs[axis,h], runs[axis,k]
                m=n=0
                while m<len(first) and n<len(second):
                    a,b = first[m]
                    c,d = second[n]
                    lo, hi = max(a,c),min(b,d)
                    length = hi-lo
                    if length > max(.5, 3*width, .5*min(b-a,d-c)):
                        votes[round(width,2)] += min(length,8)
                        candidates.append((axis,round((h+k)/2,4),lo,hi,width))
                        if len(candidates)>40000:
                            return {},[]
                    m += b<=d
                    n += d<=b
    modes = [w for w,weight in votes.most_common(5) if weight>=2]
    out = defaultdict(list)
    for axis,h,a,b,w in candidates:
        if any(abs(w-t)<=.012 for t in modes):
            out[axis,h].append((a,b,w))
    return dict(out),modes


def extend(segments):
    """Extend only to a perpendicular segment within one local wall width."""
    out = defaultdict(list)
    offsets = [sorted(k for i,k in segments if i==axis) for axis in (0,1)]
    for (axis,h), pieces in segments.items():
        cross = offsets[1-axis]
        for a,b,w in pieces:
            start, end = a,b
            for p,sign in [(a,-1),(b,1)]:
                i,j = bisect_left(cross,p-w-1e-6),bisect_right(cross,p+w+1e-6)
                ranked = sorted(cross[i:j],key=lambda k:(abs(k-p),k))
                for k in ranked:
                    if (k-p)*sign < -1e-6:
                        continue
                    if any(lo-v-1e-6<=h<=hi+v+1e-6 for lo,hi,v in segments[1-axis,k]):
                        if sign<0:
                            start=k
                        else:
                            end=k
                        break
            out[axis,h].append((start,end))
    return {key:combine(rows) for key,rows in out.items()}


def xy(axis,h,t):
    return (h,t) if axis else (t,h)


def bridge(runs, openings, dedicated):
    """Infer only local closures. A closure is never promoted to a door."""
    tree = STRtree(openings)
    gaps = []
    for (axis,h),parts in runs.items():
        for (a,b),(c,d) in zip(parts, parts[1:]):
            if .55<=c-b<=1.42 and min(b-a,d-c)>=.35:
                gaps.append((axis,h,b,c))
    common = Counter(round(c-b,2) for _,_,b,c in gaps)
    out = {k:list(v) for k,v in runs.items()}
    closures = []
    for axis,h,b,c in gaps:
        line = LineString([xy(axis,h,b),xy(axis,h,c)])
        direct = len(tree.query(line,predicate="dwithin",distance=.18))>0
        if direct or (dedicated and common[round(c-b,2)]>=3 and .75<=c-b<=1.2):
            out[axis,h].append((b,c))
            closures.append((line, "symbol" if direct else "repeated_gap"))
    return {k:combine(v) for k,v in out.items()},closures


def faces(runs):
    lines = [LineString([xy(axis,h,a),xy(axis,h,b)])
             for (axis,h),pieces in runs.items() for a,b in pieces if a<b]
    if not lines or len(lines)>30000:
        return [],0
    shapes,cuts,dangles,invalid = polygonize_full(unary_union(lines))
    polygons = [p for p in shapes.geoms if p.is_valid and 1.6<=p.area<=3000
                and p.area>=p.envelope.area*.19 and not p.buffer(-.46).is_empty]
    return polygons,len(dangles.geoms)



def hypotheses(data, scale):
    """Test two wall representations independently in the same frame."""
    angle, dedicated, runs = axes(data, scale)
    info = dict(angle=angle, scale=scale, dedicated=dedicated, scale_unconfirmed=True)
    labels = [(project(info,x,y),t) for x,y,g,t in data["labels"] if g=="room"]
    names = STRtree([p for p,_ in labels])
    openings = [project(info,x,y) for x,y,r in data["arcs"] if .55<=r*scale<=1.35]
    openings.extend(project(info,x,y) for x,y,u,v,_,layer in data["lines"]
                    if re.search("建具|door",layer,re.I))
    symbols = STRtree(openings)
    centers,modes = centerlines(runs)
    edges = {k:[(x,y,.1) for x,y in spans] for k,spans in runs.items()}
    for method,raw in (("center",centers),("edge",edges)):
        network,closures = bridge(extend(raw),openings,dedicated)
        polygons,dangles = faces(network)
        rejected = Counter()
        rooms = []
        used = set()
        for poly in polygons:
            ids = sorted(map(int,names.query(poly,predicate="contains")))
            symbol = len(symbols.query(poly.exterior,predicate="dwithin",distance=.22))>0
            if not ids and not (dedicated and symbol):
                rejected["weak_evidence"] += 1
                continue
            if not dedicated and not symbol:
                rejected["generic_without_opening"] += 1
                continue
            used.update(ids)
            rooms.append(dict(id=len(rooms)+1,ring=list(poly.exterior.coords),
                              holes=[list(h.coords) for h in poly.interiors],
                              labels=[labels[i][1] for i in ids],opening_hint=symbol,
                              area=round(poly.area,3)))
        yield dict(**info,method=method,widths=modes,dangles=dangles,
                   closures=dict(Counter(reason for _,reason in closures)),faces=len(polygons),
                   rejected=dict(rejected),rooms=rooms,
                   named=sum(len(r["labels"])==1 for r in rooms),
                   conflicts=sum(len(r["labels"])>1 for r in rooms),
                   unassigned=[t for i,(_,t) in enumerate(labels) if i not in used])

def reconstruct(data, trials=None):
    """Keep one representation for inspection. Never confirm units from face counts."""
    from cad_room_topology import adjacent
    if trials is None:
        scales = [data["scale"]] if data["scale"] else [.001,.01,.0254,.3048,1.]
        trials = [h for scale in scales for h in hypotheses(data,scale)]

    def rank(h):
        return (h["named"],sum(bool(r["labels"]) for r in h["rooms"]),
                len(h["rooms"]),h["method"]=="center")

    chosen = max(trials,key=rank)
    rooms = chosen["rooms"]
    polys = {r["id"]:Polygon(r["ring"],r["holes"]) for r in rooms}
    topology = adjacent(polys,max_gap=.42)
    status = "review" if rooms else "insufficient"
    if data.get("incomplete"):
        status = "incomplete"
    elif topology["overlaps"] or chosen["conflicts"]:
        status = "conflict"
    return dict(**chosen,status=status,ready_3d=False,topology=topology,
                incomplete=data.get("incomplete",{}),notes=data.get("notes",[]),
                alternatives=[{k:h[k] for k in ("method","scale","faces","named","conflicts")}
                              for h in trials])


def export_review(data, result, output):
    import json
    output.mkdir(parents=True,exist_ok=False)
    (output/"review.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),"utf8")
    if result["rooms"] and result["status"]!="incomplete":
        bounds = unary_union([Polygon(r["ring"]) for r in result["rooms"]]).bounds
        cad_rescue.export_view(output/"overlay",data,result,dict(bounds=bounds,rooms=result["rooms"]))


if __name__ == "__main__":
    import argparse
    from pathlib import Path
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source",type=Path)
    cli.add_argument("output",type=Path)
    args = cli.parse_args()
    source = cad_rescue.extract(args.source,allow_incomplete=True)
    result = reconstruct(source)
    export_review(source,result,args.output)
    print(result["status"],len(result["rooms"]),"review only")
