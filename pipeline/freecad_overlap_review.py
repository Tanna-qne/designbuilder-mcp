"""Headless overlap diagnostics. Run with FreeCAD's Python on a review manifest."""
import json
from itertools import combinations
from pathlib import Path


def audit(manifest, output):
    import FreeCAD as app
    import Part

    if not manifest['review_only']:
        raise ValueError('Expected a review-only manifest')
    path = Path(output)
    if path.exists():
        raise FileExistsError(path)
    doc = app.newDocument('RoomAudit')
    expected = {}
    try:
        for group in ('reference','proposed'):
            folder = doc.addObject('App::DocumentObjectGroup',group)
            for row in manifest[group]:
                name = row['id']
                if name in expected:
                    raise ValueError('Duplicate room ID')
                def wire(ring):
                    pts = [app.Vector(x*1000,y*1000,0) for x,y in ring]
                    if pts[-1] != pts[0]:
                        pts.append(pts[0])
                    return Part.makePolygon(pts)
                face = Part.Face(wire(row['ring']))
                for h in row.get('holes',[]):
                    face = face.cut(Part.Face(wire(h)))
                height = float(row['height_m'])
                if not height>0:
                    raise ValueError('Invalid height')
                obj = doc.addObject('Part::Feature','Zone')
                obj.Label = name
                obj.Shape = face.extrude(app.Vector(0,0,height*1000))
                expected[name] = (obj.Name, height, row['area_m2'])
                folder.addObject(obj)
        doc.recompute()
        doc.saveAs(str(path.resolve()))
    finally:
        app.closeDocument(doc.Name)
    doc = app.openDocument(str(path.resolve()))
    try:
        solids = {}
        for key,(name,height,area) in expected.items():
            body = doc.getObject(name).Shape
            if (body.isNull() or not body.isValid() or len(body.Solids)!=1
                    or not body.Solids[0].isClosed() or body.Volume<=0):
                raise ValueError('Invalid solid '+key)
            if not area>0 or abs(body.Volume/1e9/height-area)>.001:
                raise ValueError('Area mismatch '+key)
            solids[key] = body
        hits = []
        for a,b in combinations(solids,2):
            u,v = solids[a],solids[b]
            if not u.BoundBox.intersect(v.BoundBox):
                continue
            common = u.common(v)
            if common.Volume > 1:
                h = min(expected[a][1],expected[b][1])
                box = common.BoundBox
                hits.append(dict(pair=[a,b],volume_m3=common.Volume/1e9,
                                 footprint_m2=common.Volume/1e9/h,
                                 bounds_mm=[box.XLength,box.YLength]))
        return dict(review_only=True,version=app.Version()[:3],solids=len(solids),
                    pairs=len(solids)*(len(solids)-1)//2,overlaps=hits)
    finally:
        app.closeDocument(doc.Name)


if __name__=='__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest',type=Path)
    parser.add_argument('output',type=Path)
    args = parser.parse_args()
    result = audit(json.loads(args.manifest.read_text(encoding='utf8')),args.output)
    print(json.dumps(result,indent=2))
