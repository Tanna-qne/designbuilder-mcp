"""Offline spatial checks on candidate geometry. Never certify scale or building extents."""
from collections import defaultdict
from math import cos, sin, isfinite
import re

from shapely import STRtree
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import polygonize_full, unary_union

import cad_room_graph as graph
import cad_wall_faces as wf
import cad_edge_review as edge


def mixed_name(layer):
    """Limit automatic rescue to contradictory names. Never admit a pure DIM layer."""
    return (bool(re.search(r'墙|牆|壁|(?:^|[-_ ])WALLS?(?:$|[-_ ])', layer, re.I))
            and bool(re.search(r'尺寸|寸法|(?:^|[-_ ])DIM(?:ENSION)?S?(?:$|[-_ ])', layer, re.I))
            and not re.search(r'家具|填充|文字|轴网|圖框|图框|HATCH|FURN|GRID|TEXT|ANNO', layer, re.I))


def repetitive_runs(runs):
    """Find stair-like combs. Flag them without deleting possible real partitions."""
    groups = defaultdict(list)
    for (axis,h), spans in runs.items():
        for a,b in spans:
            if .65<=b-a<=4:
                groups[axis,round(a,1),round(b,1)].append((h,a,b))
    flagged = []
    for (axis,_,_),rows in groups.items():
        chain = []
        for h,a,b in sorted(rows):
            if chain and (not .14<=h-chain[-1][0]<=.4 or
                          len(chain)>1 and abs(h-2*chain[-1][0]+chain[-2][0])>.025):
                if len(chain)>=6:
                    flagged.extend((axis,*row) for row in chain)
                chain = []
            chain.append((h,a,b))
        if len(chain)>=6:
            flagged.extend((axis,*row) for row in chain)
    return [[wf.xy(axis,h,t) for t in (a,b)] for axis,h,a,b in flagged]


def paired_strokes(rows, scale):
    """Vote for repeated wall widths, keep paired strokes and short end returns."""
    if not isfinite(scale) or scale <= 0:
        raise ValueError('Invalid candidate scale')
    if len(rows) < 8 or len(rows) > 5000:
        return [], []
    angle, _, runs = wf.axes(dict(lines=rows), scale)
    centers, widths = wf.centerlines(runs)
    if not centers:
        return [], []
    evidence = []
    for (axis, h), spans in centers.items():
        for a, b, w in spans:
            for edge in (h-w/2, h+w/2):
                evidence.append(LineString([wf.xy(axis, edge, t) for t in (a, b)]))
    tree = STRtree(evidence)
    c, s = cos(angle)*scale, sin(angle)*scale
    def xy(x, y):
        return (x*c+y*s, y*c-x*s)
    lines = [LineString([xy(x,y), xy(u,v)]) for x,y,u,v,*_ in rows]
    keep = set()
    for i, line in enumerate(lines):
        if line.length < .12:
            continue
        near = tree.query(line, predicate='dwithin', distance=.012)
        if len(near):
            support = unary_union([evidence[j] for j in near]).buffer(.012)
            if support.intersection(line).length >= .45*line.length:
                keep.add(i)
    # Follow connected corners and jamb returns. Isolated dimension ticks stay out.
    all_lines = STRtree(lines)
    links = []
    for i, line in enumerate(lines):
        links.append([set(map(int, all_lines.query(Point(p), predicate='dwithin',
                                                  distance=.015))) - {i}
                      for p in line.coords])
    for _ in range(4):
        add = {i for i, (a,b) in enumerate(links) if i not in keep and a and b
               and ((a & keep and b & keep) or
                    (lines[i].length <= .46 and (a | b) & keep))}
        if not add:
            break
        keep.update(add)
    return [rows[i] for i in sorted(keep)], widths

def strokes(runs):
    return [LineString([wf.xy(axis,h,t) for t in (a,b)])
            for (axis,h), spans in runs.items() for a,b in spans]


def door_cuts(data, meta, runs):
    """Match a drawn leaf to the jamb of a collinear gap. Windows are not doors."""
    scale = meta['scale']
    leaves = []
    for x,y,u,v,kind,layer in data['lines']:
        if kind != 'other' or not re.search(r'door|门|門',layer,re.I) or re.search(r'窗|window',layer,re.I):
            continue
        leaf = LineString([graph.project(meta,x,y), graph.project(meta,u,v)])
        if .45 <= leaf.length <= 1.65:
            leaves.append(leaf)
    tree = STRtree(leaves)
    hinges = [(graph.project(meta,x,y),r*scale) for x,y,r in data['arcs']
              if .45 <= r*scale <= 1.65]
    pins = STRtree([pt for pt,_ in hinges])
    doors = []
    for (axis,h), spans in runs.items():
        for (_,a),(b,_) in zip(spans,spans[1:]):
            width = b-a
            if not .55 <= width <= 1.65:
                continue
            gap = LineString([wf.xy(axis,h,t) for t in (a,b)])
            ends = gap.boundary
            match = any(abs(hinges[i][1]-width) < .12
                        for i in pins.query(ends,predicate='dwithin',distance=.18))
            for i in tree.query(ends,predicate='dwithin',distance=.19):
                leaf = leaves[i]
                p,q = leaf.coords
                if (abs(leaf.length-width)<.12 and abs(p[1-axis]-q[1-axis])>.45*leaf.length
                        and leaf.boundary.distance(ends)<.19):
                    match = True
                    break
            if match:
                doors.append(gap)
    return doors


def paired_leaves(data, meta, runs):
    """Only bridge a double door if opposite jambs carry matching drawn leaves."""
    leaves = []
    for x,y,u,v,kind,tag in data['lines']:
        if kind == 'other' and tag == 'door':
            leaf = LineString([graph.project(meta,x,y),graph.project(meta,u,v)])
            if .42 <= leaf.length <= 1.25:
                leaves.append(leaf)
    tree = STRtree(leaves)
    cuts = []
    for (axis,h), spans in runs.items():
        for (_,a),(b,_) in zip(spans,spans[1:]):
            if not .95 <= b-a <= 2.5:
                continue
            gap = LineString([wf.xy(axis,h,t) for t in (a,b)])
            def at_jamb(point):
                for i in tree.query(point,predicate='dwithin',distance=.18):
                    leaf = leaves[i]
                    p,q = sorted(leaf.coords,key=lambda t: abs(t[1-axis]-h))
                    if (abs(p[axis]-q[axis]) <= .02 and Point(p).distance(point) <= .18
                            and abs(p[axis]-point.coords[0][axis]) < .06):
                        yield p[1-axis],q[1-axis]-p[1-axis]
            first,last = gap.boundary.geoms
            left,right = list(at_jamb(first)),list(at_jamb(last))
            if not (1 <= len(left) <= 4 and 1 <= len(right) <= 4):
                continue
            if any(abs(p-q)<.03 and u*v>0 and abs(u-v)<.05 and
                   abs(abs(u+v)-(b-a))<.08 for p,u in left for q,v in right):
                cuts.append(gap)
    return cuts


def recover_faces(rooms, retained, labels, support, doors, paired):
    """Supplement the RGP result with disjoint faces, without moving its edges."""
    keep = [Polygon(r['ring'],r.get('holes',[])) for r in rooms if r['id'] in retained]
    if not labels or not support or not doors and not paired:
        return []
    used = STRtree(keep)
    names = STRtree([p for p,_ in labels])
    openings = doors + paired
    gates = STRtree(openings)
    faces = polygonize_full(unary_union(support+paired))[0]
    added = []
    for face in faces.geoms:
        if (not face.is_valid or face.interiors or not 2 <= face.area <= 500
                or face.area < .80*face.envelope.area):
            continue
        ids = names.query(face,predicate='covers')
        if len(ids)!=1 or not face.contains(labels[ids[0]][0]):
            continue
        if any(face.intersection(keep[j]).area>1e-6 for j in used.query(face)):
            continue
        links = [int(i) for i in gates.query(face.boundary,predicate='intersects')
                 if face.boundary.intersection(openings[i]).length >= .9*openings[i].length]
        if not links:
            continue
        p,name = labels[ids[0]]
        added.append(dict(ring=list(face.exterior.coords),area=round(face.area,4),
                          labels=[name],label_xy=list(p.coords[0]),review_only=True,
                          evidence='paired_leaf' if any(i>=len(doors) for i in links)
                          else 'supported_face',door_edges=[list(openings[i].coords) for i in links]))
    return added


def screen(rooms, support):
    """Quarantine unsupported cuts, including those separating adjacent faces."""
    held = []
    tree = STRtree(support)
    for r in rooms:
        p = Polygon(r['ring'], r.get('holes',[]))
        near = tree.query(p.boundary,predicate='dwithin',distance=.025)
        backed = unary_union([support[i] for i in near]).buffer(.025)
        missing = p.boundary.difference(backed)
        if missing.length > .30:
            held.append(dict(room=r['id'], missing_m=round(missing.length,3),
                             spans=[list(s.coords) for s in getattr(missing,'geoms',[missing])
                                    if s.geom_type=='LineString' and not s.is_empty]))
    return held

def suspect_splits(rooms, held):
    """Report shared unsupported seams separately from missing exterior strokes."""
    shapes = [Polygon(r['ring'], r.get('holes',[])) for r in rooms]
    tree = STRtree(shapes)
    by_id = {r['room']:r for r in held}
    pairs = []
    for i,r in enumerate(rooms):
        if r['id'] not in by_id:
            continue
        spans = by_id[r['id']]['spans']
        missing = unary_union([LineString(s) for s in spans])
        for j in tree.query(missing,predicate='intersects'):
            other = rooms[j]['id']
            if j<=i or other not in by_id:
                continue
            seam = missing.intersection(shapes[j].boundary)
            if seam.length > .3:
                pairs.append(dict(rooms=[r['id'],other],length_m=round(seam.length,3)))
    return sorted(pairs,key=lambda p:p['rooms'])


def bounded(data, meta, raw, network):
    doors = door_cuts(data, meta, raw)
    support = strokes(network) + doors
    polys, cuts, dangles, invalid = polygonize_full(unary_union(support))
    faces = [p for p in polys.geoms if p.area > 0 and p.is_valid]
    return doors, support, faces, dict(cuts=len(cuts.geoms),dangles=len(dangles.geoms),
                                       invalid=len(invalid.geoms))

def door_rows(rooms, doors, support):
    """Pair inside/outside jambs and opposing rows. Ends of every strip remain open."""
    groups = defaultdict(list)
    shapes = [Polygon(r['ring'],r.get('holes',[])) for r in rooms]
    index = STRtree(shapes)
    walls = STRtree(support)
    near = STRtree(doors)
    for gap in doors:
        a,b = gap.coords
        axis = int(abs(b[1]-a[1]) > abs(b[0]-a[0]))
        h = a[1-axis]
        mid = gap.interpolate(.5, normalized=True)
        ids = [int(i) for i in index.query(gap, predicate='intersects')
               if shapes[i].boundary.intersection(gap).length > .8*gap.length]
        if len(ids)!=1:
            continue
        i = ids[0]
        if len(rooms[i]['labels']) != 1:
            continue
        for j in near.query(gap,predicate='dwithin',distance=.42):
            twin = doors[j]
            c,d = twin.coords
            k = c[1-axis]
            if (abs(k-d[1-axis])>.001 or not .06<=abs(h-k)<=.42
                    or max(abs(a[axis]-c[axis]),abs(b[axis]-d[axis]))>.04):
                continue
            direction = 1 if k>h else -1
            t = mid.coords[0][axis]
            if not shapes[i].contains(Point(wf.xy(axis,h-direction*.08,t))):
                continue
            crossing = LineString([wf.xy(axis,z,t) for z in (h+direction*.01,k-direction*.01)])
            if len(walls.query(crossing,predicate='intersects')):
                continue
            groups[axis,k,direction].append((t,rooms[i]['id'],list(twin.coords)))

    return groups


def corridors(rooms, doors, support, groups=None):
    if groups is None:
        groups = door_rows(rooms, doors, support)
    index = STRtree([Polygon(r['ring'],r.get('holes',[])) for r in rooms])
    walls = STRtree(support)
    result = []
    for (axis,lo,sign), left in groups.items():
        if sign != 1:
            continue
        for (other,hi,side), right in groups.items():
            if other!=axis or side!=-1 or not 1.1<=hi-lo<=4.5:
                continue
            # A break or crossing wall ends a run. Never bridge to a distant doorway.
            anchors = sorted(left+right)
            sections = [[anchors[0]]]
            for prev,cur in zip(anchors,anchors[1:]):
                start, end = prev[0]-.6, cur[0]+.6
                core = box(*wf.xy(axis,lo+.03,start),*wf.xy(axis,hi-.03,end))
                clear = (not len(walls.query(core,predicate='intersects'))
                         and not len(index.query(core,predicate='intersects')))
                for z in (lo,hi):
                    if not clear:
                        break
                    edge = LineString([wf.xy(axis,z,t) for t in (start,end)])
                    near_edges = walls.query(edge,predicate='dwithin',distance=.015)
                    backing = unary_union([support[i] for i in near_edges]).buffer(.015)
                    clear = edge.difference(backing).length <= .05
                if not clear:
                    sections.append([])
                sections[-1].append(cur)
            for section in sections:
                ids = sorted({v[1] for v in section})
                start,end = section[0][0]-.6,section[-1][0]+.6
                if (len(ids)<3 or end-start<2*(hi-lo) or not any(a in left for a in section)
                        or not any(a in right for a in section)):
                    continue
                strip = box(*wf.xy(axis,lo,start),*wf.xy(axis,hi,end))
                result.append(dict(rooms=ids,width_m=round(hi-lo,3),length_m=round(end-start,3),
                                   ring=list(strip.exterior.coords),open_ends=True,
                                   entries=[dict(room=i,span=p) for _,i,p in section]))
    return result


def outline(faces, labels, clip=None, strips=(), wall_lines=()):
    """Trace supported loops only. Never use a hull to close an open wing."""
    result = []
    # Polygonization also emits enclosed courtyards as faces. Keep a separate
    # record of unlabelled loops so shell area cannot be mistaken for net area.
    points = STRtree([p for p,_ in labels])
    voids = [list(p.exterior.coords) for p in faces
             if p.area>=4 and not len(points.query(p,predicate='contains'))]
    merged = unary_union(faces)
    for p in getattr(merged,'geoms',[merged]):
        if p.is_empty or p.geom_type!='Polygon' or not p.is_valid or p.area<8:
            continue
        inside = sum(p.contains(pt) for pt,_ in labels)
        if not inside:
            continue
        clipped = clip is not None and not clip.buffer(-.1).contains(p)
        result.append(dict(ring=list(p.exterior.coords),holes=[list(r.coords) for r in p.interiors],
                           area_m2=round(p.area,3),anchors=inside,near_crop=clipped))
    result.sort(key=lambda r:(-r['anchors'],-r['area_m2']))
    candidate = bool(len(labels)>=3 and len(result)==1 and result[0]['anchors']==len(labels)
                     and not result[0]['near_crop'])
    shells = [Polygon(p['ring'],p['holes']) for p in result]
    outside = [i for i,strip in enumerate(strips)
               if not any(p.buffer(.01).covers(Polygon(strip['ring'])) for p in shells)]
    residual = []
    if candidate:
        shell = shells[0].buffer(.10)
        for line in wall_lines:
            if line.distance(shell)>6:
                continue
            remainder = line.difference(shell)
            residual.extend(list(p.coords) for p in getattr(remainder,'geoms',[remainder])
                            if p.geom_type=='LineString' and p.length>=2)
    return dict(parts=result,exterior_strokes=residual,unclassified_loops=voids,all_anchors_in_one_loop=candidate,uncovered_corridors=outside,
                status='candidate' if candidate and not outside and not residual else 'incomplete',verified=False)


def review(data, scale, report, bounds=None):
    """All outputs share the existing edge trial's local orthogonal metre frame."""
    out = dict(review_only=True,ready_3d=False)
    trial = report['views']['edge'].get('trials',{}).get('rgp_auto')
    if trial is None:
        return dict(out,skipped='no_edge_trial')
    meta,labels,raw,network,_ = next(graph.networks(data,scale))
    if abs(meta['angle']-trial['angle'])>1e-8 or abs(scale-trial['scale'])>1e-10:
        raise ValueError('Mismatched trial frame')
    if not meta['dedicated']:
        return dict(out,skipped='no_wall_evidence')
    doors,support,faces,check = bounded(data,meta,raw,network)
    rooms = trial['rooms']
    held = screen(rooms,support)
    blocked = {item['room'] for item in held}
    usable = [r for r in rooms if r['id'] not in blocked]
    clip = None
    if bounds:
        clip = Polygon([graph.project(meta,x,y) for x,y in list(box(*bounds).exterior.coords)])
    groups = door_rows(usable,doors,support) if not trial['topology']['overlaps'] else {}
    strips = corridors(usable,doors,support,groups)
    shell = outline(faces,labels,clip,strips,strokes(raw))
    evidence = edge.evaluate(data,meta,groups,support,rooms,strips,shell)
    paired = paired_leaves(data,meta,raw)
    extra = recover_faces(rooms,{r['id'] for r in usable},labels,support,doors,paired)
    return dict(out,supplemental=extra,held=held,repetitive_runs=repetitive_runs(raw),suspect_splits=suspect_splits(rooms,held),
                retained_ids=[r['id'] for r in usable],diagnostics=check,
                door_edges=[list(g.coords) for g in doors],
                corridors=strips,
                outline=shell,edge_review=evidence)
