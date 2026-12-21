"""Self-contained plan and loads viewer. Treat all drawing data as text."""
import json


def render(path, rows, rooms):
    from shapely.geometry import Polygon
    data = []
    for row in rows:
        points = rooms[row["id"]]["polygon_m"]
        pt = Polygon(points).representative_point()
        data.append(dict(row, points=[[round(x, 4), round(-y, 4)] for x, y in points],
                         center=[pt.x, -pt.y]))
    content = json.dumps(data, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
    path.write_text(PAGE.replace("__DATA__", content), encoding="utf8")


PAGE = """<!doctype html><html lang="zh-Hant"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>逐室用途與負荷試算</title>
<style>
*{box-sizing:border-box}body{margin:auto;max-width:1300px;background:#f1f5f6;color:#19333c;
font:15px/1.6 system-ui,'Microsoft JhengHei';padding:2vw}h1{font-size:26px;margin:0}
header,nav{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin:12px 0}
header a{margin-left:auto}a{color:#006961}button{border:1px solid #bed3d8;padding:7px 18px;
background:white;border-radius:6px;cursor:pointer}button.on{background:#18485b;color:white}
main{display:grid;grid-template-columns:1.8fr 1fr;gap:15px}
article,aside,section{background:white;border:1px solid #dde6e9;border-radius:10px;padding:16px}
aside{overflow-wrap:anywhere}section{margin-top:15px;overflow:auto}
svg{width:100%;height:415px}polygon{stroke:#536d78;stroke-width:1.3;vector-effect:non-scaling-stroke;
cursor:pointer;fill:#e0e6ea}.ready{fill:#89d9c2}.risk{fill:#ffcc8c}
polygon.on,polygon:hover{fill:#ffec83;stroke:#0d435a;stroke-width:3}text{pointer-events:none;text-anchor:middle;
dominant-baseline:middle;fill:#09394b;font-weight:bold}h2{font-size:20px;margin:0}
dl{display:grid;grid-template-columns:1fr 1fr;gap:6px}dd{font-size:19px;margin:0;font-weight:bold}
small,dt{color:#48646e}p{margin:8px 0}table{width:100%;border-collapse:collapse;white-space:nowrap}
th,td{text-align:right;padding:7px 10px;border-bottom:1px solid #e6ecef}tr{cursor:pointer}
tr.on,tr:hover{background:#fff4c9}td:first-child,th:first-child{text-align:left}
@media(max-width:760px){main{grid-template-columns:1fr}svg{height:330px}}
</style>
<header><h1>逐室用途與負荷試算</h1><strong id="stats"></strong>
<a href="activity.csv">逐室明細 CSV</a><a href="room_review.xlsx">設計覆核表</a></header>
<p>本機 DesignBuilder 範本情境，未寫入模型。數字只供比對，缺項保留空白。新風按人數和面積兩項相加再除以 Ez，未計系統級進風或排風。</p>
<nav id="tabs"></nav><main><article>
<small>綠色為範本試算　灰色待確認　橙色為潔具跨界　黃色為選取房間</small>
<svg id="map" aria-label="熱區平面"></svg></article>
<aside id="detail"></aside></main>
<section><table><thead><tr><th>熱區</th><th>用途線索</th><th>m²</th><th>等效人數</th>
<th>新風 L/s</th><th>照明 W</th><th>設備 W</th><th>狀態</th></tr></thead><tbody id="list"></tbody></table></section>
<script>
const data=__DATA__;
const get=id=>document.getElementById(id), fmt=x=>x==null?'—':x.toFixed(2);
const make=(parent,tag,value)=>{const el=document.createElement(tag);el.textContent=value;parent.append(el);return el};
const svg=(tag,attrs)=>{const el=document.createElementNS('http://www.w3.org/2000/svg',tag);
for(const k in attrs)el.setAttribute(k,attrs[k]);get('map').append(el);return el};
const ready=data.filter(r=>r.air!=null);
get('stats').textContent=ready.length+' / '+data.length+' 間已試算，涵蓋 '+fmt(ready.reduce((a,r)=>a+r.area,0))+' m²';
const links=new Map();
function select(r){
 for(const [item,els] of links)for(const el of els)el.classList.toggle('on',item===r);
 const d=get('detail');d.replaceChildren();
 make(d,'h2',r.id+' · '+(r.use||r.guess||'待確認'));
 make(d,'p',r.status+' ｜ '+fmt(r.area)+' m² · '+r.basis);
 make(d,'small','原生區名 '+(r.native||'未提供')+' ｜ '+r.source);
 const grid=make(d,'dl','');
 for(const [title,k] of [['人員密度 人/m²','density'],['等效人數','people'],['新風 L/s','air'],['新風 m³/h','flow'],['照明 W','lighting'],['設備 W','equipment']]){
 const box=make(grid,'div','');make(box,'dt',title);make(box,'dd',fmt(r[k]))}
 if(r.air!=null)make(d,'small','每人 '+fmt(r.rp)+' L/s · 每 m² '+fmt(r.ra)+' L/s · Ez '+fmt(r.ez));
 for(const [key,t] of [['label','文字'],['fixtures','潔具'],['boundary','跨界'],['steps','踏步'],['components','設備 W/m²'],['note','核對']])
 if(r[key])make(d,'p',t+'　'+r[key]);
 if(r.air!=null)make(d,'small',r.activity_name+' · '+r.activity_source+' ｜ '+r.light_name+' · '+r.light_source)
}
function show(floor){
 const rooms=data.filter(r=>r.floor===floor), pts=rooms.flatMap(r=>r.points);
 const xs=pts.map(p=>p[0]),ys=pts.map(p=>p[1]),x=Math.min(...xs),y=Math.min(...ys);
 const w=Math.max(...xs)-x,h=Math.max(...ys)-y;
 links.clear();get('list').replaceChildren();get('map').replaceChildren();
 get('map').setAttribute('viewBox',[x-.3,y-.3,w+.6,h+.6].join(' '));
 for(const b of get('tabs').children)b.classList.toggle('on',b.dataset.floor===floor);
 for(const r of rooms){
 const p=svg('polygon',{points:r.points.map(v=>v.join(',')).join(' '),class:r.boundary?'risk':r.air!=null?'ready':''});
 const tr=make(get('list'),'tr','');links.set(r,[p,tr]);p.onclick=tr.onclick=()=>select(r);
 for(const cell of [r.id,r.guess||'—',fmt(r.area),fmt(r.people),fmt(r.air),fmt(r.lighting),fmt(r.equipment),r.status])make(tr,'td',cell);
 }
 for(const r of rooms)svg('text',{x:r.center[0],y:r.center[1],'font-size':Math.min(.55,Math.max(w,h)/42)}).textContent=r.id.split('_').pop();
 select(rooms.find(r=>r.boundary)||rooms.find(r=>r.air!=null)||rooms[0])
}
const floors=[...new Set(data.map(r=>r.floor))];
for(const f of floors){const b=make(get('tabs'),'button',({G:'地面層 G',M:'夾層 M',L1:'上層 L1'})[f]||f);
 b.dataset.floor=f;b.onclick=()=>show(f)}
show(floors.includes('L1')?'L1':floors[0]);
</script></html>"""
