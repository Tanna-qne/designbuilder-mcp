"""Report with inline SVG. Runs from disk with scripts and networking disabled."""
from html import escape
from math import ceil
from statistics import mean
import airloads
import facade
import peaks

CSS = """
*{box-sizing:border-box}body{margin:0;background:#edf2f3;color:#16354a;font:15px/1.65 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:1190px;padding:32px 24px;margin:auto}header{background:#123248;color:#fff;padding:32px;border-radius:14px}
h1{font-size:32px;margin:8px 0}h2{font-size:21px;margin:0 0 12px}h3{font-size:16px;margin:20px 0 8px}
header small{letter-spacing:.14em;color:#90e2cf}header p{color:#d6e6ee}nav{display:flex;flex-wrap:wrap;gap:16px;padding:16px 2px}
a,summary{color:#007169;font-weight:650}section{background:white;border-radius:12px;padding:24px;margin-bottom:16px;border:1px solid #dae5e7}
p{margin:6px 0 12px;color:#526875}summary{cursor:pointer;padding:8px 0}
.cards{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));margin:18px 0 0}
.cards div{background:#20455b;padding:14px;border-radius:7px;color:#c8dde6}.cards b{display:block;font-size:24px;color:white}
.scroll{overflow:auto}table{border-collapse:collapse;font-variant-numeric:tabular-nums;font-size:14px;width:100%}
td,th{padding:8px 10px;text-align:left;border-bottom:1px solid #e8efef;white-space:nowrap}
th{color:#245368;background:#eaf3f4}tr:hover{background:#f6f1df}td:last-child{white-space:normal;min-width:95px}
svg{width:100%;height:auto;display:block;min-width:610px}svg text{font-size:12px;fill:#41596b}
svg rect:hover{stroke:#d36b32;stroke-width:1.5}i{display:inline-block;height:10px;width:18px}
@media(max-width:650px){main{padding:12px}section,header{padding:16px}h1{font-size:24px}}
@media print{nav{display:none}main{padding:0}section{break-inside:avoid}.scroll{overflow:visible}svg{min-width:0}td,th{white-space:normal;font-size:10px;padding:3px}body{print-color-adjust:exact}}
"""
TEAL, GOLD = "#087f79","#d97535"


def fmt(v):
    if v is None or v=="":
        return "—"
    if isinstance(v,float):
        return f"{v:,.3f}".rstrip("0").rstrip(".")
    return escape(str(v))


def pct(v):
    return "—" if v is None else f"{v:.2%}"


def table(names, rows, limit=40):
    lines = ['<div class="scroll"><table><thead><tr>',*[f'<th>{fmt(s)}</th>' for s in names],'</tr></thead><tbody>']
    for r in rows[:limit]:
        lines.append("<tr>"+"".join(f'<td>{fmt(v)}</td>' for v in r)+"</tr>")
    lines.append('</tbody></table></div>')
    if len(rows)>limit:
        lines.append(f"<p>显示前 {limit} 条，共 {len(rows)} 条。完整内容见对应 CSV。</p>")
    return "".join(lines)


def svg(content, height=230):
    return f'<div class="scroll"><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 {height}">{"".join(content)}</svg></div>'


def label(x,y,s):
    return f'<text x="{x}" y="{y}">{fmt(s)}</text>'


def heat(times,values):
    first = times[0].date()
    days = (times[-1].date()-first).days+1
    dx = 925/days
    colors = ["#e4f1f2","#c3e3e1","#81c9be","#40aaa4","#187e83","#105570","#ec964c","#bb5028"]
    top = max(values) or 1
    parts = [label(9,26+8*h,f"{h:02} h") for h in range(0,24,4)]
    last = -55
    for t,v in zip(times,values):
        x = 49+(t.date()-first).days*dx
        if (t==times[0] or t.day==1 and t.hour==0) and x-last>49:
            parts.append(label(x,14,t.strftime("%m/%d")))
            last=x
        c = colors[min(7,int(8*v/top))]
        parts.append(f'<rect x="{x:.2f}" y="{20+t.hour*8}" width="{dx:.3f}" height="8" fill="{c}"><title>{t:%Y-%m-%d %H:%M} · {v:g} kWh</title></rect>')
    ramp = "".join(f'<i style="background:{c}"></i>' for c in colors)
    return svg(parts,217)+f'<p>0　{ramp}　{max(values):,.2f} kWh　　横向为日期，纵向为小时。悬停可看具体读数。</p>'


def graph(series, duration=False):
    top = max(v for _,a in series for _,v in a) or 1
    count = len(series[0][1])
    parts = []
    for i in range(5):
        y = 190-40*i
        parts.extend([f'<path d="M68 {y}H975" stroke="#d8e5e6"/>',label(4,y+4,f"{top*i/4:.2f}")])
    for idx,(name,items) in enumerate(series):
        color = (TEAL,GOLD)[idx]
        parts.append(label(82+idx*175,15,name))
        parts.append(f'<circle cx="{72+idx*175}" cy="10" r="5" fill="{color}"/>')
        if duration:
            points=[]
            for i,(hour,val) in enumerate(items):
                x = 68+i/max(1,count-1)*907
                y = 190-val/top*160
                points.append(f"{x:.2f},{y:.2f}")
                if i % max(1,count//100)==0 or i==count-1:
                    parts.append(f'<circle cx="{x}" cy="{y}" r="3" fill="{color}"><title>第 {hour} 小时 · {val:g} kW</title></circle>')
            parts.append(f'<polyline fill="none" stroke="{color}" stroke-width="2" points="{" ".join(points)}"/>')
            if not idx:
                for i in sorted({round(n*(count-1)/4) for n in range(5)}):
                    parts.append(label(61+890*i/max(1,count-1),212,str(i+1)))
        else:
            step = 907/count
            width = min(58,step*.72)/len(series)
            for i,(m,v) in enumerate(items):
                mid = 68+step*(i+.5)
                x = mid-width*len(series)/2+idx*width
                height = 160*v/top
                parts.append(f'<rect x="{x}" y="{190-height}" width="{width-.6}" height="{height}" fill="{color}"><title>{fmt(m)} · {v:g}</title></rect>')
                if not idx:
                    parts.append(label(mid-10,212,m))
    return svg(parts)


def psych(pair):
    p = pair[0][4]
    lo = max(-60,min(0,int(min(r[2] for r in pair))-6))
    hi = min(70,max(40,ceil(max(r[2] for r in pair))+5))
    top = max(25,ceil(max(r[5] for r in pair)*1.25))
    def x(t):
        return 62+890*(t-lo)/(hi-lo)
    def y(w):
        return 235-198*w/top
    parts = [label(6,15,f"含湿量 g/kg　·　{p:g} kPa　·　相对湿度 20%、40%、60%、80%、100%"), label(815,282,"干球温度 °C")]
    for i in range(6):
        h = y(i*top/5)
        parts += [label(9,h+4,round(i*top/5,2)), f'<path d="M62 {h}H952" stroke="#e2eaec"/>']
        t = lo+(hi-lo)*i/5
        parts += [label(x(t)-8,255,round(t,2)), f'<path d="M{x(t)} 37V235" stroke="#e2eaec"/>']
    # Dashed constant enthalpy guides clipped to the unsaturated region.
    span = 1.006*(hi-lo)+(2501+1.86*hi)*top/1000
    step = next(k for k in [5,10,20,25,50,100,200,500,1000,2000] if span/k <= 14)
    for h in range(ceil(1.006*lo/step)*step,ceil(1.006*lo+span)+1,step):
        points=[]
        for i in range(301):
            t = lo+(hi-lo)*i/300
            w = (h-1.006*t)*1000/(2501+1.86*t)
            ps=airloads.saturation(t)
            if 0<=w<=min(top,621.945*ps/(p*1000-ps)):
                points.append(f"{x(t):.2f},{y(w):.2f}")
        if len(points)>1:
            parts.append(f'<polyline fill="none" stroke="#b7a684" stroke-dasharray="4 4" points="{" ".join(points)}"><title>焓 {h} kJ/kg</title></polyline>')
    for rh in (20,40,60,80,100):
        points = []
        for i in range(301):
            t = lo+(hi-lo)*i/300
            w = airloads.state(t,rh,p)[3]
            if w<=top:
                points.append(f"{x(t):.2f},{y(w):.2f}")
        tone = "#246887" if rh==100 else "#8db1be"
        parts.append(f'<polyline fill="none" stroke="{tone}" stroke-width="1.6" points="{" ".join(points)}"><title>RH {rh}%</title></polyline>')
    for r,tone in zip(pair,[GOLD,TEAL]):
        parts.append(f'<circle cx="{x(r[2])}" cy="{y(r[5])}" r="6" fill="{tone}"><title>{r[1]} {r[2]:g} °C RH {r[3]:g}%</title></circle>')
    return svg(parts,290)


def write(dest, data):
    sections, cards = [], []
    def add(title, content):
        sections.append((title,content))
    demo = data["demo"]
    review = data.get("review",{})
    if "energy" in data:
        groups, times, values, corr = data["energy"]
        cards.extend([("基准用电 · kWh",fmt(review["cases"][0][1])),("异常时段",len(review["alerts"]))])
        add("逐时用电",f'<p>{fmt(review["period"])} · 逐时电量与干球温度相关系数 {fmt(corr)}。无气象或序列恒定时留空。</p>'+
            heat(times,values)+table(["时段","记录小时数","平均 kWh/h","合计 kWh"],groups)+
            '<p>周末按星期划分，使用时段按 occupied 划分，两组统计有重叠。</p>')
        add("节电方案",graph([("基准月用电 kWh",[(r[0],r[1]) for r in review["monthly"]])])+
            table(["方案","用电 kWh","节电 kWh","节电率","小时最大用电 kWh","首次峰值"],
                  [[*r[:3],pct(r[3]),*r[4:]] for r in review["cases"]])+
            "<h3>优先复核</h3>"+(table(["时刻","原表行","状态","用电 kWh","同组中位数","建议"],review["alerts"],10)
                                if review["alerts"] else "<p>已启用的规则未触发报警。</p>"))
    if "peaks" in data:
        heads,curves,monthly = data["peaks"]
        for r in heads:
            if r[1]=="全部输入房间":
                cards.append((r[0]+"负荷同时峰值 · kW",fmt(r[3])))
        add("同时峰值","<p>同一小时逐房间求和，再取最大值。分系统行只覆盖清单中已明确归属且有数据的房间。</p>"+
            table(peaks.LABELS,heads)+
            "<h3>负荷持续曲线</h3><p>横轴为从高到低的小时排序，冷、热分别排序。纵轴为 kW。</p>"+
            graph([(k+"负荷 kW", list(enumerate(vals,1))) for k,vals in curves],True)+
            "<h3>分月同时峰值</h3>"+graph([(k+"负荷 kW",[(str(m)+"月",v) for m,v in seq]) for k,seq in monthly.items()]))
    if review.get("rooms"):
        rooms = sorted(review["rooms"],key=lambda r:-(r[6] if r[6] is not None else -1))
        add("房间设计负荷","<p>按输入的单位面积设计冷负荷降序。与逐时模拟峰值分开核对。</p>"+
            table(["编号","房名","冷 W/m²","热 W/m²","复核建议"],[[r[0],r[1],*r[6:]] for r in rooms]))
    if "facade" in data:
        cards.append(("加权窗墙比",pct(data["facade"][-1][-1])))
        add("朝向与窗墙比",table(["朝向","毛墙面积 m²","窗面积 m²","窗墙比"],
                             [[*r[:3],pct(r[3])] for r in data["facade"]]))
    if "zones" in data:
        rows=data["zones"]
        add("热区划分建议",f'<p>{len(rows)} 个房间 · {len(set(r[7] for r in rows))} 个候选热区。需人工核对控制点、内热和边界。</p>'+
            table(facade.ZONE,rows))
    if "air" in data:
        states, loads=data["air"]
        parts=['<p>室外到室内目标状态。正为需移除的热量，负为需补充的热量。按室外实际体积流量计算，未计热回收。</p>',
               table(airloads.LOAD,loads),'<h3>焓湿图</h3><p>橙色为室外，绿色为室内。虚线为等焓线，实线为相对湿度曲线。露点低于冰点时采用霜点。展开各工况查看。</p>']
        for i,load in enumerate(loads[:10]):
            pair=states[i*2:i*2+2]
            parts.append(('<details open>' if i==0 else '<details>')+f'<summary>{fmt(load[0])}</summary>'+
                         psych(pair)+table(airloads.STATE,pair)+'</details>')
        if len(loads)>10:
            parts.append("<p>图示前 10 个工况，全部工况数据见 air_states.csv。</p>")
        add("新风负荷","".join(parts))
    project=data.get("project",{})
    if project.get("cad"):
        from cad_view import preview as plan_preview
        add("分层平面",plan_preview(project))
        c=project["cad"]
        method="闭合轮廓" if c["method"]=="closed" else "测绘图配准" if c["method"]=="survey" else "墙线围合"
        add("CAD 识别",f'<p>{method} · {len(project["rooms"])} 个候选区 · {c["omitted"]} 个排除轮廓 · {c["scale"]:g} m/单位 · {fmt(c["encoding"])}</p>'+
            table(["图层用途","图层"],[[k,", ".join(v)] for k,v in c["layers"].items() if v])+
            table(["核对事项"],[[s] for s in c["notes"]]))
    if project.get("coverage"):
        add("模块明细",table(["模块","状态","输出或所需条件"],project["coverage"]))
    if project.get("boundary"):
        b=project["boundary"]
        a,n,d,ex,part,pred,rem=b["sums"]
        add("墙厚与净面积",f'<p>轮廓 {a:,.3f} ㎡，DB 回读 {n:,.3f} ㎡。按外墙 {b["external"]*1000:g} mm 全厚向内、'
            f'隔墙 {b["partition"]*1000:g} mm 各侧一半，估算净面积 {pred:,.3f} ㎡。'
            f'估算减回读 {rem:+.3f} ㎡。绝对残差合计 {b["absolute_residual"]:.3f} ㎡。</p>'+
            table(["楼层",*b["columns"]],b["floors"])+
            '<p>按热区外墙线段截平端部并合并墙带，扣除隔墙时只计未重合部分。转角和墙段交接仍需核对。</p>')
    if project.get("issues"):
        from collections import Counter
        grouped=Counter(msg for _,msg in project["issues"])
        add("待复核",table(["复核事项","条数"],grouped.most_common())+
            '<p><a href="issues.csv">展开完整清单（含文件和房号）</a></p>')
    if project.get("area_audit"):
        add("面积核对",table(["楼层","轮廓 m²","回读 m²","差额 m²","比例"],project["area_audit"]))
    files = [("rooms.html","房间与三维草模"),("model/geometry.gem","GEM 草模"),("model/room-map.csv","CAD 编号映射"),("review/activity.html","用途及负荷试算"),("model/cad_check.csv","CAD 面积标注"),("model/excluded.csv","排除轮廓"),
             ("model/draft/CAD_Draft.xml","dsbXML 草模"),("model/draft/geometry.json","HB 草模"),
             ("model/draft_error.txt","几何诊断"),("area-audit.html","面积分解图"),("coverage.csv","模块明细"),("model/boundary_rooms.csv","逐区墙厚"),("model/boundary_floors.csv","逐层墙厚"),
             ("model/u_values.csv","构件传热系数"),("model/assembly_layers.csv","材料明细"),("manifest.csv","输入清单"),("issues.csv","复核事项"),("project.json","项目数据"),
             ("review/room_review.xlsx","房间确认及照明新风"),("parameters.csv","参数映射"),
             ("review/native_inputs.csv","原生模板对照"),("model/geometry.xml","gbXML 几何"),
             ("model/hb_walls.csv","外墙与开口"),("conversions.csv","单位和时间"),
             ("model/report.html","建模复核单"),("model/schedule.csv","逐时时刻表"),
             ("model/walls_candidate.csv","候选外墙"),("model/zones_candidate.csv","候选分区"),
             ("model/zones.csv","热区建议"),("loads/peaks.csv","峰值表"),
             ("review/建筑能耗复核.xlsx","Excel 复核表")]
    links = "　".join(f'<a href="{path}">{title}</a>' for path,title in files if (dest/path).is_file())
    add("运行记录",'<p>'+links+'</p>'+table(["步骤","处理结果"],data["log"])+
        "<p>完整数据见同目录 CSV 和已生成的报告。模型参数与异常提示需工程复核，脚本没有执行建筑能耗仿真。</p>")
    tag = "合成数据 · 练习用" if demo else "本地数据 · 初步复核"
    pieces=['<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">',
            '<title>建筑性能复核</title><style>',CSS,'</style></head><body><main id="top">',
            f'<header><small>建筑性能　/　{tag}</small><h1>建模与运行复核</h1><p>{fmt(data["scope"])}</p>']
    if cards:
        pieces.append('<div class="cards">'+"".join(f'<div>{label}<b>{v}</b></div>' for label,v in cards)+'</div>')
    pieces.append('</header><nav>'+"".join(f'<a href="#s{i}">{title}</a>' for i,(title,_) in enumerate(sections))+'</nav>')
    for i,(title,body) in enumerate(sections):
        pieces.append(f'<section id="s{i}"><h2>{title}</h2>{body}</section>')
    pieces.append('<a href="#top">回到顶部 ↑</a></main></body></html>')
    (dest/"dashboard.html").write_text("".join(pieces),encoding="utf-8")