"""Immutable first-pass CAD modelling run. Local inputs, no training or remote calls."""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def read(p):
    return json.loads(p.read_text('utf8'))


def save(p, value):
    with p.open('x',encoding='utf8') as f:
        json.dump(value,f,ensure_ascii=False,allow_nan=False,indent=1)


def audit_draft(project, geometry):
    """Check each storey's 2D adjacency against reciprocal wall faces in 3D."""
    from collections import defaultdict
    from cad_room_topology import adjacent
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    storeys = defaultdict(dict)
    for key,uid in project['draft']['mapping'].items():
        r = project['rooms'][uid]
        storeys[r.get('floor') or 'F01'][key] = Polygon(r['polygon_m'],r.get('holes_m',[]))
    expected, errors = set(), []
    counts = {}
    for level, shapes in storeys.items():
        topo = adjacent(shapes,max_gap=.32)
        if topo['overlaps']:
            errors.append('overlap')
        expected.update(topo['contacts'])
        union = unary_union(list(shapes.values()))
        counts[level] = dict(rooms=len(shapes),contacts=len(topo['contacts']),
                             islands=len(getattr(union,'geoms',[union])),pending=len(topo['potential']),
                             area=round(union.area,3))
    keys = set(project['draft']['mapping'])
    if len(geometry['rooms'])!=len(keys) or {r['identifier'] for r in geometry['rooms']}!=keys:
        errors.append('room_identifier_mismatch')
    links = {}
    for r in geometry['rooms']:
        for face in r['faces']:
            bc = face['boundary_condition']
            if face['face_type']!='Wall' or bc['type']!='Surface':
                continue
            key = (face['identifier'],r['identifier'])
            if key in links:
                errors.append('duplicate_face')
            links[key] = tuple(bc['boundary_condition_objects'])
    if any(a[1]==b[1] or links.get(b)!=a for a,b in links.items()):
        errors.append('asymmetric_pair')
    pairs = {tuple(sorted([a[1],b[1]])) for a,b in links.items()}
    if pairs!=expected:
        errors.append('contact_mismatch')
    return dict(floors=counts,expected=sorted(expected),actual=sorted(pairs),
                errors=errors,complete_building_verified=False)


def process(source, dest):
    import cad_corpus
    import cad_rescue
    import cad_review_zones
    from cad_room_graph import combine, check_view
    result = {}
    try:
        main = cad_corpus.run_one(source,dest/'primary')
        result['primary'] = main
        if main['status']=='3D':
            root = (dest/main['page']).parent
            obj = read(root/'project.json')
            result['audit'] = audit_draft(obj, read(root/'model/draft/geometry.json'))
            from cad_mainland_review import assess_gross_fragments
            result['draft_review'] = assess_gross_fragments(result['audit'])
    except Exception as ex:
        result['error_primary'] = str(ex)[:280]
    save(dest/'primary.json',result)
    try:
        data = cad_rescue.extract(source,allow_incomplete=True,trace_blocks=True)
        both = combine(data)
        save(dest/'alternatives.json',both)
        result['choice'] = both['choice']
        for key in ('original','context'):
            item = both[key]
            result[key] = dict(rooms=len(item['rooms']), named=item['named'],
                               conflicts=item['conflicts'], missing=len(item['unassigned']),
                               status=item['status'], scale=item['scale'],
                               contacts=len(item['topology']['contacts']),
                               potential=len(item['topology']['potential']),
                               portals=len(item.get('passage_candidates',[])),
                               hidden=item.get('hidden_segments',0))
        chosen = both[both['choice']]
        result['titles'] = [v[-1] for v in data['labels'] if v[2]=='title'][:16]
        result['incomplete'] = data.get('incomplete')
        if chosen['status']=='review':
            obj = check_view(data,chosen)
            result['scale_state'] = obj['calibration']['state']
            save(dest/'review.json',obj)
            if result.get('primary',{}).get('status')!='3D':
                try:
                    cad_review_zones.build(obj,dest/'review3d')
                    result['review_draft'] = True
                except ValueError as exc:
                    result['held'] = str(exc)[:220]
    except Exception as ex:
        result['error_context'] = str(ex)[:280]
    save(dest/'result.json',result)


def run(roster, out):
    items = read(roster)
    if not items or len(set(r['sha256'] for r in items))!=len(items):
        raise ValueError('Empty or repeated drawings')
    for r in items:
        p = Path(r['file'])
        if p.stem!=r['id'] or p.suffix.lower() not in ('.dwg','.dxf') or digest(p)!=r['sha256']:
            raise ValueError('Unexpected drawing')
    if len({r['id'].lower() for r in items})!=len(items):
        raise ValueError('Duplicate case key')
    out.mkdir(parents=True,exist_ok=False)
    pipeline = Path(__file__).resolve().parent
    def files():
        return {p.name:digest(p) for p in sorted(pipeline.glob('*.py'))}
    snapshot = files()
    save(out/'freeze.json',dict(roster=digest(roster),files=snapshot,items=items))
    def case(r):
        dest = out/r['id']
        dest.mkdir()
        try:
            path = Path(r['file'])
            if digest(path)!=r['sha256']:
                raise ValueError('Input changed')
            with (dest/'run.log').open('wb') as log:
                subprocess.run([sys.executable,__file__,'--one',str(path),str(dest)],timeout=360,
                               stdout=log,stderr=subprocess.STDOUT,check=True)
            result = read(dest/'result.json')
        except Exception as ex:
            result = read(dest/'primary.json') if (dest/'primary.json').exists() else {}
            result['error_run'] = str(ex)[:250]
        print(r['id'], result.get('primary',{}).get('status'),result.get('choice'),
              result.get('error_run',''),flush=True)
        return r['id'],result
    with ThreadPoolExecutor(max_workers=3) as pool:
        rows = dict(pool.map(case,items))
    save(out/'first.json',rows)
    if snapshot!=files() or digest(roster)!=read(out/'freeze.json')['roster']:
        raise ValueError('Code or roster changed during evaluation')


if __name__=='__main__':
    if sys.argv[1]=='--one':
        process(*map(Path,sys.argv[2:]))
    else:
        run(*map(Path,sys.argv[1:]))