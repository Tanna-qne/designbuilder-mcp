"""Offline, review-only CAD2Graph comparison. Keep third-party code outside this repo."""
from contextlib import redirect_stdout
from functools import lru_cache
from hashlib import sha256
from io import StringIO
from math import isfinite
from pathlib import Path
import sys
from types import ModuleType

from shapely import STRtree
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

import cad_room_graph as graph
import cad_wall_faces as wf


# WeiyaChen/CAD2Graph ac80af1a245a1d0a71c5e54e9fef7f287ac99675, MIT.
# Only these geometry modules are needed. Never import upstream package initializers
# (classifier registration), read prediction pickles or resolve untrusted sys.path entries.
FILES = {
    'domain': '9c32b30d106f6a84505c0dd30a58ab503c67efe719b98f2d877721f4fb016ca8',
    'contracts': '6d69bf1c4f1f1cc3b4031b6ac41b766bb9b44206824f6fef0a61094e0d98bb17',
    'registry': '8dd6ea49f0149cbe693456fa0181efd9c8665a3f63fceb8a126bd181bdf9e769',
    'contours.filters': '9a91a182f079fa264c0f6a86df39e6792e9c0c471c33d5703d8e263973a1e77f',
    'contours.rgp': 'dfd0026553fbc09bdc2f3138e0823bdbe57b4939731db21b007990737032eb8b',
    'contours.cdt': '6cd9c1f2280f0192e18851f320050ff710a0aebb8103b804ec477a01a31a6a03',
}


@lru_cache(maxsize=2)
def extractor(root, kind):
    if kind not in ('rgp','cdt'):
        raise ValueError('Expected rgp or cdt')
    prefix = '_cad2graph_ac80af1a_' + kind
    source = Path(root)/'src'/'spatial'
    files = {}
    for name in ('domain','contracts','registry','contours.filters','contours.'+kind):
        path = source.joinpath(*name.split('.')).with_suffix('.py')
        raw = path.read_bytes().replace(b'\r\n', b'\n')
        if sha256(raw).hexdigest() != FILES[name]:
            raise ValueError(f'Unexpected CAD2Graph source {name}. Use ac80af1a.')
        files[name] = (path, raw)
    for name in (prefix, prefix+'.contours'):
        package = ModuleType(name)
        package.__path__ = []
        sys.modules[name] = package
    try:
        for name,(path,raw) in files.items():
            full = prefix+'.'+name
            mod = ModuleType(full)
            mod.__file__ = str(path)
            mod.__package__ = full.rpartition('.')[0]
            sys.modules[full] = mod
            exec(compile(raw, str(path), 'exec'), mod.__dict__)
        return getattr(mod, kind.upper()+'ContourExtractor')
    except Exception:
        for name in list(sys.modules):
            if name == prefix or name.startswith(prefix+'.'):
                del sys.modules[name]
        raise


def wall_lines(network):
    return [LineString([wf.xy(axis,h,t) for t in (a,b)])
            for (axis,h),parts in network.items() for a,b in parts if b>a]


def _mm(line):
    return LineString([(round(x*1000,2),round(y*1000,2)) for x,y in line.coords])


def contours(root, kind, lines, hints, automatic):
    """Use original upstream geometry. Return polygons in the same projected metres."""
    if not lines:
        return [], {}
    walls = [_mm(line) for line in lines]
    if kind == 'cdt':
        # Otherwise triangle splits a T-junction and upstream may mistake the
        # two new constraint edges for convex hull edges.
        noded = unary_union(walls)
        if noded.convex_hull.area == 0:
            return [], {}
        walls = list(getattr(noded, 'geoms', [noded]))
    constructor = extractor(Path(root).resolve(), kind)
    algo = constructor(max_gap_mm=0) if kind=='rgp' and not automatic else constructor()
    # Opening strokes are only virtual barriers. Both upstream algorithms pool
    # door + window patches. Do not infer an actual window or passage from them.
    doors, other = [], []
    for seg,reason in hints:
        if reason in ('hinge','opening_lines'):
            (doors if reason=='hinge' else other).append(_mm(seg).buffer(50,cap_style=2))
    with redirect_stdout(StringIO()):
        result = algo.extract(walls=walls,doors=doors,windows=other)
    polys = []
    for room in result:
        shape = Polygon([(x/1000,y/1000) for x,y in room.geometry])
        if shape.is_empty or not shape.is_valid or not isfinite(shape.area):
            raise ValueError('Invalid CAD2Graph contour')
        polys.append(shape)
    return polys, getattr(algo, 'stats', {})


def audit_faces(faces, labels, result, support):
    """Retain single-label rejects separately. Highlight unsupported boundary spans."""
    names = STRtree([pt for pt,_ in labels])
    kept = {tuple(map(tuple,r['ring'])): r for r in result['rooms']}
    held = []
    single = 0
    for p in faces:
        ids = names.query(p,predicate='contains')
        single += int(len(ids)==1)
        room = kept.get(tuple(p.exterior.coords))
        if room is None:
            if len(ids)!=1:
                continue
            room = dict(ring=list(p.exterior.coords), holes=[list(h.coords) for h in p.interiors],
                        labels=[labels[int(ids[0])][1]],area=round(p.area,3),
                        reason='generic_without_closure')
            held.append(room)
        # 15 mm allows the upstream 10 mm endpoint snap and grid rounding.
        # Backing means our input lines/repairs, not verified physical walls.
        nearby = support.query(p.exterior,predicate='dwithin',distance=.015)
        supported = unary_union([support.geometries[i] for i in nearby]).buffer(.015)
        missing = p.exterior.difference(supported)
        room['unsupported_m'] = round(missing.length,3)
        room['unsupported_spans'] = [list(part.coords) for part in getattr(missing,'geoms',[missing])
                                    if not part.is_empty and part.geom_type=='LineString']
    result['single_label_faces'] = single
    result['held_for_review'] = held


def compare(data, scale, root, engines=('rgp',), max_segments=2500):
    """Paired controls. No scale search, result selection or promotion to 3D."""
    if not isfinite(scale) or scale <= 0:
        raise ValueError('Invalid scale')
    if data.get('incomplete') or any('120000' in n or '超過上限' in n for n in data.get('notes',[])):
        raise ValueError('Incomplete extraction')
    out = {}
    for meta, labels, raw, network, edits in graph.networks(data,scale):
        walls = wall_lines(raw)
        method = meta['method']
        if len(walls)>max_segments:
            out[method] = dict(skipped='segment_limit',segments=len(walls))
            continue
        trials = {}
        support = STRtree(wall_lines(network))

        def record(name, faces, dangles=None, stats=None):
            trial = graph.score_faces(meta, labels, edits, faces, dangles)
            result = wf.reconstruct(data, [trial])
            result['passage_candidates'] = (graph.passage_candidates(result)
                                             if result['status']=='review' else [])
            result['engine_stats'] = stats or {}
            result['review_only'] = True
            audit_faces(faces,labels,result,support)
            trials[name] = result

        record('baseline', *wf.faces(network))
        for engine in engines:
            for automatic in (False, True):
                name = engine + ('_auto' if automatic else '_same')
                lines = walls if automatic else wall_lines(network)
                hints = edits if automatic else []
                polys, stats = contours(root,engine,lines,hints,automatic)
                record(name,polys,stats=stats)
        out[method] = dict(segments=len(walls),trials=trials)
        if 'cdt_auto' in trials and 'rgp_auto' in trials:
            from cad_span_review import supplement
            out[method]['supplement'] = supplement(data,trials['cdt_auto'],trials['rgp_auto'])
    return dict(review_only=True,ready_3d=False,scale=scale,views=out)


def additions(data, comparison, primary_rings, key='rgp_auto', method='edge'):
    """Review candidates on an existing plan in original (unrotated) CAD metres.

    The caller must establish drawing identity and units. Never merge here.
    Each label index refers to the room anchors in the input, in extraction order.
    """
    from cad_calibration import project

    trial = comparison['views'][method]['trials'][key]
    frame = dict(scale=1.,angle=trial['angle'])
    prior = [Polygon([project(frame,x,y).coords[0] for x,y in ring])
             for ring in primary_rings]
    if not prior or any(p.is_empty or not p.is_valid for p in prior):
        raise ValueError('Expected valid original room outlines')
    labels = [project(trial,x,y) for x,y,g,_ in data['labels'] if g=='room']
    covered = {i for i,p in enumerate(labels) if any(s.contains(p) for s in prior)}
    existing = unary_union(prior)
    proposed = []
    found = set()
    for room in trial['rooms']:
        poly = Polygon(room['ring'],room['holes'])
        ids = {i for i,p in enumerate(labels) if poly.contains(p)}
        found.update(ids)
        if not ids-covered:
            continue
        overlap = poly.intersection(existing).area
        flags = []
        if overlap>1e-8:
            flags.append('overlaps_existing')
        if len(ids)!=1:
            flags.append('multiple_labels')
        if room['unsupported_m']>0:
            flags.append('unsupported_boundary')
        if trial['topology']['overlaps']:
            flags.append('candidate_overlap_in_view')
        proposed.append(dict(room_id=room['id'],new_labels=sorted(ids-covered),
                             overlap_m2=round(overlap,4),flags=flags))
    return dict(review_only=True, ready_3d=False, prior_labels=sorted(covered),
                gained=sorted(found-covered),lost=sorted(covered-found),
                missing_both=sorted(set(range(len(labels)))-covered-found),
                proposals=proposed)


if __name__ == '__main__':
    import argparse
    import json
    import cad_rescue

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--scale',type=float,help='candidate metres per drawing unit')
    parser.add_argument('--cdt',action='store_true')
    args = parser.parse_args()
    data = cad_rescue.extract(args.source,allow_incomplete=True,trace_blocks=True)
    scale = args.scale if args.scale is not None else data.get('scale')
    if not scale:
        parser.error('Missing units. Choose --scale for this review.')
    result = compare(data,scale,args.root,('rgp','cdt') if args.cdt else ('rgp',))
    with args.output.open('x',encoding='utf8') as stream:
        json.dump(result,stream,ensure_ascii=False,allow_nan=False,indent=2)
