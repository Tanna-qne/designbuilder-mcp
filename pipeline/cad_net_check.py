"""Cross-check centreline faces and net-area labels without changing source polygons."""
from collections import Counter, defaultdict
import re

from shapely import STRtree
from shapely.geometry import LineString, Polygon
from shapely.ops import polygonize_full, unary_union

AXIS = re.compile(r'(?:^|[-_ ])(?:CNTR|CENT(?:ER|RE)(?:LINE)?|CL)(?:$|[-_ ])|中[心軸线線]', re.I)
VIRTUAL = re.compile(r'(?:^|[-_ ])(?:VIRT(?:UAL)?|OPEN)(?:$|[-_ ])|虛擬|虚拟', re.I)
OPEN_SPACE = re.compile(r'\bcar[ -]?port\b|開放車棚|开放车棚', re.I)


def width_votes(axis, edges, tree):
    """Length of parallel wall-face evidence per nominal wall thickness (millimetres)."""
    votes = Counter()
    (x,y),(u,v) = axis.coords
    for i in tree.query(axis,predicate='dwithin',distance=.25):
        (a,b),(c,d) = edges[i].coords
        if x==u and a==c:
            x1,x2,y1,y2,half = y,v,b,d,abs(x-a)
        elif y==v and b==d:
            x1,x2,y1,y2,half = x,u,a,c,abs(y-b)
        else:
            continue
        length = min(max(x1,x2),max(y1,y2))-max(min(x1,x2),min(y1,y2))
        if length>.07 and .025<=half<=.25:
            votes[round(half*2000)] += length
    return votes


def confirm(rows, axes, edges):
    """All coordinates in metres. Fail closed on incomplete, conflicting or ambiguous data."""
    if len(rows)<3 or not axes or not edges or len({r[0] for r in rows})!=len(rows):
        return None
    cells,cuts,dangles,bad = polygonize_full(unary_union([line for _,line in axes]))
    if len(cells.geoms)!=len(rows) or any(not p.is_empty for p in (cuts,dangles,bad)):
        return None
    tree = STRtree(edges)
    by_layer = defaultdict(Counter)
    for layer,line in axes:
        if not VIRTUAL.search(layer):
            by_layer[layer].update(width_votes(line,edges,tree))
    if not by_layer:
        return None
    widths = {}
    for layer,votes in by_layer.items():
        if not votes:
            return None
        w, support = votes.most_common(1)[0]
        if support < 1 or support < .80*sum(votes.values()):
            return None
        widths[layer] = w
    solids = unary_union([line.buffer(widths[k]/2000,cap_style=2) for k,line in axes if k in widths])
    candidates = STRtree(cells.geoms)
    seen, checks = set(), []
    for handle, p, area in rows:
        if not p.is_valid or p.is_empty or p.interiors or not area>0:
            return None
        matches = [int(i) for i in candidates.query(p)
                   if p.symmetric_difference(cells.geoms[i]).area<.0001]
        if len(matches)!=1 or matches[0] in seen:
            return None
        seen.add(matches[0])
        net = p.difference(solids)
        if net.geom_type!='Polygon' or net.is_empty or abs(net.area-area)>.011:
            return None
        checks.append(dict(handle=handle,axis_m2=round(p.area,5),net_m2=round(net.area,5),
                           label_m2=area,delta_m2=round(net.area-area,5)))
    return dict(width_mm=widths,rooms=checks,
                physical=[list(l.coords) for k,l in axes if k in widths],
                virtual=[list(l.coords) for k,l in axes if k not in widths])


def inspect(doc, roles, rows, scale):
    """Guarded alternative for one floor with a drawing unit and explicit room measurements."""
    from shapely.affinity import scale as resize
    if not scale or len(rows)<3 or len({r[0] for r in rows})!=1:
        return None
    if not any(role=='wall' and AXIS.search(k) for k,role in roles.items()):
        return None
    reference = []
    for _,handle,p,names,areas in rows:
        if len(names)!=1 or len(areas)!=1 or areas[0][0]!='m2':
            return None
        reference.append((handle,resize(p,xfact=scale,yfact=scale,origin=(0,0)),areas[0][1]))
    axes, edges = [], []
    for e in doc.modelspace():
        key = e.dxf.layer
        if roles.get(key)!='wall':
            continue
        if AXIS.search(key):
            if e.dxftype()!='LINE':
                return None
            axes.append((key,LineString([(p.x*scale,p.y*scale) for p in (e.dxf.start,e.dxf.end)])))
        elif e.dxftype()=='LWPOLYLINE' and e.closed and not e.has_arc:
            face = Polygon([(x*scale,y*scale) for x,y in e.get_points('xy')])
            if not face.is_valid:
                return None
            pts = list(face.exterior.coords)
            edges.extend(LineString([a,b]) for a,b in zip(pts,pts[1:]) if a!=b)
    return confirm(reference,axes,edges)


def constrain_openings(proof, openings):
    """Preserve original directions for audit and remove those off the physical axes."""
    axes = unary_union([LineString(p) for p in proof['physical']]).buffer(.002)
    for item in openings:
        choices = item['choices']
        aligned = [ends for ends in choices if axes.covers(LineString(ends))]
        if len(aligned)!=len(choices):
            item['source_choices'] = choices
            item['choices'] = aligned
            if not aligned:
                item['status'] = '缺少實體牆中線支持'
            elif len(aligned)==1:
                item['evidence'] += '，實體牆中線唯一對應'