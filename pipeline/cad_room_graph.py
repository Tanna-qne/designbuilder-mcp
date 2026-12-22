"""Layer-aware, room-level CAD recovery. Geometry-only, in candidate metres."""
from collections import Counter, defaultdict
from math import isfinite
import re

from shapely import STRtree
from shapely.geometry import LineString, Point, Polygon

import cad_wall_faces as wf
from cad_calibration import project

OPENING = re.compile(r'door|window|glaz|fenster|porte|janela|建具|[門门窗]', re.I)


def context(data, scale):
    """Keep architectural blocks. Suppress repeated small, isolated detail symbols."""
    lines = data['lines']
    owners = data.get('line_owners') or [None]*len(lines)
    blocks = data.get('instances', [])
    if len(lines) != len(owners):
        raise ValueError('Block trace length mismatch')
    groups = defaultdict(list)
    for i, owner in enumerate(owners):
        if owner is not None:
            groups[owner].append(i)
    counts = Counter(b['definition'] for b in blocks)
    hidden = set()
    for owner, ids in groups.items():
        name = blocks[owner]['definition']
        if counts[name] < 3 or len(ids) < 4 or OPENING.search(name):
            continue
        parts = [lines[i] for i in ids]
        if any(p[4] != 'other' or OPENING.search(p[5]) for p in parts):
            continue
        xs = [x for p in parts for x in (p[0], p[2])]
        ys = [y for p in parts for y in (p[1], p[3])]
        if max(max(xs)-min(xs), max(ys)-min(ys))*scale <= 2.4:
            hidden.update(ids)
    openings, kept = [], []
    for i, line in enumerate(lines):
        layer = line[5]
        if owners[i] is not None:
            layer += ' ' + blocks[owners[i]]['definition']
        if line[4] not in ('mep','furniture','annotation') and OPENING.search(layer):
            openings.append(line)
        elif i not in hidden:
            kept.append(line)
    return dict(data, lines=kept), openings, len(hidden)


def close_gaps(runs, hinges, glazing, dedicated):
    """Bridge only collinear cuts. Require endpoint + width evidence for openings."""
    pts = [p for p, _ in hinges]
    arcs, segs = STRtree(pts), STRtree(glazing)
    edits, out = [], {}
    for (axis,h), parts in runs.items():
        pieces = list(parts)
        for (a,b),(c,d) in zip(parts, parts[1:]):
            width = c-b
            if width <= 0 or width > 5. or min(b-a,d-c)<.15:
                continue
            path = LineString([wf.xy(axis,h,t) for t in (b,c)])
            reason = None
            if dedicated and width <= .035:
                reason = 'draft_gap'
            if .48 <= width <= 1.6:
                for i in arcs.query(path,predicate='dwithin',distance=.23):
                    p,r = hinges[i]
                    if p.distance(path.boundary)<=.23 and abs(r-width)<=max(.12,.17*r):
                        reason = 'hinge'
                        break
            if reason is None and width >= .42:
                hits = []
                for i in segs.query(path,predicate='dwithin',distance=.20):
                    segment = glazing[i]
                    end = [path.project(Point(q)) for q in segment.coords]
                    if abs(end[1]-end[0]) >= .80*segment.length:
                        hits.append(tuple(sorted(end)))
                supported = sum(v-u for u,v in wf.combine(hits))
                if supported >= .78*width:
                    reason = 'opening_lines'
            if reason:
                edits.append((path,reason))
                pieces.append((b,c))
        out[axis,h] = wf.combine(pieces)
    return out, edits


def networks(data, scale):
    if not isfinite(scale) or scale<=0:
        raise ValueError('Invalid scale')
    clean, symbols, removed = context(data, scale)
    angle, dedicated, runs = wf.axes(clean, scale)
    frame = dict(angle=angle,scale=scale)
    labels = [(project(frame,x,y),t) for x,y,k,t in data['labels'] if k=='room']
    hinges = [(project(frame,x,y),r*scale) for x,y,r in data['arcs'] if .45<=r*scale<=1.65]
    glazing = [LineString([project(frame,x,y),project(frame,u,v)]) for x,y,u,v,*_ in symbols]
    centers, widths = wf.centerlines(runs)
    edges = {k:[(a,b,.10) for a,b in spans] for k,spans in runs.items()}
    for method, raw in [('edge',edges),('center',centers)]:
        source = wf.extend(raw)
        network, edits = close_gaps(source, hinges, glazing, dedicated)
        meta = dict(**frame, method=method,dedicated=dedicated,scale_unconfirmed=True,
                    hidden_segments=removed, widths=widths)
        yield meta, labels, source, network, edits


def score_faces(meta, labels, edits, faces, dangles):
    """Use identical label, opening and acceptance tests for all contour engines."""
    dedicated = meta['dedicated']
    names = STRtree([p for p,_ in labels])
    used, rooms, rejected = set(), [], Counter()
    cuts = STRtree([line for line,_ in edits])
    for p in faces:
        ids = sorted(map(int,names.query(p,predicate='contains')))
        linked = [int(i) for i in cuts.query(p.exterior,predicate='intersects')
                  if edits[i][1]!='draft_gap' and
                  p.exterior.intersection(edits[i][0]).length >= .4]
        if not ids and not (dedicated and linked):
            rejected['no_identity'] += 1
            continue
        if not dedicated and not linked:
            rejected['generic_without_closure'] += 1
            continue
        used.update(ids)
        rooms.append(dict(id=len(rooms)+1,ring=list(p.exterior.coords),
                          holes=[list(h.coords) for h in p.interiors],
                          labels=[labels[i][1] for i in ids],area=round(p.area,3),
                          opening_hint=bool(linked),closure_ids=sorted(linked)))
    return dict(**meta, dangles=dangles, closures=dict(Counter(r for _,r in edits)),
                faces=len(faces), repairs=[dict(reason=r,points=list(line.coords)) for line,r in edits],
                rejected=dict(rejected),rooms=rooms,
                named=sum(len(r['labels'])==1 for r in rooms),
                conflicts=sum(len(r['labels'])>1 for r in rooms),
                unassigned=[t for i,(_,t) in enumerate(labels) if i not in used])


def trials(data, scale):
    for meta, labels, _, network, edits in networks(data, scale):
        yield score_faces(meta, labels, edits, *wf.faces(network))


def passage_candidates(result):
    """Check closure support on BOTH sides. Do not turn contact into a door."""
    shapes = {r['id']:Polygon(r['ring'],r['holes']) for r in result['rooms']}
    allowed = set(map(tuple,result['topology']['contacts']+result['topology']['potential']))
    links = defaultdict(set)
    for room in result['rooms']:
        for i in room['closure_ids']:
            repair = result['repairs'][i]
            if repair['reason']!='hinge':
                continue
            line = LineString(repair['points'])
            mid = line.interpolate(.5,normalized=True)
            x,y = line.coords[0]
            u,v = line.coords[-1]
            nx,ny = (y-v)/line.length,(u-x)/line.length
            for sign in [-1,1]:
                def probe(t):
                    return Point(mid.x+t*nx*sign,mid.y+t*ny*sign)
                if not shapes[room['id']].contains(probe(.04)):
                    continue
                other = {j for j,p in shapes.items() if j!=room['id'] and
                         any(p.contains(probe(-d)) for d in (.04,.12,.22,.32,.43))}
                if len(other)==1:
                    pair = tuple(sorted((room['id'],other.pop())))
                    if pair in allowed:
                        links[pair].add(i)
    return [dict(rooms=pair,repairs=sorted(ids)) for pair,ids in sorted(links.items())]


def recover(data):
    scales = [data['scale']] if data['scale'] else [.001,.01,.0254,.3048,1.]
    choices = [t for k in scales for t in trials(data,k)]
    result = wf.reconstruct(data, choices)
    result['passage_candidates'] = [] if result['status']!='review' else passage_candidates(result)
    return result


def select(base, candidate):
    """Keep the old interpretation on ties, regressions or unresolved contradictions."""
    def rank(result):
        return (result['named'], -len(result['unassigned']), -result['conflicts'],
                len(result['rooms']))
    if (candidate['status']=='review' and base['status']!='incomplete'
            and (base['status']!='review' or rank(candidate)>rank(base))):
        return 'context'
    return 'original'


def combine(data):
    original = wf.reconstruct(data)
    candidate = recover(data)
    choice = select(original,candidate)
    return dict(choice=choice,original=original,context=candidate)


def check_view(data, result):
    """Only independently scaled, unambiguous views may try an isolated 3D draft."""
    if result.get('review_only'):
        raise ValueError('Comparison geometry cannot authorize a draft')
    from cad_calibration import calibrate
    from shapely.ops import unary_union
    if result['status']!='review' or not result['rooms'] or data.get('incomplete'):
        raise ValueError('Missing or inconsistent room evidence')
    if any('120000' in note or '超過上限' in note for note in data.get('notes',[])):
        raise ValueError('Truncated CAD extraction')
    rings = [Polygon(r['ring'],r['holes']) for r in result['rooms']]
    bounds = unary_union(rings).bounds
    labels = sum(k=='room' for _,_,k,_ in data['labels'])
    view = dict(bounds=bounds,rooms=result['rooms'],arcs=len(data['arcs']),
                total_labels=labels,unassigned=result['unassigned'])
    obj = dict(views=[view],scale=result['scale'],angle=result['angle'],
               header_scale=data['scale'],scale_unconfirmed=True)
    obj['calibration'] = calibrate(data,obj)
    return obj