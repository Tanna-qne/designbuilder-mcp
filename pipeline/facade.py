"""Exterior wall segments, azimuth and conservative adjacency-based zone suggestions."""
from collections import defaultdict
from math import atan2, degrees, hypot, isfinite
from prep_io import read_csv, number, save

FACES = "wall_id room_id x1_m y1_m x2_m y2_m height_m window_m2".split()
POINTS = ("北","东北","东","东南","南","西南","西","西北")
SUMMARY = ["朝向","毛墙面积 m²","窗面积 m²","窗墙比 (0–1)"]
ZONE = ["房间编号","房名","楼层","用途","空调系统","时刻表","外墙朝向","热区建议","复核说明"]


def direction(dx, dy, north):
    # A -> B with interior on the left; right normal = (dy, -dx).
    if not isfinite(hypot(dx, dy)) or not hypot(dx,dy):
        raise ValueError("墙体端点重合或坐标无效")
    azi = (degrees(atan2(dy,-dx))-north) % 360
    return azi, POINTS[int((azi+22.5)//45) % 8]


def evaluate(folder, dest):
    ref = folder/"north.txt"
    if not ref.is_file():
        raise ValueError("请在 north.txt 填图纸 +Y 顺时针转至真北的度数，正北朝上填 0")
    north = float(ref.read_text(encoding="utf-8-sig").strip())
    if not 0 <= north < 360:
        raise ValueError("north.txt 需在 [0,360) 度")
    rows, totals, seen = [], {}, set()
    bins = defaultdict(set)
    segments = set()
    for i, r in enumerate(read_csv(folder/"walls.csv", FACES, []), 2):
        tag = f"walls.csv 第 {i} 行 "
        key, room = r["wall_id"], r["room_id"]
        if not key or key in seen or not room:
            raise ValueError(tag+"请检查墙编号是否重复或房间 ID 是否缺失")
        seen.add(key)
        try:
            x,y,u,v = (float(r[k]) for k in FACES[2:6])
            angle, face = direction(u-x,v-y,north)
        except ValueError as err:
            raise ValueError(tag+"端点无效") from err
        pair = (room,tuple(sorted([(x,y),(u,v)])))
        if pair in segments:
            raise ValueError(tag+"同一房间墙段重复")
        segments.add(pair)
        gross = hypot(u-x,v-y)*number(r["height_m"],tag+"高度",positive=True)
        if not isfinite(gross) or gross <= 0:
            raise ValueError(tag+"墙面积无效")
        window = number(r["window_m2"], tag+"窗面积",high=gross)
        bins[room].add(face)
        rows.append([key,room,angle,face,gross,window,window/gross])
        for k in (face,"合计"):
            sums = totals.setdefault(k,[0.,0.])
            sums[0] += gross
            sums[1] += window
    summary = [[k,*totals[k],totals[k][1]/totals[k][0]] for k in (*POINTS,"合计") if k in totals]
    save(dest/"wall_detail.csv",["墙编号","房间编号","真北顺时针 °",*SUMMARY],rows)
    save(dest/"wwr.csv",SUMMARY,summary)
    return bins, summary


def zones(path, dest, bins):
    rooms = read_csv(path, ["room_id","name"])
    keys, peers, notes, signatures, tags = {}, {}, {}, {}, {}
    for n,r in enumerate(rooms,2):
        uid = r["room_id"]
        if not uid or uid in keys or not r["name"]:
            raise ValueError(f"{path.name} 第 {n} 行需唯一房间编号和房间名")
        keys[uid] = r
        peers[uid] = {x.strip() for x in r.get("adjacent","").split("|") if x.strip()}
        meta = [r.get(c,"") for c in ("floor","space_type","system","schedule")]
        walls = [k for k in POINTS if k in bins.get(uid,set())]
        direct = r.get("exposure","")
        if walls and direct and set(direct.split("|")) != set(walls):
            raise ValueError(f"{uid} 外墙朝向与 exposure 不一致")
        if not walls and direct:
            labels = set(direct.split("|"))
            if labels == {"内区"}:
                walls = ["内区"]
            elif labels <= set(POINTS):
                walls = [k for k in POINTS if k in labels]
            else:
                raise ValueError(f"{uid} exposure 应为中文八方位或内区")
        signatures[uid] = (*meta,"|".join(walls))
        notes[uid] = []
        if not all(signatures[uid]):
            notes[uid].append("补齐楼层、用途、系统、时刻和朝向")
        if len(walls)>1:
            notes[uid].append("多朝向房间，复核外区划分")
    unknown = set(bins)-keys.keys()
    if unknown:
        raise ValueError(f"外墙所指房间不在清单中 {sorted(unknown)[:5]}")
    for uid, neighbors in peers.items():
        if uid in neighbors or neighbors-keys.keys():
            raise ValueError(uid+" 相邻房间不存在或指向自身")
        if any(uid not in peers[n] for n in neighbors):
            notes[uid].append("相邻关系未双向确认")
    # Only connect rooms with verified shared boundaries and identical thermal metadata.
    groups = []
    for uid in keys:
        if uid in tags:
            continue
        group, queue = [], [uid]
        while queue:
            k = queue.pop()
            if k in tags:
                continue
            tags[k] = f"Z{len(groups)+1:03}"
            group.append(k)
            if not notes[k]:
                queue.extend(n for n in sorted(peers[k]) if not notes[n] and
                             k in peers[n] and signatures[n] == signatures[k] and n not in tags)
        groups.append(group)
    rows = []
    for group in groups:
        for k in group:
            message = "；".join(notes[k]) or ("可合并复核，确认控制点及内热" if len(group)>1 else "暂单列")
            rows.append([k,keys[k]["name"],*signatures[k],tags[k],message])
    save(dest/"zones.csv",ZONE,rows)
    return rows


def extract(path, dest):
    """Export candidates from a single model floor. Explicit confirmation still required."""
    from revisions import load
    raw = load(path, dest/"drawing", {})
    if not all(r["_poly"] is not None for r in raw):
        raise ValueError("几何提取需要每个房间的 polygon_m")
    edge_rows, zone_rows = segments(raw)
    save(dest/"walls_candidate.csv",FACES,edge_rows)
    save(dest/"zones_candidate.csv","room_id name area_m2 floor space_type system schedule adjacent exposure".split(),zone_rows)
    return len(raw),len(edge_rows)


def segments(raw):
    from shapely import STRtree
    from shapely.geometry import LineString
    from shapely.geometry.polygon import orient
    from shapely.ops import unary_union
    polys = [orient(r["_poly"],sign=1.0) for r in raw]
    tree = STRtree(polys)
    ids = [r["room_id"] or f"R{i:03}" for i,r in enumerate(raw,1)]
    if len(ids)!=len(set(ids)):
        raise ValueError("几何房间编号冲突，请先指定唯一 ID")
    edge_rows, zone_rows = [], []
    for i,poly in enumerate(polys):
        joins, ids_next = [], []
        for j in tree.query(poly,predicate="intersects"):
            if j == i:
                continue
            if poly.intersection(polys[j]).area > 1e-6:
                raise ValueError("房间重叠，请按单层图核对")
            contact = poly.boundary.intersection(polys[j].boundary)
            if contact.length > 1e-6:
                joins.append(contact)
                ids_next.append(ids[j])
        combined = unary_union(joins)
        rings = [list(ring.coords) for ring in (poly.exterior,*poly.interiors)]
        for a,b in (pair for coords in rings for pair in zip(coords,coords[1:])):
            segment = LineString([a,b])
            parts = segment.difference(combined) if joins else segment
            for part in getattr(parts,"geoms",[parts]):
                if part.length < 1e-6:
                    continue
                p,q = part.coords[0],part.coords[-1]
                if (q[0]-p[0])*(b[0]-a[0])+(q[1]-p[1])*(b[1]-a[1]) < 0:
                    p,q = q,p
                edge_rows.append([f"W{len(edge_rows)+1:04}",ids[i],*p[:2],*q[:2],"",""])
        r = raw[i]
        zone_rows.append([ids[i],r["name"],r["area_m2"],r["floor"],r["space_type"],
                          r["system"],r.get("schedule",""),"|".join(sorted(ids_next)),""])
    return edge_rows, zone_rows