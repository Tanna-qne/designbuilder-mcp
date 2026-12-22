"""Compute room contacts separately from passage links. Units are metres."""
from shapely import STRtree
from shapely.geometry import Polygon, box
from shapely.geometry.polygon import orient


def sides(poly):
    """Axis, offset, interval, outward direction (interior on left)."""
    points = list(orient(poly,sign=1).exterior.coords)
    for (x,y),(u,v) in zip(points,points[1:]):
        if abs(y-v)<1e-6 and abs(u-x)>.02:
            yield 0,y,min(x,u),max(x,u),u<x
        elif abs(x-u)<1e-6 and abs(v-y)>.02:
            yield 1,x,min(y,v),max(y,v),v>y


def adjacent(polys, links=(), max_gap=.0, tolerance=1e-6, min_run=.02):
    """Report contacts, clear gaps and invalid links without moving or merging rooms.

    The optional coordinate tolerance is only for rounded reference data.
    Gap candidates never become confirmed contacts or inferred doors.
    """
    if tolerance<0 or max_gap<0 or min_run<=0:
        raise ValueError("Invalid distance")
    keys = list(polys)
    shapes = list(polys.values())
    if any(not isinstance(p,Polygon) or not p.is_valid or p.is_empty for p in shapes):
        raise ValueError("Invalid polygon")
    tree = STRtree(shapes)
    edges = [list(sides(p)) for p in shapes]
    contacts, gaps, conflicts, blocked = set(),set(),set(),set()
    for i,p in enumerate(shapes):
        for j in tree.query(p, predicate="dwithin", distance=max(max_gap,tolerance)):
            if i>=j:
                continue
            q = shapes[j]
            pair = tuple(sorted((keys[i],keys[j])))
            overlap = p.intersection(q)
            if overlap.area>1e-8 and not overlap.buffer(-tolerance/2).is_empty:
                conflicts.add(pair)
                continue
            if p.boundary.intersection(q.boundary).length>=min_run:
                contacts.add(pair)
                continue
            for axis,a,start,end,positive in edges[i]:
                for axis2,b,start2,end2,pos2 in edges[j]:
                    if axis!=axis2 or positive==pos2:
                        continue
                    lo,hi = max(start,start2),min(end,end2)
                    width = b-a if positive else a-b
                    if hi-lo<min_run or width < -tolerance or width>max(max_gap,tolerance):
                        continue
                    if abs(width)<=tolerance:
                        contacts.add(pair)
                        continue
                    strip = box(a,lo,b,hi) if axis else box(lo,a,hi,b)
                    # Intervening polygons or a return of the same concave room
                    # invalidate this candidate strip.
                    if any(strip.intersection(shapes[k]).area>1e-8 for k in tree.query(strip)):
                        blocked.add(pair)
                        continue
                    gaps.add(pair)
    declared = {tuple(sorted(pair)) for pair in links}
    return dict(contacts=sorted(contacts), potential=sorted(gaps-contacts),
                blocked=sorted(blocked-gaps-contacts), overlaps=sorted(conflicts),
                links=sorted(declared & contacts), orphan=sorted(declared-contacts))