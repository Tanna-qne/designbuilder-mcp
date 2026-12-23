"""Detect spatial groups of architectural strokes independently of floor captions."""
from collections import Counter
from math import dist
import re

import cad_mainland_review as cn


def islands(model, scale):
    """Connect explicit walls across door and window gaps without connecting notes."""
    from shapely import LineString, STRtree
    walls = []
    roles = {}
    for entity in model:
        layer = entity.dxf.layer
        if layer not in roles:
            roles[layer] = cn.cad_auto.role(layer)
        if roles[layer] != 'wall':
            continue
        if entity.dxftype() == 'LINE':
            pts = [entity.dxf.start, entity.dxf.end]
        elif entity.dxftype() == 'LWPOLYLINE' and not entity.has_arc:
            pts = list(entity.vertices_in_wcs())
            if entity.closed and pts:
                pts.append(pts[0])
        else:
            continue
        for p, q in zip(pts, pts[1:]):
            a, b = (p.x, p.y), (q.x, q.y)
            if .08 <= dist(a, b)*scale <= 160:
                walls.append(LineString([a, b]))
                if len(walls) > 60000:
                    return []
    if not walls:
        return []
    tree = STRtree(walls)
    unseen = set(range(len(walls)))
    blocks = []
    while unseen:
        group = [unseen.pop()]
        for i in group:
            neighbors = tree.query(walls[i], predicate='dwithin', distance=3.5/scale)
            if len(neighbors) > 2500:
                return []
            for j in neighbors:
                if j in unseen:
                    unseen.remove(j)
                    group.append(j)
        if len(group) < 24:
            continue
        left, bottom, right, top = zip(*(walls[i].bounds for i in group))
        bounds = [min(left), min(bottom), max(right), max(top)]
        w, h = (bounds[2]-bounds[0])*scale, (bounds[3]-bounds[1])*scale
        if min(w, h) >= 5 and max(w, h) <= 240 and w*h >= 70:
            blocks.append((len(group), bounds))
    return sorted(blocks, reverse=True)



def proposed(model, labels, result, scale):
    """Associate independent wall groups with captions, without inventing storeys."""
    frames = result['frames']
    regions = []
    counts = Counter()
    blocks = islands(model, scale)
    evidence = dict(wall_groups=len(blocks), room_tags=sum(
        bool(cn.ROOM.fullmatch(t)) for t, *_ in labels), held=counts)
    result['discovery'] = evidence
    if len(blocks) > 40:
        counts['limit'] += len(blocks)-40
    for size, box in blocks[:40]:
        a, b, c, d = box
        pad = 3/scale
        bounds = [a-pad, b-pad, c+pad, d+pad]
        matches = [i for i, (x,y,u,v) in enumerate(frames)
                   if x <= a and y <= b and c <= u and d <= v]
        if len(matches) > 1:
            counts['nested_frames'] += 1
            continue
        frame = matches[0] if matches else None
        if frame is not None:
            x, y, u, v = frames[frame]
            bounds = [max(a-pad,x), max(b-pad,y), min(c+pad,u), min(d+pad,v)]
        x, y, u, v = bounds
        anchors = sum(1 for name, px, py, _, _ in labels
                      if x <= px <= u and y <= py <= v and cn.ROOM.fullmatch(name))
        captions = [t for t in result['titles'] if not t['stamp']
                    and not t.get('crowded') and .15 <= t['height']*scale <= 3
                    and (t['frame'] == frame or frame is None)
                    and a-pad <= t['x'] <= c+pad and 0 < (b-t['y'])*scale <= 20
                    and re.search('图$', t['title'])]
        # Some sheets only name the discipline in the bottom title strip.
        # Attribute that name as context, never as proof of a full storey.
        from_strip = False
        if not captions and frame is not None:
            fx, fy, fu, fv = frames[frame]
            captions = [t for t in result['titles'] if t['frame'] == frame
                        and fy <= t['y'] <= fy+.18*(fv-fy)
                        and t['title'].endswith('图') and .1 <= t['height']*scale <= 3]
            from_strip = bool(captions)
        if len(captions) > 1 or any(t['kind'] not in ('floor','variant','other_plan')
                                    or re.search('拆除|屋面|吊顶|天花|详图|立面|剖面|总平面', t['title'])
                                    for t in captions):
            counts['ambiguous_or_excluded_caption'] += 1
            continue
        title = captions[0] if captions else None
        if not anchors or ((not title or from_strip) and anchors < 3):
            counts['insufficient_labels'] += 1
            continue
        if any(min(u,j)>max(x,g) and min(v,k)>max(y,h)
               for _,(g,h,j,k) in blocks if (g,h,j,k) != (a,b,c,d)):
            counts['touches_another_group'] += 1
            continue
        regions.append(dict(bounds=bounds,frame=frame,anchors=anchors,
                            title=title['title'] if title else '未標層底圖',
                            caption=[title['x'],title['y']] if title else None,
                            kind='frame_context' if from_strip else (title['kind'] if title else 'unknown'),
                            source='wall_group', wall_evidence=size))
    return regions


def signature(data):
    """Translation invariant, direction independent. Only suppress exact copies."""
    scale = data['scale']
    lines = data['lines']
    x = min(min(l[0],l[2]) for l in lines)
    y = min(min(l[1],l[3]) for l in lines)

    def key(a,b):
        return round((a-x)*scale,3), round((b-y)*scale,3)

    strokes = tuple(sorted((min(key(a,b),key(c,d)), max(key(a,b),key(c,d)), k, tag)
                           for a,b,c,d,k,tag in lines))
    labels = tuple(sorted((key(a,b),name) for a,b,_,name in data['labels']))
    return strokes, labels


def corroborated(data):
    """Guard against a bundle of parallel lines, a wall detail or a text-only region."""
    counts = data['counts']
    if counts.get('wall_segments',0) < 24 or len(data['lines']) > 6000:
        return False
    openings = sum(counts.get(role+'_segments',0) for role in ('door','window','bridge'))
    directions = Counter()
    for a,b,c,d,kind,_ in data['lines']:
        if kind == 'wall' and dist((a,b),(c,d))*data['scale'] >= .6:
            directions[abs(a-c)>abs(b-d)] += 1
    return openings >= 4 and min(directions[True],directions[False]) >= 4
