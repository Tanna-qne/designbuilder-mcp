"""Self-contained, offline floor-by-floor plan and reconciliation."""
from collections import defaultdict
from html import escape
import math
from dashboard import CSS, table


def path(shape, color):
    if shape.is_empty:
        return ""
    if shape.geom_type!="Polygon":
        return "".join(path(p,color) for p in getattr(shape,"geoms",[]))
    contours=[]
    for ring in (shape.exterior,*shape.interiors):
        contours.append("M"+" L".join(f"{x:.5f} {-y:.5f}" for x,y in ring.coords)+" Z")
    return f'<path fill="{color}" fill-rule="evenodd" d="{" ".join(contours)}"/>'


def draw(out,project,plans):
    from shapely.ops import unary_union
    b=project["boundary"]
    a,n,gap,ext,part,pred,res=b["sums"]
    totals=project["area_audit"]
    gross=sum(r[1] for r in totals) if totals else a
    measured=sum(r[2] for r in totals) if totals else n
    diff=gross-measured
    origin="逐层汇总表" if totals else "逐区几何"
    sections=defaultdict(list)
    for row,poly,clear,net in plans:
        sections[row[0]].append((row,poly,clear,net))
    out_html=['<!doctype html><html lang="zh-CN"><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">',
        '<title>轮廓与净面积核对</title><style>',CSS,
        'svg text{font-weight:700;text-anchor:middle;dominant-baseline:central;fill:#154346}'
        'svg g:hover path:last-of-type{fill:#fbe78e}section:target{outline:2px solid #178e84}'
        'td,th{text-align:right}td:nth-child(2){text-align:left}nav a{padding:4px}nav{gap:8px}'
        'b.dot{display:inline-block;width:14px;height:14px;border-radius:3px;vertical-align:middle}</style>',
        f'<main id="top"><header><small>离线核对　/　{escape(project["project"])}　/　{len(sections)} 层 · {len(plans)} 区</small>',
        f'<h1>轮廓与回读相差 {diff/gross:.2%}</h1>',
        f'<p>{origin}的轮廓为 {gross:,.3f} m²，DesignBuilder 回读为 {measured:,.3f} m²，差额 {diff:,.3f} m²。</p>',
        '<div class="cards">']
    for title,value in (("估算外墙占地",ext),("估算隔墙占地",part),("估算净面积",pred),("估算净面积 − 回读",res)):
        out_html.append(f'<div>{title}<b>{value:,.3f} m²</b></div>')
    out_html.append('</div></header><nav><a href="dashboard.html">返回看板</a>')
    keys=sorted(sections,key=lambda k:(k!="F02",k))
    for j,k in enumerate(keys):
        out_html.append(f'<a href="#floor{j}">{escape(k)}</a>')
    out_html.append(f'<a href="#total">全楼明细</a></nav><section><h2>墙体占地如何计算</h2>'
        f'<p>对每个房间按外墙全厚 {1000*b["external"]:g} mm 向内扣除。隔墙按厚度 {1000*b["partition"]:g} mm 的一半分到两侧，重合处只扣一次。墙厚来自本项目 XML。图中为估算边界，未改动原模型。</p>'
        f'<p>按未舍入轮廓合计 {a:,.6f} m²。逐区绝对残差合计 {b["absolute_residual"]:.3f} m²，最大 {abs(b["largest"][0][-1]):.4f} m²。墙端与转角采用几何近似，未验证软件内部的交接规则。</p></section>')
    for j,k in enumerate(keys):
        group=sections[k]
        shape=unary_union([poly for _,poly,_,_ in group])
        l,bottom,r,t=shape.bounds
        void=sum(type(poly)(poly.exterior).area-poly.area for poly in getattr(shape,"geoms",[shape]))
        sums=list(map(math.fsum,zip(*(row[2:] for row,*_ in group))))
        out_html.append(f'<section id="floor{j}"><h2>{escape(k)}　·　{len(group)} 区</h2>'
            f'<p>轮廓 {sums[0]:.3f} m²　｜　回读 {sums[1]:.3f} m²　｜　已排除内洞 {void:.3f} m²　｜　残差 {sums[-1]:+.3f} m²</p>'
            '<p><b class="dot" style="background:#b95b32"></b> 外墙　<b class="dot" style="background:#eab965"></b> 隔墙　'
            '<b class="dot" style="background:#b9e4db"></b> 估算净面积　<b class="dot" style="background:#b8cff4"></b> 无外墙的内区　·　编号对应下表</p>'
            f'<div class="scroll"><svg viewBox="{l-.4} {-t-.4} {r-l+.8} {t-bottom+.8}">')
        detail=[]
        for i,(row,poly,clear,net) in enumerate(group,1):
            uid=row[1]
            rec=project["rooms"][uid]
            color="#b9e4db" if rec["walls"] else "#b8cff4"
            out_html.append(f'<g><title>{escape(uid)} · DB {row[3]:.3f} m²</title>'+
                path(poly,"#b95b32")+path(clear,"#eab965")+path(net,color))
            point=net.representative_point() if not net.is_empty else poly.representative_point()
            out_html.append(f'<text style="font-size:{(r-l)/80:g}px" x="{point.x}" y="{-point.y}">{i}</text></g>')
            detail.append([i,uid,rec.get("use"),*row[2:]])
        out_html.append('</svg></div>'+table(["编号","热区","用途",*b["columns"]],detail,len(detail))+
                        '<a href="#top">返回楼层选择 ↑</a></section>')
    out_html.append('<section id="total"><h2>全楼明细　·　m²</h2>'+
                    table(["楼层",*b["columns"]],[*b["floors"],["合计",*b["sums"]]],len(sections)+1)+
                    '<a href="model/boundary_rooms.csv">逐区 CSV</a>　<a href="model/boundary_floors.csv">逐层 CSV</a></section></main></html>')
    (out/"area-audit.html").write_text("".join(out_html),encoding="utf8")
