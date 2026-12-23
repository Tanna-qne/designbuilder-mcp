"""Additional local evidence for access galleries, stairs and envelope review."""
from collections import defaultdict
from math import atan2, cos, sin, radians, degrees
import re

from shapely import STRtree
from shapely.geometry import LineString, Polygon, box
from shapely.ops import polygonize, unary_union

from cad_calibration import project
from cad_wall_faces import xy, combine


STAIR = re.compile(r'階段|楼梯|樓梯|踏步|(?:^|[-_ ])STAIRS?(?:$|[-_ ])', re.I)
COLUMN = re.compile(r'COLUMN|COL|柱|结构柱|构造柱', re.I)
RAIL = re.compile(r'栏杆|欄杆|扶手|(?:^|[-_ ])(?:HAND)?RAIL(?:ING)?(?:$|[-_ ])', re.I)


def additional_lines(model, bounds):
    """Keep evidence out of wall reconstruction, including unclassified layer 0."""
    x,y,u,v = bounds
    result = []
    for e in model:
        layer = e.dxf.layer
        if layer != '0' and not (STAIR.search(layer) or RAIL.search(layer)):
            continue
        if e.dxftype()=='LINE':
            pts = [e.dxf.start,e.dxf.end]
        elif e.dxftype()=='LWPOLYLINE' and not e.has_arc:
            pts = list(e.vertices_in_wcs())
            if e.closed and pts:
                pts.append(pts[0])
        else:
            continue
        for p,q in zip(pts,pts[1:]):
            if all(x<=z.x<=u and y<=z.y<=v for z in (p,q)):
                result.append([p.x,p.y,q.x,q.y,'reference',layer])
                if len(result)>10000:
                    return None
    return result

def source_lines(data, frame):
    layers = defaultdict(list)
    for x,y,u,v,role,layer in data['lines'] + (data.get('edge_evidence') or []):
        if role not in ('wall','reference') and not STAIR.search(layer):
            continue
        p,q = [tuple(round(z,3) for z in project(frame,a,b).coords[0])
               for a,b in ((x,y),(u,v))]
        if p==q:
            continue
        group = ('stairs' if STAIR.search(layer) else
                 'columns' if COLUMN.fullmatch(layer) else
                 'rail' if RAIL.search(layer) else
                 'unknown' if role=='reference' else 'walls')
        layers[group].append(LineString([p,q]))
    return layers


def column_rows(lines):
    """Use closed column symbols only. Never join column centres as wall lines."""
    posts = []
    for p in polygonize(lines):
        x,y,u,v = p.bounds
        if (.15<=u-x<=1.5 and .15<=v-y<=1.5 and p.area>=.92*(u-x)*(v-y)
                and max(u-x,v-y)<=2.5*min(u-x,v-y)):
            posts.append(p)
    posts.sort(key=lambda p:p.bounds)
    rows = []
    for axis in (0,1):
        groups = defaultdict(list)
        for i,p in enumerate(posts):
            a,b = p.centroid.coords[0]
            w,h = p.bounds[2]-p.bounds[0],p.bounds[3]-p.bounds[1]
            groups[round((b,a)[axis],2),round(w,2),round(h,2)].append(((a,b)[axis],i))
        for pts in groups.values():
            chain = []
            for t,i in sorted(pts):
                if chain and not 1.2<=t-chain[-1][0]<=12:
                    if len(chain)>=3:
                        rows.append(dict(axis=axis,posts=[v for _,v in chain]))
                    chain=[]
                chain.append((t,i))
            if len(chain)>=3:
                rows.append(dict(axis=axis,posts=[v for _,v in chain]))
    return posts,rows


def stair_flights(lines, tagged=False):
    """Evaluate each line in its own frame so stairs may rotate relative to walls."""
    tree = STRtree(lines)
    flights = []
    used = set()
    for i,line in enumerate(lines):
        if i in used or not .65<=line.length<=4:
            continue
        (x,y),(u,v) = line.coords
        theta = atan2(v-y,u-x)
        c,s = cos(theta),sin(theta)
        nearby = tree.query(line,predicate='dwithin',distance=7.)
        if len(nearby)>1500:
            continue
        steps = {}
        for j in nearby:
            other = lines[j]
            if abs(other.length-line.length)>.05:
                continue
            (a,b),(d,e) = other.coords
            if abs(c*(e-b)-s*(d-a))>.025:
                continue
            dx,dy = (a+d-x-u)/2,(b+e-y-v)/2
            if abs(c*dx+s*dy)>.35:
                continue
            steps[round(c*dy-s*dx,3)] = int(j)
        chain = []
        for z,j in sorted(steps.items()):
            if chain and (not .14<=z-chain[-1][0]<=.39 or
                          len(chain)>1 and abs(z-2*chain[-1][0]+chain[-2][0])>.025):
                if any(idx==i for _,idx in chain):
                    break
                chain=[]
            chain.append((z,j))
        if len(chain)<(4 if tagged else 6) or any(idx in used for _,idx in chain):
            continue
        marks=[list(lines[idx].coords) for _,idx in chain]
        used.update(idx for _,idx in chain)
        pitch = round((chain[-1][0]-chain[0][0])/(len(chain)-1),3)
        flights.append(dict(treads=marks,pitch_m=pitch,dense_marks=pitch<.20,
                            angle_deg=round(degrees(theta)%180,2),tagged=tagged,
                            evidence='stair_layer' if tagged else 'repetition_only'))
    # Similar runs aligned side by side increase confidence on ambiguous wall layers.
    for i,f in enumerate(flights):
        if tagged:
            continue
        a=LineString(f['treads'][0])
        for g in flights[:i]:
            if abs(g['pitch_m']-f['pitch_m'])>.025 or abs((g['angle_deg']-f['angle_deg']+90)%180-90)>1:
                continue
            b=LineString(g['treads'][0])
            parallel = radians(f['angle_deg'])
            dx,dy = a.centroid.x-b.centroid.x,a.centroid.y-b.centroid.y
            if (abs(a.length-b.length)<.2 and
                    abs(abs(dx*cos(parallel)+dy*sin(parallel))-a.length)<.55 and
                    abs(dy*cos(parallel)-dx*sin(parallel))<1.0):
                f['evidence']=g['evidence']='paired_flights'
    return flights

def covered(edge, index, tolerance=.025):
    ids = index.query(edge,predicate='dwithin',distance=tolerance)
    if not len(ids):
        return 0.
    nearby = unary_union([index.geometries[i] for i in ids])
    return edge.intersection(nearby.buffer(tolerance)).length/edge.length


def galleries(groups, posts, rows, layers, support, rooms, indoor):
    """A one-sided door row needs a clear path and a separate, parallel post row."""
    result = []
    obstacles = STRtree(support + [Polygon(r['ring'],r.get('holes',[])) for r in rooms]
                        + [Polygon(r['ring']) for r in indoor])
    backing = STRtree(support)
    walls = STRtree(layers['walls'])
    outer = STRtree(layers['rail']+layers['unknown'])
    for (axis,h,sign),entries in sorted(groups.items()):
        if len(entries)<3:
            continue
        for row in rows:
            if row['axis']!=axis:
                continue
            pi = row['posts']
            boxes = [posts[i].bounds for i in pi]
            k = min(b[1-axis] for b in boxes) if sign>0 else max(b[3-axis] for b in boxes)
            if not 1.1 <= (k-h)*sign <= 4.5:
                continue
            lo,hi = boxes[0][axis],boxes[-1][axis+2]
            selected = sorted(e for e in entries if lo<=e[0]<=hi)
            if len(selected)<3:
                continue
            a,b = selected[0][0]-.6,selected[-1][0]+.6
            ids = sorted({e[1] for e in selected})
            if len(ids)<3 or b-a<2*abs(h-k):
                continue
            active = [i for i in pi if a-1.5<=posts[i].centroid.coords[0][axis]<=b+1.5]
            if len(active)<3:
                continue
            inner = LineString([xy(axis,h,t) for t in (a,b)])
            outside = LineString([xy(axis,k,t) for t in (a,b)])
            band = box(*xy(axis,h,a),*xy(axis,k,b))
            if len(obstacles.query(band.buffer(-.04),predicate='intersects')):
                continue
            if covered(inner,backing)<.95 or covered(outside,walls,.08)>.25:
                continue
            coverage = covered(outside,outer,.08)
            # Reference-layer lines can be slab edges or annotation. They never
            # establish enclosure or accessibility on their own.
            if coverage<.65:
                continue
            result.append(dict(rooms=ids,posts=active,ring=list(band.exterior.coords),
                               entries=[dict(room=i,span=p) for _,i,p in selected],
                               width_m=round(abs(k-h),3),length_m=round(b-a,3),
                               outer_stroke_fraction=round(coverage,3),outer_edge=list(outside.coords),
                               open_ends=True,verified=False))
    return result

def facade_backing(outline, walls, flights):
    """Require a source wall stroke on the loop and a parallel inner face.
    Preserve unsupported parts, including openings, as unresolved.
    """
    if not outline['parts']:
        return []
    blocked = {tuple(sorted(s)) for f in flights for s in f['treads']}
    lines = [l for l in walls if tuple(sorted(l.coords)) not in blocked]
    axes = [defaultdict(list),defaultdict(list)]
    for line in lines:
        a,b = line.coords
        axis = int(abs(b[1]-a[1])>abs(b[0]-a[0]))
        if abs(a[1-axis]-b[1-axis])>.01:
            continue
        axes[axis][a[1-axis]].append(tuple(sorted([a[axis],b[axis]])))
    supported = []
    for part in outline['parts']:
        p = Polygon(part['ring'],part['holes'])
        for a,b in zip(part['ring'],part['ring'][1:]):
            axis = int(abs(b[1]-a[1])>abs(b[0]-a[0]))
            h = a[1-axis]
            if abs(h-b[1-axis])>.005:
                continue
            start,end = sorted([a[axis],b[axis]])
            if end-start<.3:
                continue
            spans = []
            # A real edge must have direct source coverage on both faces.
            for lo,hi in axes[axis].get(h,[]):
                if min(end,hi)-max(start,lo)<.30:
                    continue
                for k,parallel in axes[axis].items():
                    if not .07<=abs(k-h)<=.46:
                        continue
                    for u,v in parallel:
                        left,right = max(start,lo,u),min(end,hi,v)
                        if right-left<.3:
                            continue
                        check = LineString([xy(axis,k,t) for t in (left,right)])
                        if p.covers(check):
                            spans.append((left,right))
            supported.extend([[xy(axis,h,t) for t in span] for span in combine(spans,0.)])
    return supported


def evaluate(data, frame, groups, support, rooms, indoor, outline):
    layers = source_lines(data,frame)
    posts,rows = column_rows(layers['columns'])
    flights = stair_flights(layers['stairs'],True) + stair_flights(layers['walls'])
    access = galleries(groups,posts,rows,layers,support,rooms,indoor)
    return dict(review_only=True,reference_limit=data.get('edge_evidence',[]) is None,
                posts=[list(p.exterior.coords) for p in posts],column_rows=rows,
                stair_groups=flights,access_candidates=access,
                wall_pairs=facade_backing(outline,layers['walls'],flights))
