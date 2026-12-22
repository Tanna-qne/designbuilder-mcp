"""Review RGP-only additions against CDT and additional strokes in the source CAD."""
from math import atan2, degrees, dist, hypot

from shapely import STRtree
from shapely.geometry import LineString, Polygon

from cad_calibration import project


def _coverage(intervals):
    end = total = 0.
    for a,b in sorted(intervals):
        total += max(0., b-max(a,end))
        end = max(b,end)
    return total


def _swing(length, segments):
    """Seek a perpendicular leaf plus short chords sweeping around the same hinge."""
    if not .43 <= length <= 1.65:
        return False
    for origin,sign in ((-.015,1),(length+.015,-1)):
        for side in (-1,1):
            leaf = False
            angles = []
            radius = length+.03
            for a,b in segments:
                (x,y),(u,v) = [((i-origin)*sign,j*side) for i,j in (a,b)]
                if (abs(x-u)<.04 and max(abs(x),abs(u))<.11
                        and abs(min(y,v))<.11 and abs(max(y,v)-radius)<.14):
                    leaf = True
                if not .009 < dist(a,b) < min(.24,.32*radius):
                    continue
                if min(x,y,u,v)<-.04:
                    continue
                if max(abs(hypot(x,y)-radius),abs(hypot(u,v)-radius))>.075:
                    continue
                lo,hi = sorted((degrees(atan2(y,x)),degrees(atan2(v,u))))
                if hi-lo<=20:
                    angles.append((max(0.,lo),min(90.,hi)))
            if (leaf and len(angles)>=4 and _coverage(angles)>=47
                    and min(a for a,b in angles)<22 and max(b for a,b in angles)>65):
                return True
    return False


def span_evidence(coords, tree):
    """Explain a proposed closure, without creating an opening or inferring a passage."""
    gap = LineString(coords)
    length = gap.length
    if not .30 <= length <= 3.5:
        return 'unknown'
    x,y = coords[0]
    dx,dy = coords[-1][0]-x,coords[-1][1]-y
    if hypot(dx,dy)<.995*length:
        return 'unknown'
    dx,dy = dx/length,dy/length
    near = tree.query(gap,predicate='dwithin',distance=min(1.85,length+.21))
    segments,parallel = [],[]
    for i in near:
        a,b = [((u-x)*dx+(v-y)*dy,(v-y)*dx-(u-x)*dy)
               for u,v in tree.geometries[i].coords]
        segments.append((a,b))
        lo,hi = sorted((a[0],b[0]))
        if hi-lo<.15 or abs(a[1]-b[1])>.05*(hi-lo) or max(abs(a[1]),abs(b[1]))>.20:
            continue
        if lo<-.25 or hi>length+.25:
            continue
        if min(length,hi)-max(0,lo)>.12:
            parallel.append(((a[1]+b[1])/2,(max(0,lo),min(hi,length))))
    if _swing(length,segments):
        return 'segmented_swing'
    # Two distinct parallel bands must each cover most of the proposed gap.
    offsets = [offset for offset,_ in parallel
               if _coverage(span for h,span in parallel if abs(h-offset)<.012)>=.72*length]
    if offsets and max(offsets)-min(offsets)>.035:
        return 'parallel_strokes'
    return 'unknown'


def supplement(data, anchor, rgp):
    """Keep the anchor unchanged. Flag single-label, non-overlapping proposals."""
    if (anchor['scale'],anchor['angle'],anchor['method']) != (rgp['scale'],rgp['angle'],rgp['method']):
        raise ValueError('Mismatched comparison frames')
    if not rgp['named']:
        return dict(review_only=True,ready_3d=False,proposals=[])
    tree = STRtree([LineString([project(rgp,x,y),project(rgp,u,v)])
                    for x,y,u,v,kind,_ in data['lines'] if kind=='other'
                    and .008 < hypot(u-x,v-y)*rgp['scale'] < 4.1])

    def polygon(r):
        return Polygon(r['ring'],r['holes'])
    existing = [polygon(r) for r in anchor['rooms']]
    candidates = []
    for r in rgp['rooms']:
        if len(r['labels'])!=1:
            continue
        shape = polygon(r)
        if any(shape.intersection(p).area>1e-6 for p in existing):
            continue
        evidence = [span_evidence(coords,tree) for coords in r['unsupported_spans']]
        candidates.append(dict(**r,span_evidence=evidence,
                               backed=bool(evidence) and 'unknown' not in evidence
                               and not rgp['topology']['overlaps'] and not anchor['topology']['overlaps']))
    for i,r in enumerate(candidates):
        for s in candidates[:i]:
            if polygon(r).intersection(polygon(s)).area>1e-6:
                r['backed'] = s['backed'] = False
    return dict(review_only=True,ready_3d=False,proposals=candidates)
