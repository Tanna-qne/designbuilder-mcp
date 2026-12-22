"""Evidence and an offline review page for generic CAD, independent of native templates."""
import json
from pathlib import Path
import re
from unicodedata import normalize
from survey_evidence import LABELS
from prep_io import save

WORDS = {
    "bed room":"臥室","master bed room":"臥室","m. bed":"臥室","m.bed":"臥室",
    "double bedroom":"臥室","guest bedroom":"臥室","drawing room":"客廳",
    "bath":"衛浴","bath / wc":"衛浴","bath/wc":"衛浴","living":"客廳","store":"儲藏",
    "dining":"餐廳","dining area":"餐廳","dining room":"餐廳","living cum dining room":"客餐廳",
    "kitchen":"廚房","open kitchen":"廚房","utility":"家務間","puja room":"祈禱室",
    "guard room":"警衛室","server room":"機房","study room":"書房","hr room":"辦公",
    "sala":"客廳","cocina":"廚房","comedor":"餐廳","dormitorio":"臥室","baño":"衛浴",
    "cozinha":"廚房","quarto":"臥室","banheiro":"衛浴","casa de banho":"衛浴",
    "schlafen":"臥室","küche":"廚房","wohnen":"客廳","flur":"走廊","bad":"衛浴",
    "slaapkamer":"臥室","keuken":"廚房","woonkamer":"客廳","badkamer":"衛浴",
    **LABELS, "bed":"臥室", "toilet":"廁所", "store room":"儲藏", "living room":"客廳", "meeting":"會議", "conference":"會議", "会议":"會議", "會議":"會議",
    "open plan office":"辦公", "open office":"辦公", "open space":"開放空間",
    "soggiorno-pranzo":"客餐廳", "cucina":"廚房", "disimpegno":"走廊", "rip.":"儲藏",
    "bagno":"衛浴", "camera matrimoniale":"臥室", "camera":"臥室", "bedroom":"臥室",
    "primary bedroom":"臥室", "master bedroom":"臥室", "卧室":"臥室", "臥室":"臥室",
    "sleeping room":"臥室", "guest room":"客房", "客房":"客房", "sales area":"零售",
    "retail":"零售", "商铺":"零售", "商鋪":"零售", "toilets":"廁所", "卫生间":"廁所",
    "机房":"機房", "機房":"機房", "廁所":"廁所", "厕所":"廁所", "浴室":"衛浴",
    "トイレ":"廁所", "洗面室":"盥洗室", "キッチン":"廚房", "和室":"和室", "洋室":"洋室",
    "ld":"客餐廳", "玄関":"入口", "ホール":"大廳", "廊下":"走廊", "寝室":"臥室",
    "押入":"儲藏", "物入":"儲藏", "クロゼット":"儲藏", "家事室":"家務間",
    "closet":"儲藏", "linen":"儲藏", "bathroom":"衛浴", "primary bath":"衛浴",
    "hall bath":"衛浴", "hall":"廳道", "hallway":"走廊", "garage":"車庫",
    "走廊":"走廊", "楼梯间":"樓梯", "樓梯間":"樓梯", "樓梯":"樓梯", "楼梯":"樓梯",
    "储藏室":"儲藏", "儲藏室":"儲藏", "stair":"樓梯", "staircase":"樓梯"
}
TEMPLATES = {"辦公":["Office - enclosed","Office - open plan"],"走廊":["Corridor"],
             "會議":["Conference/meeting"],"機房":["Electrical/mechanical"],
             "樓梯":["Stairwell"],"儲藏":["Storage"],"廁所":["Restroom"],
             "大廳":["Lobby"],"廚房":["Food preparation"],"茶水間":["Break room/pantry"]}


def hint(room):
    from cad_text import parts
    labels = list(dict.fromkeys(s for raw in room.get("labels",[]) for s in parts(raw)))
    choices = set()
    for raw in labels:
        text = normalize("NFKC",raw).casefold().strip()
        text = re.sub(r"\s*[-_ ]?\d+[a-z]?$","",text).strip()
        if text in WORDS:
            choices.add(WORDS[text])
    blocks = room.get("counts",{})
    symbols = {use for k,use in (("wc","廁所"),("urinal","廁所"),("desk","辦公"),
                                  ("table","會議"),("rack","機房")) if blocks.get(k)}
    conflict = len(choices)>1 or len(labels)>1 or len(symbols)>1 or bool(
        symbols and choices and symbols.isdisjoint(choices) and not (choices=={"衛浴"} and symbols=={"廁所"}))
    candidates = sorted(choices | symbols)
    use = "" if conflict else next(iter(choices or symbols),"")
    status = ("衝突或多名" if conflict else "房名線索" if choices else "僅圖塊線索"
              if symbols else "待判用途" if labels else "缺房名")
    return dict(use=use,status=status,candidates=candidates,labels=labels,blocks=blocks,
                templates=TEMPLATES.get(use,[]))


def report(project,out):
    from shapely.geometry import Polygon
    rows = []
    links = []
    for uid,r in sorted(project["rooms"].items()):
        h = r["cad_hint"]
        a = r["review"]
        g = Polygon(r["polygon_m"],r.get("holes_m",[]))
        point = g.representative_point()
        missing = [title for key,title in (("people","人數"),("voz_l_s","新風"),("installed_w","實裝照明"))
                   if a.get(key) is None]
        if not r.get("schedule"):
            missing.append("時刻表")
        if not r.get("system"):
            missing.append("系統")
        rows.append(dict(id=uid, tag=r.get("plan_id") or uid, floor=r["floor"] or "F01", name=r["name"],
            labels=h["labels"],use=h["use"],state=h["status"], candidates=h["candidates"],blocks=h["blocks"],
            manual=r.get("confirmed",{}).get("space_type") or r.get("space_type") or r.get("use"),
            reviewed=a.get("space_type"), source=r["area_m2"], area=r["model_area_m2"],
            air=a.get("voz_l_s"),people=a.get("people"),light=a.get("installed_w"),missing=missing,
            gem=r.get("gem_id"),hb=r.get("hb_id"), exposure=r.get("wall_exposure"),
            height=r.get("height_m"),z=r.get("level_m",0), adjacent=r.get("adjacent"),
            coords=[list(ring.coords)[:-1] for ring in [g.exterior,*g.interiors]], point=[point.x,point.y]))
    for path,label in [("model/geometry.gem","GEM 草模"),("model/geometry.xml","gbXML"),
                       ("model/draft/geometry.json","HBJSON"),("model/room-map.csv","編號表"),("model/zones.csv","熱區建議"),
                       ("review/room_review.xlsx","人工確認表"),("model/excluded.csv","排除清單"),
                       ("model/openings.csv","門窗明細"),("model/survey/openings.csv","門窗明細"),("model/survey/thermal.csv","內門連通"),
                       ("dashboard.html","詳細檢查")]:
        if (out/path).is_file() or path=="dashboard.html":
            links.append((path,label))
    for d in project["cad_delivery"]["floors"]:
        links.append((d["file"],d["floor"]+" DXF"))
    content = dict(title=project["project"], openings=project.get("survey",{}).get("openings",project.get("cad_openings",[])), rows=rows,links=links, method=project["cad"]["method"],
                   scale=project["cad"]["scale"], basis=project["cad"]["basis"],
                   warnings=project["cad"]["notes"]+[v for k,v in project["issues"] if k in ("CAD","草模","GEM","参数","新风")])
    text = json.dumps(content,ensure_ascii=False,allow_nan=False).replace("<","\\u003c")
    html = Path(__file__).with_name("cad_review.html").read_text(encoding="utf8")
    (out/"rooms.html").write_text(html.replace("__DATA__",text),encoding="utf8")
    save(out/"review"/"cad-review.csv",["房號","圖號","樓層","圖面房名","候選","依據","指定用途","缺項"],
         ([r["id"],r["tag"],r["floor"],r["name"]," / ".join(r["candidates"]),r["state"],r["manual"],
           " / ".join(r["missing"])] for r in rows))
