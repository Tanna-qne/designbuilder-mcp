"""Local plan previews for imported CAD. Only project coordinates, no remote content."""
from collections import defaultdict
from html import escape


def preview(project):
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    from dashboard import table
    groups=defaultdict(list)
    for uid,r in project["rooms"].items():
        g=Polygon(r["polygon_m"],r.get("holes_m") or [])
        groups[r.get("floor") or "单层"].append((uid,r,g))
    parts=['<p>青色为单个房名，黄色为无名或多名。数字对应下表。图形为模型边界，表内面积为原图围合估算值。</p>']
    if project.get("survey"):
        parts=['<p>按同名十字点平移，图中为简化大区，未逐室划分。'
               '<a href="model/survey/registration.csv">配准</a> · <a href="model/survey/areas.csv">面积</a> · '
               '<a href="model/survey/partitions.csv">隔墙线段</a> · <a href="model/survey/openings.csv">门窗清单</a></p>']
        if project["survey"].get("detailed"):
            parts[0]=parts[0].replace("简化大区，未逐室划分",'<a href="model/survey/thermal.csv">推断房间和独立热区</a>')
        if project.get("draft"):
            n=sum("model_id" in r for r in project["survey"]["openings"])
            legacy='' if project.get("cad_review") else '<a href="model/draft/Survey.xml">dsbXML</a> · '
            parts.append(f'<p>高度单元假定 {project["draft"]["height_m"]:g} m，夹层仅局部。实物开口 {n} 个，垂直尺寸为假设。'
                         +legacy+'<a href="model/draft/geometry.json">HBJSON</a></p>')
    elif project.get("draft"):
        legacy='' if project.get("cad_review") else '<a href="model/draft/CAD_Draft.xml">dsbXML</a> · '
        parts.append(f'<p>三维草模 · 假设每层 {project["draft"]["height_m"]:g} m，门窗以开口清单为准。'
                     +legacy+'<a href="model/draft/geometry.json">HBJSON</a></p>')
    for f,rooms in sorted(groups.items()):
        shape=unary_union([g for _,_,g in rooms])
        x,y,u,v=shape.bounds
        size=max(u-x,v-y)
        pad=size*.04
        parts.append(f'<h3>{escape(f)} · {len(rooms)} 区</h3><div class="scroll">'
                     f'<svg viewBox="{x-pad} {-v-pad} {u-x+2*pad} {v-y+2*pad}">')
        if project.get("survey"):
            parts.insert(-1,f'<a href="model/survey/{escape(f)}.dxf">对齐后的分层线图 DXF</a>')
        detail=[]
        for i,(uid,r,g) in enumerate(rooms,1):
            color="#a3dbcf" if len(r.get("labels",[]))==1 else "#f8ce8d"
            d=" ".join("M"+" L".join(f"{a} {-b}" for a,b in ring.coords)+" Z"
                       for ring in (g.exterior,*g.interiors))
            p=g.representative_point()
            parts.append(f'<g><title>{escape(r["name"])}</title><path d="{d}" fill="{color}" fill-rule="evenodd" '
                         f'stroke="#25475a" stroke-width="{size*.0024}"/>'
                         f'<text x="{p.x}" y="{-p.y}" style="font-size:{size*.022}px;font-weight:700" '
                         f'text-anchor="middle" dominant-baseline="middle">{i}</text></g>')
            detail.append([i,r["name"],r["area_m2"],g.area,uid,r.get("hb_id")])
        parts.append('</svg></div>'+table(["图号","房名","图面 m²","模型 m²","项目 ID","三维 ID"],detail,len(detail)))
    return "".join(parts)