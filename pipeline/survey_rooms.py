"""Detailed survey subdivision by shared wall evidence and opposing door probes."""
from collections import defaultdict
import math
import shapely as sh
from shapely.geometry import Point,LineString,Polygon,MultiPoint
from shapely import affinity
from shapely.ops import unary_union



def regions(extent, lines, items):
    obstacles=unary_union([LineString(p) for _,_,p in lines]+[LineString(o["ends"]) for o in items])
    diff=extent.difference(obstacles.buffer(.16,quad_segs=2))
    return sorted((p for p in getattr(diff,"geoms",[diff]) if p.area>.7),key=lambda p:-p.area)


def divide(extent,cores,doors,tol=.33):
    if sh.geos_version<(3,12,0) or not hasattr(sh,'coverage_simplify'):
        raise ValueError('独立房间需要 Shapely 2.1+ 和 GEOS 3.12+')
    sites={}
    for key,p in cores.items():
        for ring in [p.exterior,*p.interiors]:
            for pt in ring.simplify(.035).segmentize(.14).coords:
                sites[pt]=key
    for door in doors:
        a,b=door["ends"]
        dx,dy=(b[0]-a[0])/door["width"],(b[1]-a[1])/door["width"]
        for k,side in zip(door["cells"],[-1,1]):
            for j in range(12):
                t=(door["width"]+.2)*j/11-.10
                sites[(a[0]+dx*t-side*dy*.06,a[1]+dy*t+side*dx*.06)]=k
    tiles=sh.voronoi_polygons(MultiPoint(list(sites)),extend_to=extent,ordered=True)
    groups=defaultdict(list)
    for key,t in zip(sites.values(),tiles.geoms):
        groups[key].append(t)
    parts=[]
    for polygons in groups.values():
        try:
            shape=sh.coverage_union_all(polygons)
        except sh.errors.GEOSException:
            # Regular grids can produce nearly coincident Voronoi edges.
            shape=sh.union_all(polygons,grid_size=1e-8)
        parts.append(shape.intersection(extent))
    parts=sh.coverage_simplify(parts,tol,simplify_boundary=False)
    return {key:p.simplify(.00001) for key,p in zip(groups,parts)}


def refine(key,lines,items,parents):
    extent=unary_union(list(parents.values()))
    ps=regions(extent,lines,items)
    keep={c for o in items for c in o.get("cells",[])}
    cores={f"{key}_C{i:02}":p for i,p in enumerate(ps,1) if f"{key}_C{i:02}" in keep or p.area>10}
    if key=="M":
        return {key+"_C01":extent}
    if key=="G":
        mass=max(parents.values(),key=lambda p:p.area)
        if len(cores)<len(parents):raise ValueError("地面层缺少独立房间依据")
        fixed={}
        for p in parents.values():
            if p==mass:continue
            name=max(cores,key=lambda k:p.intersection(cores[k]).area)
            if not p.covers(cores[name].representative_point()):
                raise ValueError('原有大区缺少匹配的房间轮廓')
            fixed[name]=p
            cores.pop(name)
        extent=mass
        if not all(extent.covers(p.representative_point()) for p in cores.values()):
            raise ValueError("存在需要另外分割的大区")
    else:fixed={}
    if len(cores)<2:
        raise ValueError("需要两个以上独立房间的证据")
    doors=[d for d in items if d.get("cells") and set(d["cells"])<=cores.keys()]
    return {**fixed,**divide(extent,cores,doors)}


def coordinate(rooms,profiles,items,radius=.11):
    anchors=[v for ring in profiles for v in ring]
    edges=[(a,b) for ring in profiles for a,b in zip(ring,ring[1:])]
    nodes=list(anchors)
    points={pt for p in rooms.values() for pt in p.exterior.coords}
    mapped={}
    for pt in sorted(points):
        near=min(nodes,key=lambda a:math.dist(a,pt))
        if math.dist(pt,near)<radius:
            mapped[pt]=near
        else:
            mapped[pt]=pt
            nodes.append(pt)
    # Move a new wall junction out of a previously supported slider opening.
    for o in items:
        if o['type']!='slider':continue
        g=LineString(o['ends'])
        for pt in points:
            if pt in anchors or g.distance(Point(pt))>.40:continue
            for a,b in edges:
                if a==b:continue
                edge=LineString([a,b])
                if edge.length<2 or edge.distance(Point(pt))>1e-6:continue
                t=edge.project(Point(pt))
                ls=[edge.project(Point(v)) for v in o['ends']]
                if min(ls)<t<max(ls):
                    pos=min((min(ls)-.08,max(ls)+.08),key=lambda q:abs(q-t))
                    if 0<pos<edge.length and abs(t-pos)<.8:mapped[pt]=edge.interpolate(pos).coords[0]
    rim=unary_union([LineString([mapped[p] for p in shape.exterior.coords]) for key,shape in rooms.items() if key.startswith('L1_')])
    base={pt for key,shape in rooms.items() if key.startswith("G_") for pt in shape.exterior.coords}
    for pt in sorted(base):
        if mapped[pt] in anchors: continue
        node=Point(mapped[pt])
        dist=node.distance(rim)
        if .0001<dist<.010:
            target=rim.interpolate(rim.project(node)).coords[0]
            mapped[pt]=target
    return {n:Polygon([mapped[v] for v in p.exterior.coords]).simplify(.00001) for n,p in rooms.items()}


def room_plan(zones,lines,openings,sheets):
    # Only the ground-floor hall with the most floor area is re-divided.
    spaces={}
    profiles={}
    anchors=[list(p.exterior.coords) for _,_,p,_,_ in zones]
    for key in ("G","M","L1"):
        items=[r for r in openings if r["sheet"]==key]
        parents=[(p,z,h) for k,_,p,z,h in zones if k==key]
        cells=refine(key,lines[key],items,{i:p for i,(p,_,_) in enumerate(parents)})
        for name,p in cells.items():
            if p.geom_type!="Polygon" or p.interiors or not p.is_valid:
                raise ValueError("独立房间边界不连续 "+name)
            _,z,h=max(parents,key=lambda seq:p.intersection(seq[0]).area)
            profiles[name]=key,z,h
        spaces.update(cells)
    adjusted=coordinate(spaces,anchors,openings)
    output=[]
    labels={}
    for name,p in adjusted.items():
        k,z,h=profiles[name]
        if (not p.is_valid or p.area<1 or p.interiors or
                p.symmetric_difference(spaces[name]).area>.10*p.area):
            raise ValueError("隔墙接边后房间面积异常 "+name)
        sheet=sheets[k]
        labels[name]=sorted({t for t,pt in sheet.get("labels",[]) if t in (
            "lift","kitchen","plant room","office","offices","storeroom","fire escape","loading bay pit",
            "travelling crane overhead") and p.covers(affinity.translate(pt,*sheet["shift"]))})
        output.append((k,name,p,z,h))
    for key in lines:
        before=unary_union([p for k,_,p,_,_ in zones if k==key])
        group=[p for k,_,p,_,_ in output if k==key]
        after=unary_union(group)
        if before.symmetric_difference(after).area>.001 or sum(p.area for p in group)-after.area>.001:
            raise ValueError("独立房间分割改变楼层轮廓 "+key)
    return output,labels
