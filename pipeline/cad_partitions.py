"""Recover a missing partition only where original linework separates room labels."""
from collections import Counter, defaultdict

from shapely.geometry import LineString, Polygon
from shapely.ops import split

from cad_calibration import project


def strokes(lines):
    axes = [defaultdict(list), defaultdict(list)]
    for x, y, u, v, kind in lines:
        if kind not in ("wall", "other"):
            continue
        for axis, (a, b, c, d) in enumerate(((x, y, u, v), (y, x, v, u))):
            if abs(a-c) < .012 and abs(b-d) > .2:
                axes[axis][round((a+c)/2, 2)].append((min(b,d), max(b,d), kind))
    return axes


def coverage(intervals, start, end):
    pieces = sorted((max(start,a), min(end,b)) for a,b,_ in intervals if a < end and b > start)
    if not pieces or pieces[0][0]-start > .18:
        return 0
    length, pos = 0, start
    for a, b in pieces:
        if a-pos > 1.22:
            return 0
        length += max(0, b-max(a,pos))
        pos = max(pos,b)
    return length/(end-start) if end-pos <= .18 else 0


def divide(poly, labels, axes, log, depth=0):
    if len(labels) < 2 or depth >= 6 or any("OPEN" in t.upper().split() for _,t in labels):
        return [(poly, labels)]
    options = []
    for axis, groups in enumerate(axes):
        coords = [p.coords[0][axis] for p,_ in labels]
        marks = sorted(k for k in groups if min(coords)+.1 < k < max(coords)-.1)
        if len(marks) > 350:
            continue
        for i, k in enumerate(marks):
            for h in marks[i:]:
                if h-k > .34:
                    break
                if h != k and h-k < .065:
                    continue
                mid = (h+k)/2
                if any(k-.1 < t < h+.1 for t in coords):
                    continue
                def xy(v):
                    return (mid+offset,v) if axis == 0 else (v,mid+offset)
                # At a return wall the transverse span can jump by several metres.
                # Test just inside the notch, with the original line still required.
                offsets = [0.]
                if k == h and any(r[2]=="wall" for r in groups[k]):
                    offsets += [v[axis]-mid+delta for v in poly.exterior.coords
                                if abs(v[axis]-mid)<.015 for delta in (-.001,.001)]
                for offset in sorted(set(offsets)):
                    line = LineString([xy(poly.bounds[1-axis]-1), xy(poly.bounds[3-axis]+1)])
                    crossing = line.intersection(poly)
                    for span in getattr(crossing, "geoms", (crossing,)):
                        if span.geom_type != 'LineString' or span.length < 1.25:
                            continue
                        a, b = span.bounds[1-axis], span.bounds[3-axis]
                        if k == h:
                            score = coverage([r for r in groups[k] if r[2]=="wall"], a, b)
                            if score < .50 and offset == 0:
                                # Unclassified layers need a continuous edge, never a guessed door.
                                score = coverage(groups[k],a,b)
                                if score < .94:
                                    continue
                            if score < .50:
                                continue
                        else:
                            score = min(coverage(groups[j],a,b) for j in (h,k))
                            if score < .55:
                                continue
                        cutter = LineString([xy(a-.0001), xy(b+.0001)])
                        options.append((score + .2*(k!=h), cutter, span, k, h))
    for score, line, span, k, h in sorted(options, key=lambda r:-r[0]):
        pieces = list(split(poly,line).geoms)
        if len(pieces)!=2 or any(not p.is_valid or p.area<1.6 or p.buffer(-.46).is_empty
                                or p.area/p.envelope.area<.19 for p in pieces):
            continue
        children = [(p, [(pt,t) for pt,t in labels if p.contains(pt)]) for p in pieces]
        if (any(not hits for p,hits in children) or sum(len(g) for _,g in children)!=len(labels)
                or abs(sum(p.area for p in pieces)-poly.area)>1e-6):
            continue
        log.append(dict(segment=list(span.coords), thickness=round(h-k,3),
                        coverage=round(score-.2*(k!=h),3), labels=[t for _,t in labels]))
        return [r for p, hits in children for r in divide(p,hits,axes,log,depth+1)]
    return [(poly, labels)]


def refine(data, result, project_lines):
    points = [(project(result,x,y),t) for x,y,tag,t in data["labels"] if tag=="room"]
    for view in result["views"]:
        out, log = [], []
        view["cuts"] = log
        for room in view["rooms"]:
            if len(room["labels"])<2 or result["calibration"]["state"]=="reject":
                out.append(room)
                continue
            poly = Polygon(room["ring"], room["holes"])
            inside = [(p,t) for p,t in points if poly.contains(p)]
            if Counter(room["labels"]) != Counter(t for p,t in inside):
                out.append(room)
                continue
            axes = strokes(project_lines(data,result,poly.bounds))
            for p, hits in divide(poly,inside,axes,log):
                out.append(dict(ring=list(p.exterior.coords), holes=[list(i.coords) for i in p.interiors],
                                labels=[t for _,t in hits]))
        view["rooms"] = out
        view["single"] = sum(len(r["labels"])==1 for r in out)
