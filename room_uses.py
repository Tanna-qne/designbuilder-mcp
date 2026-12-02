"""判斷每個熱區的用途: 大模型看房間名稱(任何語言、縮寫)與面積, 先推斷建築類型再逐間歸類; 沒有 API 金鑰時用關鍵字規則。

    python room_uses.py 模型_zones.json [--offline] [--set "A104 Bathroom 1=廁所" ...]

沒有 API 金鑰時, 讓正在對話的 AI(Claude、DeepSeek Harness 等 MCP 用戶端)自己判斷, 它本身就是大模型:
    python room_uses.py 模型_zones.json --prompt                  # 印出提示詞(用途清單、規則、熱區表)
    (AI 依提示詞寫出回答 JSON, 存成 uses.json)
    python room_uses.py 模型_zones.json --uses-file uses.json     # 套用; 來源記為 agent

用途清單與 DB 流程相同(dblibrary.SPACE_TYPES 的 25 種), 另加「無空調」(閣樓、管道間等); 結果寫回 zones.json 的每個熱區:
use(用途)、program(honeybee 用途範本)、use_reason(判斷理由)、use_source(llm / keyword / manual)。
hb_simulate.py --zones 會照這些用途套範本, 無空調的熱區拿掉空調。

大模型用 OpenAI 相容的介面(只用標準函式庫), 環境變數:
    DBMCP_LLM_API_KEY  或 DEEPSEEK_API_KEY      金鑰(沒有就用關鍵字規則)
    DBMCP_LLM_BASE_URL  預設 https://api.deepseek.com
    DBMCP_LLM_MODEL     預設 deepseek-chat
送出去的只有房間名稱、樓層、面積、窗數, 不含路徑與幾何。
"""
import argparse
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

# 用途 → (honeybee 2019 用途範本, 給大模型看的說明)。用途名稱與 dblibrary.SPACE_TYPES 一致, DB 流程可直接用
USES = {
    "辦公": ("2019::MediumOffice::OpenOffice", "office, workroom, study in an office building"),
    "會議": ("2019::MediumOffice::Conference", "meeting / conference / multipurpose room"),
    "大廳": ("2019::MediumOffice::Lobby", "main entrance lobby of a non-residential building"),
    "接待": ("2019::MediumOffice::Lobby", "reception area"),
    "走廊": ("2019::MediumOffice::Corridor", "corridor or hallway in a non-residential or shared residential area"),
    "樓梯": ("2019::MediumOffice::Stair", "stairwell in a non-residential or shared residential area"),
    "茶水間": ("2019::MediumOffice::Breakroom", "break room / pantry in an office"),
    "儲藏": ("2019::MediumOffice::Storage", "storage room in a non-residential building"),
    "廁所": ("2019::MediumOffice::Restroom", "public / office toilets and restrooms"),
    "機房": ("2019::MediumOffice::Elec/MechRoom", "plant, electrical, mechanical or server room"),
    "商店": ("2019::Retail::Retail", "shop sales floor"),
    "超市": ("2019::SuperMarket::Sales", "supermarket sales floor"),
    "商場公共區": ("2019::Retail::Core_Retail", "shopping mall common area"),
    "餐廳": ("2019::FullServiceRestaurant::Dining", "restaurant dining room"),
    "快餐": ("2019::QuickServiceRestaurant::Dining", "cafeteria / fast-food dining"),
    "廚房": ("2019::FullServiceRestaurant::Kitchen", "commercial kitchen (restaurant, canteen); NOT a home kitchen"),
    "教室": ("2019::SecondarySchool::Classroom", "classroom, lecture or training room"),
    "圖書館": ("2019::SecondarySchool::Library", "library reading area"),
    "實驗室": ("2019::Laboratory::Open lab", "laboratory"),
    "客房": ("2019::SmallHotel::GuestRoom", "hotel or dormitory guest room"),
    "住宅": ("2019::MidriseApartment::Apartment",
             "any room inside a dwelling: living, bedroom, home kitchen, bathroom, hallway or stair inside the home"),
    "倉庫": ("2019::Warehouse::Fine", "warehouse storage"),
    "候車": ("2019::MediumOffice::Lobby", "transport waiting area"),
    "健身房": ("2019::SecondarySchool::Gym", "gym / fitness / sports hall"),
    "診間": ("2019::Outpatient::Exam", "clinic examination or treatment room"),
    "無空調": (None, "unconditioned space: attic, roof void, plenum, shaft, garage, unheated storage"),
}

# 關鍵字規則(沒有金鑰時): (規則, 用途)。依序比對, 先中先贏; 住宅判斷見 keyword_uses
KEYWORDS = [
    (r"roof|attic|dachboden|plenum|void|shaft|schacht|garage|閣樓|屋頂|管道|夾層", "無空調"),
    (r"stair|treppe|樓梯|楼梯", "樓梯"),
    (r"corridor|hall(?!e)|flur|gang|foyer|走廊|走道|門廳|门厅", "走廊"),
    (r"bath|toilet|wc\b|restroom|lavatory|\bbad\b|dusche|廁|厕|衛浴|卫浴|浴室|洗手間", "廁所"),
    (r"pantry|break ?room|teeküche|茶水", "茶水間"),
    (r"kitchen|küche|kueche|kche|廚房|厨房", "廚房"),
    (r"bed|schlaf|living|wohn|lounge|galerie|臥|卧|客廳|客厅|起居|主人房|睡房", "住宅"),
    (r"office|büro|buero|study|辦公|办公|書房|书房", "辦公"),
    (r"meeting|conference|besprech|會議|会议", "會議"),
    (r"lobby|entrance|eingang|大廳|大堂", "大廳"),
    (r"reception|empfang|接待", "接待"),
    (r"storage|store|abstell|lager|utility|closet|儲藏|储藏|雜物|杂物", "儲藏"),
    (r"plant|mech|elec|server|technik|機房|机房|電房|电房", "機房"),
    (r"class|lecture|教室|課室|课室", "教室"),
    (r"lab|實驗|实验", "實驗室"),
    (r"dining|restaurant|餐廳|餐厅", "餐廳"),
    (r"shop|retail|laden|商店|店", "商店"),
    (r"gym|fitness|健身", "健身房"),
]
HOME_HINT = r"bed|schlaf|living|wohn|臥|卧|客廳|客厅|主人房|睡房|apartment|flat|wohnung|住宅|單位|单位"
HOME_ROOMS = {"走廊", "樓梯", "廁所", "廚房", "茶水間", "儲藏", "辦公"}  # 在住宅裡這些都算住宅的一部分


def keyword_uses(zones):
    names = [z["name"] for z in zones]
    homes = sum(bool(re.search(HOME_HINT, n, re.I)) for n in names)
    residential = homes >= 2 or homes >= len(names) / 3
    out = {}
    for z in zones:
        use, why = None, ""
        for pat, u in KEYWORDS:
            m = re.search(pat, z["name"], re.I)
            if m:
                use, why = u, f"名稱裡有「{m.group(0)}」"
                break
        if use is None:
            use, why = ("住宅", "住宅建築裡認不出的房間, 當作住宅") if residential else ("辦公", "認不出, 先當辦公")
        elif residential and use in HOME_ROOMS:
            why += ", 住宅建築裡算住宅"
            use = "住宅"
        out[z["name"]] = {"use": use, "reason": why}
    return out, ("住宅" if residential else "非住宅(依關鍵字)")


def _prompt(zones, context):
    uses = "\n".join(f"- {k}: {v[1]}" for k, v in USES.items())
    rows = "\n".join(f"- {z['name']} | level {z.get('level', '?')} | {z.get('model_area_m2', z.get('area_m2', '?'))} m2 | "
                     f"{z.get('windows', '?')} windows" for z in zones)
    return f"""You classify rooms of a building for an energy model. Room names come from a BIM/IFC file and may be in any
language or abbreviated.

First decide what kind of building this is from all the room names together. Then give every room exactly one use
from this list (use the Chinese key exactly as written):
{uses}

Rules:
- In a dwelling (house, apartment, duplex), every room inside the home is 住宅, including its kitchen, bathroom,
  hallway and stairs. Only spaces outside the heated home (attic, roof void, garage) are 無空調.
- A room literally named "Roof", "Attic" or similar is the space under the roof: 無空調, unless the name or context says
  people live there (e.g. a loft bedroom or gallery).
- If unsure, pick the closest use and say so in the reason.
{('Extra context from the user: ' + context) if context else ''}

Rooms (name | level | floor area | windows):
{rows}

Reply with JSON only: {{"building_type": "...", "rooms": [{{"name": "<exact room name>", "use": "<key>",
"reason": "<short reason in Traditional Chinese>"}}]}}"""


def llm_uses(zones, context=""):
    key = os.environ.get("DBMCP_LLM_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")
    if not key:
        return None, None
    base = os.environ.get("DBMCP_LLM_BASE_URL", "https://api.deepseek.com").rstrip("/")
    model = os.environ.get("DBMCP_LLM_MODEL", "deepseek-chat")
    body = {"model": model, "temperature": 0, "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": _prompt(zones, context)}]}
    req = urllib.request.Request(f"{base}/chat/completions", data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=120) as r:
        text = json.loads(r.read().decode("utf-8"))["choices"][0]["message"]["content"]
    return parse_answer(text)


def parse_answer(text):
    """大模型或 AI 用戶端的回答 → ({熱區: {use, reason}}, 建築類型)。
    接受提示詞要的格式 {"building_type": ..., "rooms": [{"name", "use", "reason"}]}, 也接受簡單的 {熱區: 用途}。"""
    text = re.sub(r"(?s)<think>.*?</think>", "", text).strip()
    m = re.search(r"(?s)\{.*\}", text)
    data = json.loads(m.group(0) if m else text)
    rows = data.get("rooms") if isinstance(data.get("rooms"), list) else [
        {"name": k, **(v if isinstance(v, dict) else {"use": v})} for k, v in data.items() if k != "building_type"]
    out, bad = {}, []
    for row in rows:
        if row.get("use") in USES and row.get("name"):
            out[row["name"]] = {"use": row["use"], "reason": str(row.get("reason", ""))}
        elif row.get("name"):
            bad.append(f"{row['name']}={row.get('use')}")
    if bad:
        raise ValueError(f"這些用途不在清單裡: {', '.join(bad)}; 可用: {'、'.join(USES)}")
    return out, str(data.get("building_type", ""))


def classify(zones, context="", offline=False, manual=None, answer=None):
    """→ (每個熱區的 {use, reason, source}, 建築類型, 備註)。
    answer: AI 用戶端已經判斷好的 ({熱區: {use, reason}}, 建築類型), 有給就不呼叫 API。
    判斷優先順序: 人工指定 > AI(用戶端或 API) > 關鍵字規則; AI 沒判斷到的熱區用關鍵字規則補。"""
    notes = []
    got, btype = answer if answer else (None, None)
    source = "agent" if answer else "llm"
    if not offline and not answer:
        try:
            got, btype = llm_uses(zones, context)
            if got is None:
                notes.append("沒有設定大模型金鑰(DBMCP_LLM_API_KEY 或 DEEPSEEK_API_KEY), 用關鍵字規則判斷")
        except Exception as e:  # 網路、金鑰、格式錯誤都退回關鍵字規則, 不讓整個流程失敗
            notes.append(f"大模型判斷失敗, 改用關鍵字規則: {e}")
            got = None
    kw, kw_type = keyword_uses(zones)
    out = {}
    for z in zones:
        n = z["name"]
        if manual and n in manual:
            out[n] = {"use": manual[n], "reason": "人工指定", "source": "manual"}
        elif got and n in got:
            out[n] = {**got[n], "source": source}
        else:
            out[n] = {**kw[n], "source": "keyword"}
            if got:
                notes.append(f"AI 沒判斷 {n}, 用關鍵字規則")
    return out, (btype or kw_type), notes


def main():
    ap = argparse.ArgumentParser(description="判斷熱區用途, 寫回 zones.json")
    ap.add_argument("zones_json")
    ap.add_argument("--offline", action="store_true", help="不呼叫大模型, 只用關鍵字規則")
    ap.add_argument("--context", default="", help="給大模型的補充說明, 例如「香港的住宅大廈」")
    ap.add_argument("--set", action="append", default=[], metavar="熱區=用途", help="人工指定, 可重複")
    ap.add_argument("--prompt", action="store_true",
                    help="只印出判斷用的提示詞(用途清單、規則、熱區表), 給正在對話的 AI 自己判斷; 不改檔案")
    ap.add_argument("--uses-file", help="AI 用戶端判斷好的結果(JSON, 格式同 --prompt 要求的回答, 或 {熱區: 用途}); 有給就不呼叫 API")
    a = ap.parse_args()
    path = Path(a.zones_json)
    info = json.loads(path.read_text(encoding="utf-8"))
    if a.prompt:
        print(_prompt(info["zones"], a.context))
        return
    answer = None
    if a.uses_file:
        try:
            answer = parse_answer(Path(a.uses_file).read_text(encoding="utf-8"))
        except (ValueError, json.JSONDecodeError) as e:
            raise SystemExit(f"--uses-file 看不懂: {e}")
    # 之前人工指定的一直保留(重新判斷時不洗掉); 這次 --set 的再蓋上去
    manual = {z["name"]: z["use"] for z in info["zones"] if z.get("use_source") == "manual" and z.get("use") in USES}
    for s in a.set:
        n, _, u = s.rpartition("=")
        if u not in USES:
            raise SystemExit(f"用途 {u!r} 不在清單裡: {'、'.join(USES)}")
        manual[n.strip()] = u
    uses, btype, notes = classify(info["zones"], a.context, a.offline, manual, answer)
    for z in info["zones"]:
        u = uses[z["name"]]
        z.update(use=u["use"], program=USES[u["use"]][0], use_reason=u["reason"], use_source=u["source"],
                 conditioned=u["use"] != "無空調")
    info["building_type"], info["use_notes"] = btype, notes
    path.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"建築類型: {btype}")
    for n in notes:
        print("注意:", n)
    for z in info["zones"]:
        print(f"  {z['name']:<20} → {z['use']:<5} ({z['use_source']}) {z['use_reason']}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
