"""Offline second pass for refused CAD. All results are review-only, in local coordinates."""
from bisect import bisect_right
from collections import Counter
from html import escape
import json
import math
from pathlib import Path
import re
from cad_detail_layers import FURNITURE_DETAIL, DIMENSION_DETAIL
from tempfile import TemporaryDirectory

from cad_calibration import calibrate, evidence
from cad_partitions import refine

from shapely import STRtree
from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union

EXCLUDE = {
    "mep": r"^(?:E|M|P|Q)[-_]|CONDUIT|WIRING|ELECTR|POWER|LIGHT(?:ING| LOAD)|CABLE|CABOS|SWITCH[ _-]*BOARD|SOCKET|ELETRO|FIAC|FIAÇ|TOMADAS|HVAC|配線|電氣|电气|給排水|给排水|風管|风管",
    "furniture": FURNITURE_DETAIL + r"|FURN|FIXTUR|MOBIL(?!WAND|E[-_ ]?WALL)|MUEBL|CHAIR|TABLE|BEDFRAME|SOFA|SINK|DESK|SANITAR|CABINET|家具|傢俱|沙發|沙发|桌椅",
    "annotation": DIMENSION_DETAIL + r"|(?:^|[_ -])MA(?:ß|SS)E(?:$|[_ -])|DIM|GRIDS?|RASTER AUSSTELLUNG|SCHRAFFUR|ハッチ|避難経路|TEXT|ANNO|LEGEND|HATCH|TITLE|PATT|BORDER|CENTERLINE|AXIS|SYMBOL|尺寸|標註|标注|圖框|图框",
}
ROOM = re.compile(r"\b(?:bed(?:room)?|living|toilet|wc|bath(?:room)?|store|garage|kitchen|study|hall|lobby|office|dining|laundry|corridor|lounge|sala|quarto|cocina|bed\s*room|room|balcony|closet|utility|pantry|foyer|stairs?)\b|卧室|臥室|客厅|客廳|厨房|廚房|辦公|办公|会議室|事務室|控室|機械室|楽屋|倉庫|便所|更衣室|舞台(?!機構|設備)|ホール|廊下|研修室|会議場|회의실|사무실", re.I)
TITLE = re.compile(r"\b(?:(?:GROUND|FIRST|SECOND|THIRD|BASEMENT|\d+(?:ST|ND|RD|TH)?)\s+FLOOR|FLOOR PLAN|ELEVATION|SECTION|ROOF PLAN|CEILING PLAN|ELECTRICAL PLAN)\b|平面圖|平面图|平面図|断面図", re.I)


def category(layer):
    for kind, pattern in EXCLUDE.items():
        if re.search(pattern, layer, re.I):
            return kind
    return "other"


def extract(source, *, allow_incomplete=False, trace_blocks=False):
    import flow  # Initialise project import paths for batch runs.
    import cad_auto
    import sys
    if str(cad_auto.revisions.DXF) not in sys.path:
        sys.path.insert(0, str(cad_auto.revisions.DXF))
    from dxf_fixtures import UNITS
    from cad_text import parts
    with TemporaryDirectory() as folder:
        notes = []
        path, doc = cad_auto.read(source, {}, Path(folder), notes)
        # Older drawings can have ASCII layer names and Shift-JIS room text.
        if doc.dxfversion < "AC1021" and doc.encoding.lower() != "cp932":
            with path.open("rb") as stream:
                raw = stream.read(16 * 1024 * 1024)
            jp = raw.decode("cp932", errors="replace")
            terms = re.findall("会議室|事務室|廊下|楽屋|ホール|階段|舞台|便所|機械室|倉庫", jp)
            if len(terms) >= 3 and len(set(terms)) >= 2 and jp.count("\ufffd") < 3:
                import ezdxf
                doc = ezdxf.readfile(path, encoding="cp932")
                notes.append("依多處日文房名推斷 CP932，請複核")
        lines, labels, arcs = [], [], []
        sources = []
        instances, owners = [], []
        missing = Counter()
        kinds = Counter()

        def visit(entities, parent="0", depth=0, inherited="other", owner=None):
            for e in entities:
                if len(lines) >= 120000:
                    raise OverflowError("線條過多，需先指定圖面範圍")
                layer = parent if e.dxf.layer == "0" else e.dxf.layer
                kind = category(layer) if inherited == "other" else inherited
                typ = e.dxftype()
                if typ == "INSERT" and depth < 6 and expand:
                    if allow_incomplete and e.block() is None:
                        missing["undefined_inserts"] += 1
                        continue
                    children = e.multi_insert() if e.mcount > 1 else [e]
                    for child in children:
                        block = category(e.dxf.name) if kind == "other" else kind
                        current = None
                        if trace_blocks:
                            current = len(instances)
                            instances.append(dict(parent=owner,definition=e.dxf.name,layer=layer,
                                                  handle=e.dxf.handle))
                        visit(child.virtual_entities(), layer, depth+1, block, current)
                    continue
                if typ in ("TEXT", "MTEXT"):
                    if kind in ("mep", "furniture"):
                        continue
                    value = " ".join(parts(e.plain_text())).strip()
                    value = re.sub(r"[{}]", "", value).strip()
                    if 1 < len(value) <= 65:
                        tag = "title" if TITLE.search(value) else "room" if ROOM.search(value) else ""
                        if tag:
                            labels.append([e.dxf.insert.x,e.dxf.insert.y,tag,value])
                            sources.append(dict(index=len(labels)-1,layer=layer,handle=e.dxf.handle,
                                                origin="block" if depth else "model",entity=typ))
                    continue
                if typ == "ARC" and kind == "other":
                    angle = (e.dxf.end_angle-e.dxf.start_angle)%360
                    if abs(angle-90) < 3:
                        arcs.append([e.dxf.center.x,e.dxf.center.y,e.dxf.radius])
                    continue
                if typ == "LINE":
                    points = [e.dxf.start, e.dxf.end]
                elif typ == "LWPOLYLINE":
                    if e.has_arc:
                        continue
                    points = list(e.vertices_in_wcs())
                    if e.closed:
                        points += points[:1]
                elif typ == "POLYLINE" and e.is_2d_polyline:
                    points = list(e.points())
                    if e.is_closed:
                        points += points[:1]
                else:
                    continue
                name = "wall" if kind=="other" and cad_auto.role(layer)=="wall" else kind
                for p,q in zip(points,points[1:]):
                    if abs(p.z-q.z)<1e-6 and math.hypot(q.x-p.x,q.y-p.y)>1e-7:
                        lines.append([p.x,p.y,q.x,q.y,name,layer])
                        if trace_blocks:
                            owners.append(owner)
                        kinds[name] += 1
        expand = True
        try:
            visit(doc.modelspace())
        except OverflowError:
            expand = False
            lines.clear()
            labels.clear()
            sources.clear()
            instances.clear()
            owners.clear()
            arcs.clear()
            kinds.clear()
            notes.append("圖塊展開超過上限，只檢查模型空間直接線條")
            visit(doc.modelspace())
        if missing:
            notes.append("圖塊定義缺失，僅可診斷線稿，禁用於建模")
        return dict(lines=lines, labels=labels, arcs=arcs, counts=dict(kinds),
                    **(dict(instances=instances,line_owners=owners) if trace_blocks else {}),
                    incomplete=dict(missing),label_sources=sources,
                    scale=UNITS.get(doc.units), notes=notes, evidence=evidence(doc))

def axes(data):
    """Choose the dominant orthogonal frame. Inputs stay in drawing units."""
    rows, votes = [], Counter()
    for x,y,u,v,kind,layer in data["lines"]:
        if kind not in ("wall","other"):
            continue
        length = math.hypot(u-x,v-y)
        angle = math.atan2(v-y,u-x)
        votes[round(math.degrees(angle))%90] += math.sqrt(length)
        rows.append((x,y,u,v,angle,length,kind,layer))
    angle = math.radians(votes.most_common(1)[0][0]) if votes else 0.
    co,si = math.cos(angle),math.sin(angle)
    groups = [set(),set()]
    for x,y,u,v,theta,length,kind,layer in rows:
        if abs(math.sin(2*(theta-angle))) > .035:
            continue
        a,b,c,d = x*co+y*si, y*co-x*si, u*co+v*si, v*co-u*si
        vertical = int(abs(d-b)>abs(c-a))
        if vertical:
            a,b,c,d = b,a,d,c
        groups[vertical].add((round((b+d)/2,6),min(a,c),max(a,c),kind=="wall"))
    return angle,[sorted(g) for g in groups]


def pairs(groups, scale):
    """A candidate must have a long shared run relative to its width."""
    pieces = []
    for vertical, group in enumerate(groups):
        rows = [(h*scale,a*scale,b*scale,wall) for h,a,b,wall in group
                if .6 <= (b-a)*scale <= 65]
        if len(rows)>15000:
            continue
        positions = [p[0] for p in rows]
        for h,a,b,wall in rows:
            start = bisect_right(positions,h+.059)
            stop = bisect_right(positions,h+.421)
            if stop-start>320:
                continue
            for j in range(start,stop):
                h2,c,d,wall2 = rows[j]
                gap = h2-h
                lo,hi = max(a,c),min(b,d)
                length = hi-lo
                if length<max(.65,3.8*gap) or length<.42*min(b-a,d-c):
                    continue
                pieces.append((vertical,lo,hi,h,h2,wall or wall2))
                if len(pieces)>24000:
                    return [],0
    votes = Counter()
    for direction,a,b,h,k,wall in pieces:
        votes[round((k-h)*100)] += min(6,b-a)*(1.5 if wall else 1)
    common = [i for i,v in votes.most_common(6) if v>=2.1]
    kept = []
    for direction,a,b,h,k,wall in pieces:
        if not wall and not any(abs((k-h)*100-i)<1.5 for i in common):
            continue
        if not wall and k-h>.3 and b-a<2.2:
            continue
        kept.append((direction,a,b,h,k))
    if not kept:
        return [],0
    weights = [sum(min(5,b-a) for v,a,b,h,k in kept if v==axis) for axis in (0,1)]
    score = min(weights) * (1+min(1,len(kept)/20))
    return kept, score


def scales(data):
    theta,groups = axes(data)
    options = []
    for scale in dict.fromkeys([data["scale"],1.,.001,.01,.0254,.3048]):
        if not scale:
            continue
        bars,quality = pairs(groups,scale)
        if quality <= 0:
            continue
        arcs = sum(.62<scale*r<1.18 for _,_,r in data["arcs"])
        quality *= (1.6 if scale==data["scale"] else 1) * (1+min(2,arcs/4))
        options.append((quality,scale,bars))
    options.sort(key=lambda x: -x[0])
    return theta,options


def clusters(bars):
    # Build a spatial graph from possible walls, not from every wire and dimension.
    strips = [box(h,a,k,b) if vertical else box(a,h,b,k) for vertical,a,b,h,k in bars]
    if not strips:
        return
    tree = STRtree(strips)
    unseen = set(range(len(bars)))
    while unseen:
        seed = min(unseen)
        unseen.remove(seed)
        members, queue = [seed], [seed]
        while queue:
            idx = queue.pop()
            for j in tree.query(strips[idx],predicate="dwithin",distance=1.25):
                if j in unseen:
                    unseen.remove(j)
                    queue.append(int(j))
                    members.append(int(j))
        if len(members)<5 or len({bars[i][0] for i in members})<2:
            continue
        geom = unary_union([strips[i] for i in members])
        x,y,u,v = geom.bounds
        if min(u-x,v-y)<2.4 or max(u-x,v-y)>130 or (u-x)*(v-y)<12:
            continue
        yield geom,len(members)


def rooms_for(geom, names, radius):
    # Seal short gaps conservatively. Never count a ring inside an island twice.
    closed = geom.buffer(radius,join_style=2).buffer(-radius,join_style=2)
    exterior = box(*geom.bounds).buffer(2, join_style=2)
    free = exterior.difference(closed)
    room_list = []
    for p in getattr(free,"geoms",[free]):
        if p.geom_type!="Polygon" or not p.is_valid or p.intersects(exterior.boundary):
            continue
        if not 1.6<=p.area<=450 or p.buffer(-.46).is_empty or p.area/p.envelope.area<.19:
            continue
        hits = [label for pt,label in names if p.contains(pt)]
        room_list.append((p,hits))
    return room_list


def for_scale(data,theta,scale,bars):
    co,si = math.cos(theta),math.sin(theta)
    result = dict(angle=theta,scale=scale,header_scale=data["scale"],counts=data["counts"],
                  views=[],pair_count=len(bars),notes=data["notes"])
    if not scale:
        return result
    def pt(x,y):
        return Point((x*co+y*si)*scale,(y*co-x*si)*scale)
    texts = [(pt(x,y),tag,value) for x,y,tag,value in data["labels"]]
    swings = [pt(x,y) for x,y,r in data["arcs"] if .58<r*scale<1.32]
    for mass,count in clusters(bars):
        frame = box(*mass.bounds)
        source = data.get("label_sources",[])
        records = [(i,p,t) for i,(p,tag,t) in enumerate(texts) if tag=="room" and frame.covers(p)]
        inside = [(p,t) for i,p,t in records]
        hinges = sum(p.distance(mass)<.35 for p in swings if frame.covers(p))
        options = []
        for radius in (.12,.38,.55,.68,.85):
            parts = rooms_for(mass,inside,radius)
            single = sum(len(labels)==1 for _,labels in parts)
            assigned = sum(len(labels) for _,labels in parts)
            area = sum(p.area for p,_ in parts)
            options.append(((assigned,single,round(area,3)),radius,parts))
        # Do not reward closing a room out of existence to eliminate conflicts.
        score,radius,parts = max(options,key=lambda row:row[0])
        if not 2<=len(parts)<=120:
            continue
        reference = options[0][2]
        audit = []
        for (hits,_,area),rad,cells in options:
            lost = [list(poly.bounds) for poly,_ in reference
                    if not any(q.covers(poly.representative_point()) for q,_ in cells)]
            audit.append(dict(radius=rad,area=area,count=len(cells),missing=len(inside)-hits,
                              lost_contours=lost))
        single = sum(len(labels)==1 for _,labels in parts)
        fraction = sum(p.area for p,_ in parts)/frame.area
        # Require independent evidence local to the view.
        local = Counter(kind for *_,kind in project_lines(data,result,mass.bounds))
        if (local["wall"]+local["other"])/frame.area>22:
            continue
        strong = (local["wall"]>=10 and fraction>=.18 and len(parts)>=3
                  and (data["scale"]==scale or local["mep"]>=20))
        if fraction<.09 or (single<2 and hinges<2 and not strong):
            continue
        result["views"].append(dict(bounds=mass.bounds,pairs=count,arcs=hinges,local_counts=dict(local),
            total_labels=len(inside),radii=audit,
            lost_contours=next(a["lost_contours"] for a in audit if a["radius"]==radius),
            label_records=[dict(source[i] if i<len(source) else {"index":i},x=p.x,y=p.y,text=t)
                           for i,p,t in records],
            unassigned=[i for i,p,t in records if not any(q.contains(p) for q,_ in parts)],
            single=single,coverage=round(fraction,4),radius=radius,
            rooms=[dict(ring=list(p.exterior.coords),holes=[list(r.coords) for r in p.interiors],
                        labels=labels) for p,labels in parts]))
    result["views"].sort(key=lambda v:(-v['single'],-v['arcs']))
    return result

def analyse(data):
    theta,options = scales(data)
    best = for_scale(data,theta,None,[])
    best_score = -1
    for weight,scale,bars in options:
        if len(bars) < 5:
            continue
        result = for_scale(data,theta,scale,bars)
        score = 0.
        for view in result["views"]:
            named = view["single"]
            count = len(view["rooms"])
            score += (4*named+min(4,view["arcs"])*.45+min(count,8)*.16) * min(1,view["coverage"]*3)
        if scale==data["scale"]:
            score *= 1.35
        if score>best_score:
            best = result
            best_score = score
        if scale==data["scale"] and score>=15:
            break
    return best


def project_lines(data, result, frame):
    c,s,scale = math.cos(result["angle"]),math.sin(result["angle"]),result["scale"]
    x,y,u,v = frame
    for a,b,h,k,kind,layer in data["lines"]:
        ax,ay = (c*a+s*b)*scale,(c*b-s*a)*scale
        bx,by = (c*h+s*k)*scale,(c*k-s*h)*scale
        if max(ax,bx)<x or min(ax,bx)>u or max(ay,by)<y or min(ay,by)>v:
            continue
        yield ax,ay,bx,by,kind


def export_view(folder, data, result, view):
    import ezdxf
    x,y,u,v = view["bounds"]
    frame = (x-.4,y-.4,u+.4,v+.4)
    # Local SVG coordinates preserve thin lines on sheets far from the origin.
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {u-x+.8} {v-y+.8}" style="background:white">']
    doc = ezdxf.new("R2010")
    doc.units = 6 if not result["scale_unconfirmed"] else 0
    model = doc.modelspace()
    for label, color in [("TRACE",8),("REF-FILTERED",9),("CANDIDATE",3),("UNNAMED",30),("CONFLICT",1),("VOID",6)]:
        doc.layers.add(label,color=color)
    for r in view["rooms"]:
        n = len(r["labels"])
        layer,color = (("UNNAMED","#f6d39a") if n==0 else
                       ("CANDIDATE","#83d8be") if n==1 else ("CONFLICT","#fa92a2"))
        path = []
        for idx,ring in enumerate([r["ring"]]+r["holes"]):
            path.append("M"+" L".join(f"{a-frame[0]:.7f},{frame[3]-b:.7f}" for a,b in ring)+" Z")
            model.add_lwpolyline(ring[:-1],close=True,dxfattribs={"layer":"VOID" if idx else layer})
        svg.append(f'<path fill-rule="evenodd" d="{" ".join(path)}" fill="{color}"><title>{escape(" / ".join(r["labels"]))}</title></path>')
    clip = box(*frame)
    for a,b,h,k,kind in project_lines(data,result,frame):
        filtered = kind in EXCLUDE
        line = LineString([(a,b),(h,k)]).intersection(clip)
        if line.is_empty or line.geom_type!="LineString" or line.length==0:
            continue
        a,b = line.coords[0]
        h,k = line.coords[-1]
        color = "#bdb9b3" if filtered else "#284254"
        svg.append(f'<path d="M{a-frame[0]:.7f},{frame[3]-b:.7f}L{h-frame[0]:.7f},{frame[3]-k:.7f}" stroke="{color}" stroke-width=".018"/>')
        model.add_line((a,b),(h,k),dxfattribs={"layer":"REF-FILTERED" if filtered else "TRACE"})
    svg.append("</svg>")
    folder.with_suffix(".svg").write_text("".join(svg),"utf8")
    doc.saveas(folder.with_suffix(".dxf"))


def review(source, folder, reason):
    data = extract(source)
    result = analyse(data)
    if not result["views"]:
        return None
    folder.mkdir(parents=True,exist_ok=True)
    scale = result["scale"]
    calibration = result["calibration"] = calibrate(data, result)
    mismatch = calibration["state"] not in ("supported", "header")
    refine(data, result, project_lines)
    result["scale_unconfirmed"] = mismatch
    result["review_only"] = True
    result["reason"] = reason
    summary = calibration["note"] + ("，比例未定，僅供檢查" if mismatch else "，請用已知尺寸複核")
    doc = ['''<!doctype html><html lang="zh-Hant"><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>分圖複核</title><style>body{font:16px/1.65 "Microsoft JhengHei",sans-serif;background:#f1f5f3;margin:3% auto;padding:15px;max-width:1040px;color:#193741}header{background:#163844;color:white;border-radius:14px;padding:22px}h1,h2,p{margin:5px 0}article{background:white;border-radius:14px;padding:22px;margin-top:18px}img{width:100%;max-height:610px;object-fit:contain}a{color:#03665d}b{color:#ffd390}small{color:#51656d}</style>''',
           f'<header><h1>{escape(source.name)}　候選平面複核</h1><p>{escape(reason)}</p><p><b>{summary}。不得直接計入整層面積或熱區。</b></p>',
           '<p>綠色有單一房名線索，橘色無房名，紅色有多個線索。灰線是從找牆步驟排除的參考線。局部可能只涵蓋平面的一部分。</p></header>',
           f'<p>家具線 {data["counts"].get("furniture",0)}　機電線 {data["counts"].get("mep",0)}　標註線 {data["counts"].get("annotation",0)}　<a href="views.json">檢查座標與規則</a></p>']
    doc.extend(f'<p>{escape(s)}</p>' for s in result["notes"])
    for i,view in enumerate(result["views"],1):
        name = f"part-{i:02}"
        export_view(folder/name,data,dict(result,scale_unconfirmed=view["calibration"]["state"]!="supported"),view)
        doc.append(f'<p>局部 {i}　{escape(view["calibration"]["note"])}　未歸屬房名 {len(view["unassigned"])}</p>')
        doc.append(f'<article><h2>局部 {i}　{len(view["rooms"])} 個候選區</h2>'
                   f'<p>單一房名 {view["single"]}　疑似門弧 {view["arcs"]}　待核分隔 {len(view["cuts"])}　<a href="{name}.dxf">另存線稿 DXF</a></p>'
                   f'<a href="{name}.svg"><img loading="lazy" src="{name}.svg" alt="局部 {i}"></a>'
                   '<small>DXF 僅含截取的直線和候選輪廓，方向已校正。原圖文字、圖塊、曲線及尺寸請查原始 CAD。</small></article>')
    (folder/"views.json").write_text(json.dumps(result,ensure_ascii=False,allow_nan=False),"utf8")
    (folder/"index.html").write_text("".join(doc)+"</html>","utf8")
    return dict(views=len(result["views"]),regions=sum(len(v["rooms"]) for v in result["views"]),
                single=sum(v["single"] for v in result["views"]),scale_review=mismatch)


def try_review(source, output, reason):
    import tempfile
    from cad_failure_audit import stage
    from shapely.errors import GEOSException
    from ezdxf import DXFError
    if stage(reason) == "unknown":
        return None, ""
    try:
        output.mkdir(exist_ok=True,parents=True)
        folder = Path(tempfile.mkdtemp(prefix="partial-",dir=output))
        info = review(source,folder,reason)
        if not info:
            folder.rmdir()
            return None, "未找到足夠的平行牆線與房名、門弧證據"
        return info, folder/"index.html"
    except DXFError as exc:
        return None, f"CAD 結構異常，停止此圖複核（{type(exc).__name__}）"
    except (OSError, ValueError, RuntimeError, OverflowError, GEOSException) as exc:
        return None, "分圖檢查未完成 " + str(exc)[:100]
