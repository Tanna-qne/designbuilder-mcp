"""模擬結果 → 給建築師看的設計報告(Markdown + HTML)。只用標準函式庫:

    python hb_report.py 模擬資料夾 --zones 模型_zones.json [--offline | --prompt | --answer-file 結論.md] [--context "..."]

數字全部來自 EnergyPlus 的報表(模擬資料夾裡的 eplustbl.htm)與 ifc_import / room_uses 寫的熱區表;
表格、熱損失分配、各房間負荷都由程式算好。AI 只寫開頭的白話結論與設計重點, 而且只能用程式給它的數字。
結論的來源依序:
  - --answer-file: 正在對話的 AI 照 --prompt 印出的提示詞寫好、存成的檔案(不需要 API 金鑰)。
  - 大模型 API: 設了 DBMCP_LLM_API_KEY(或 DEEPSEEK_API_KEY)時自動呼叫(與 room_uses.py 同一組環境變數);
    送出去的只有這份報告裡的數字與房間名稱。
  - 規則: --offline、沒有金鑰或 API 失敗時, 由程式依數字列出重點。
輸出 report.md 與 report.html(放在模擬資料夾), 另寫 report_facts.json(報告用到的全部數字)。
"""
import argparse
import html
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eplus_summary import FUEL_ZH, UNMET_LIMIT_H, summarize, tables  # noqa: E402

FACADES = [("North", "北"), ("East", "東"), ("South", "南"), ("West", "西")]
HVAC_USES = ("供暖", "製冷", "風機", "水泵", "冷卻塔散熱", "熱回收", "加濕")
KIND_ORDER = ["外牆", "屋頂", "窗", "天窗", "外門", "外露樓板", "地面樓板"]


def _num(x):
    try:
        return float(str(x).replace(",", ""))
    except ValueError:
        return None


def _col(head, prefix):
    return next((i for i, h in enumerate(head) if h.startswith(prefix)), None)


def _rows(t, name):
    rows = t.get(name, [])
    return rows[0] if rows else [], [r for r in rows[1:] if r and r[0] not in ("None", "")]


def collect(sim_dir, zones_info):
    """→ 報告用到的全部數字(dict)。"""
    sim_dir = Path(sim_dir)
    text = (sim_dir / "eplustbl.htm").read_bytes().decode("utf-8", errors="replace")
    t = tables(text)
    s = summarize(sim_dir / "eplustbl.htm")
    cons = zones_info.get("constructions", {})

    # ---- 建築
    head, loc = _rows(t, "Initialization Summary_Entire Facility_Site:Location")
    zhead, zrows = _rows(t, "Input Verification and Results Summary_Entire Facility_Zone Summary")
    real = [r for r in zrows if not r[0].startswith("Total") and not r[0].startswith("Conditioned")
            and not r[0].startswith("Unconditioned") and not r[0].startswith("Not Part")]
    zones_ifc = zones_info.get("zones", [])
    building = {
        "name": zones_info.get("name"), "ifc": Path(zones_info.get("ifc", "")).name, "levels": zones_info.get("levels"),
        "rooms": len(zones_ifc), "thermal_zones": len(real),
        "floor_m2": s.get("floor_m2"), "conditioned_m2": s.get("conditioned_m2"),
        "volume_m3": round(sum(_num(r[_col(zhead, "Volume")]) or 0 for r in real), 1) if real else None,
        "building_type": zones_info.get("building_type"),
        "location": loc[0][_col(head, "Location Name")] if loc else None,
        "latitude": _num(loc[0][_col(head, "Latitude")]) if loc else None,
        "longitude": _num(loc[0][_col(head, "Longitude")]) if loc else None,
        "weather": s.get("weather"),
    }

    # ---- 外殼: 各立面窗牆比
    _, wwr = _rows(t, "Input Verification and Results Summary_Entire Facility_Window-Wall Ratio")
    whead = t.get("Input Verification and Results Summary_Entire Facility_Window-Wall Ratio", [[]])[0]
    by_label = {r[0]: r for r in wwr}
    facades = []
    for en, zh in [("Total", "合計")] + FACADES:
        i = _col(whead, en)
        if i is None or "Gross Wall Area [m2]" not in by_label:
            continue
        wall = _num(by_label["Gross Wall Area [m2]"][i])
        win = _num(by_label.get("Window Opening Area [m2]", [None] * 6)[i])
        facades.append({"facade": zh, "wall_m2": wall, "window_m2": win,
                        "wwr_pct": round(100 * win / wall, 1) if wall and win is not None else None})
    _, sky = _rows(t, "Input Verification and Results Summary_Entire Facility_Skylight-Roof Ratio")
    sky = {r[0]: _num(r[1]) for r in sky}

    # ---- 外殼: 各部位的面積、U 值、熱損失係數 UA
    ground_name = (cons.get("ground_floor", {}).get("construction") or "").upper()
    parts = {}

    def add(kind, construction, u, area):
        if not area or u is None:
            return
        p = parts.setdefault((kind, construction), {"kind": kind, "construction": construction, "area_m2": 0, "ua": 0})
        p["area_m2"] += area
        p["ua"] += u * area

    head, rows = _rows(t, "Envelope Summary_Entire Facility_Opaque Exterior")
    iu, ia, it, ic = _col(head, "U-Factor with Film"), _col(head, "Net Area"), _col(head, "Tilt"), _col(head, "Construction")
    for r in rows:
        tilt = _num(r[it])
        if tilt is None:
            continue
        kind = "外牆" if 60 <= tilt <= 120 else "屋頂" if tilt < 60 else \
            ("地面樓板" if r[ic] == ground_name else "外露樓板")
        add(kind, r[ic], _num(r[iu]), _num(r[ia]))
    head, rows = _rows(t, "Envelope Summary_Entire Facility_Exterior Fenestration")
    ig, iu, it, ic = _col(head, "Area of Multiplied"), _col(head, "Glass U-Factor"), _col(head, "Tilt"), _col(head, "Construction")
    for r in rows:
        if not r[ic]:
            continue  # 合計列
        add("天窗" if (_num(r[it]) or 90) < 60 else "窗", r[ic], _num(r[iu]), _num(r[ig]))
    head, rows = _rows(t, "Envelope Summary_Entire Facility_Exterior Door")
    iu, ia, ic = _col(head, "U-Factor with Film"), _col(head, "Gross Area"), _col(head, "Construction")
    for r in rows:
        if r[ic]:
            add("外門", r[ic], _num(r[iu]), _num(r[ia]))
    source = {}
    for key, kind in (("exterior_wall", "外牆"), ("roof", "屋頂"), ("window", "窗"), ("door", "外門"),
                      ("ground_floor", "地面樓板")):
        if key in cons:
            source[kind] = cons[key].get("source")
    envelope = []
    air_ua = sum(p["ua"] for p in parts.values() if p["kind"] != "地面樓板")
    for p in sorted(parts.values(), key=lambda p: (KIND_ORDER.index(p["kind"]), -p["ua"])):
        envelope.append({
            "kind": p["kind"], "construction": p["construction"], "area_m2": round(p["area_m2"], 1),
            "u_value": round(p["ua"] / p["area_m2"], 3), "ua_W_K": round(p["ua"], 1),
            "share_pct": round(100 * p["ua"] / air_ua, 1) if p["kind"] != "地面樓板" and air_ua else None,
            "data_source": source.get(p["kind"], "天窗用窗的構造" if p["kind"] == "天窗" else
                                      "honeybee 預設" if p["construction"].startswith("GENERIC") else None)})
    by_kind = {}
    for e in envelope:
        if e["share_pct"] is not None:
            by_kind[e["kind"]] = round(by_kind.get(e["kind"], 0) + e["share_pct"], 1)

    # ---- 各熱區: 用途、面積、設計負荷
    def load_table(name):
        head, rows = _rows(t, name)
        i, ia = _col(head, "Calculated Design Load"), _col(head, "Date/Time Of Peak")
        return {r[0]: (_num(r[i]), r[ia] if ia is not None else "") for r in rows}
    heat = load_table("HVAC Sizing Summary_Entire Facility_Zone Sensible Heating")
    cool = load_table("HVAC Sizing Summary_Entire Facility_Zone Sensible Cooling")
    ia, iw = _col(zhead, "Area"), _col(zhead, "Window Glass Area")
    area_by_zone = {r[0]: (_num(r[ia]), _num(r[iw])) for r in real}
    zones = []
    for z in zones_ifc:
        if z.get("part_of"):
            continue  # 跨層空間的上段併在下段
        key = z["identifier"].upper()
        # 跨層空間: 負荷是整個熱區的, 面積與窗也把上段加進來
        members = [z] + [p for p in zones_ifc if p.get("part_of") == z["identifier"]]
        got = [area_by_zone.get(m["identifier"].upper(), (m.get("model_area_m2"), m.get("window_m2"))) for m in members]
        area = sum(a or 0 for a, _ in got) or None
        glass = sum(g or 0 for _, g in got)
        h = heat.get(key) or heat.get(key + "_ZONE") or (None, "")  # 經 OpenStudio 時跨層空間的熱區叫 ..._Zone
        c = cool.get(key) or cool.get(key + "_ZONE") or (None, "")
        zones.append({
            "name": z["name"], "level": z["level"], "use": z.get("use"), "conditioned": z.get("conditioned", True),
            "area_m2": round(area, 1) if area else None, "window_m2": round(glass, 1),
            "window_floor_pct": round(100 * glass / area, 1) if area else None,
            "spans_levels": any(p.get("part_of") == z["identifier"] for p in zones_ifc),
            "heating_W": h[0], "heating_W_m2": round(h[0] / area, 1) if h[0] and area else None,
            "cooling_W": c[0], "cooling_W_m2": round(c[0] / area, 1) if c[0] and area else None,
            "heating_peak": h[1], "cooling_peak": c[1]})

    results = {k: s.get(k) for k in ("site_kWh", "eui_kWh_m2", "peak_elec_kW", "peak_elec_time",
                                      "unmet_heating_h", "unmet_cooling_h")}
    site = s.get("site_kWh") or 0
    results["end_uses"] = [{"name": u["name"], "kWh": round(u["kWh"]),
                            "share_pct": round(100 * u["kWh"] / site, 1) if site else None,
                            "fuel": "、".join(FUEL_ZH.get(f, f) for f in u["by_fuel"])} for u in s.get("end_uses", [])]
    results["by_fuel_kWh"] = {FUEL_ZH.get(f, f): round(v) for f, v in s.get("by_fuel_kWh", {}).items()}
    # 空調系統: hb_simulate 寫的 run_info.json; 沒有時看供暖、製冷是不是區域供熱/供冷(理想空調的寫法)
    run = json.loads((sim_dir / "run_info.json").read_text(encoding="utf-8")) if (sim_dir / "run_info.json").is_file() else {}
    hvac_uses = [u for u in s.get("end_uses", []) if u["name"] in HVAC_USES]
    results["ideal_loads"] = run["hvac"] == "ideal" if run else         any(f.startswith("District") for u in hvac_uses if u["name"] in ("供暖", "製冷") for f in u["by_fuel"])
    building["hvac"] = run.get("hvac_name") or ("理想空調" if results["ideal_loads"] else None)
    if not results["ideal_loads"]:
        results["hvac_kWh"] = round(sum(u["kWh"] for u in hvac_uses))
        results["hvac_share_pct"] = round(100 * results["hvac_kWh"] / site, 1) if site else None
    shw = next((u for u in s.get("end_uses", []) if u["name"] == "熱水"), None)

    notes = list(zones_info.get("notes", []))
    limits = ["空調是理想空調:供暖、製冷是建築需要的冷熱量,不是空調設備實際耗的電或燃料。"
              if results["ideal_loads"] else
              f"空調系統是 honeybee 範本「{building['hvac']}」:設備容量由 EnergyPlus 依設計日自動計算,效率照 ASHRAE 90.1-2019;"
              "供暖、製冷是設備實際耗的電或燃料。",
              "熱水沒有指定熱水器,用區域供熱代替,數字是熱水需要的熱量,不是熱水器耗能。"
              if shw and any(f.startswith("District") for f in shw["by_fuel"]) else None,
              "用途範本(人員、照明、設備、作息)是 honeybee 2019 範本的預設值,不是這個案子的實際使用情形。",
              "材料只有名稱時,熱性質用典型值;熱損失係數(UA)= U 值 × 面積,只比較各部位,不含通風與滲透。"]
    return {"building": building, "facades": facades, "skylight_roof_pct": sky.get("Skylight-Roof Ratio [%]"),
            "envelope": envelope, "envelope_share_by_kind_pct": by_kind, "zones": zones, "results": results,
            "notes": notes, "limits": [x for x in limits if x], "unmet_limit_h": UNMET_LIMIT_H}


# ---- 重點: 規則版 ---------------------------------------------------------------------------------

def _f(x, nd=0):
    return "—" if x is None else f"{x:,.{nd}f}"


def rule_points(fx):
    r, out = fx["results"], []
    top = r["end_uses"][0] if r["end_uses"] else None
    if r.get("site_kWh"):
        line = f"全年用能 {_f(r['site_kWh'])} kWh,單位面積 {_f(r.get('eui_kWh_m2'))} kWh/m²·年"
        if top:
            line += f";最大的一項是{top['name']}({_f(top['kWh'])} kWh,佔 {_f(100 * top['kWh'] / r['site_kWh'])}%)"
        out.append(line + "。")
    share = sorted(fx["envelope_share_by_kind_pct"].items(), key=lambda kv: -kv[1])
    if share:
        txt = "、".join(f"{k} {v:.0f}%" for k, v in share[:3])
        line = f"外殼的熱損失(U 值 × 面積)主要來自:{txt}(地面另計)"
        if top and top["name"] == "供暖":
            line += f"。要降低供暖,{share[0][0]}是最先要檢討的部位"
        out.append(line + "。")
    fac = [f for f in fx["facades"] if f["facade"] != "合計" and f["wwr_pct"] is not None]
    tot = next((f for f in fx["facades"] if f["facade"] == "合計"), None)
    if fac and tot:
        hi = max(fac, key=lambda f: f["wwr_pct"])
        lo = min(fac, key=lambda f: f["wwr_pct"])
        out.append(f"整體窗牆比 {_f(tot['wwr_pct'], 1)}%;最高是{hi['facade']}向 {_f(hi['wwr_pct'], 1)}%,"
                   f"最低是{lo['facade']}向 {_f(lo['wwr_pct'], 1)}%。")
    cz = [z for z in fx["zones"] if z["conditioned"]]
    for key, label in (("heating_W_m2", "供暖"), ("cooling_W_m2", "製冷")):
        ranked = sorted([z for z in cz if z[key]], key=lambda z: -z[key])[:3]
        if ranked:
            out.append(f"單位面積{label}設計負荷最高的房間:" +
                       "、".join(f"{z['name']}({_f(z[key])} W/m²{',跨層' if z['spans_levels'] else ''})" for z in ranked) + "。")
    if r.get("hvac_kWh") is not None:
        out.append(f"空調({fx['building']['hvac']})全年耗能 {_f(r['hvac_kWh'])} kWh(供暖、製冷、風機等合計),"
                   f"佔全年用能 {_f(r['hvac_share_pct'])}%。")
    if r.get("unmet_heating_h") is not None:
        over = [n for n, h in (("供暖", r["unmet_heating_h"]), ("製冷", r.get("unmet_cooling_h"))) if (h or 0) > fx["unmet_limit_h"]]
        out.append(f"有人時溫度沒達到設定的時數:供暖 {_f(r['unmet_heating_h'])} 小時、製冷 {_f(r.get('unmet_cooling_h'))} 小時"
                   f"(參考上限 {fx['unmet_limit_h']} 小時" + (f",{'、'.join(over)}超過上限" if over else "") + ")。")
    defaults = [e["kind"] for e in fx["envelope"] if (e["data_source"] or "").startswith("honeybee 預設")]
    if defaults:
        out.append("這些部位 IFC 裡沒有資料,用的是預設構造:" + "、".join(dict.fromkeys(defaults)) + "。")
    return "\n".join(f"- {x}" for x in out)


# ---- 重點: AI 版 ----------------------------------------------------------------------------------

def prompt(fx, context=""):
    return f"""你是建築能耗顧問,用繁體中文為建築師寫設計報告的開頭。下面的 JSON 是程式從 IFC 模型與 EnergyPlus 模擬整理出的數字。
{('補充說明:' + context) if context else ''}
規則:
1. 只能用 JSON 裡有的數字,不要自己估算、換算、補數字或推測沒有的資料。
2. 先寫「結論」一段(3 到 5 句):全年用能與單位面積能耗、最大的用能項目、外殼熱損失最大的部位、最需要注意的房間。
3. 再寫「設計重點」3 到 6 點(每點一句, 用「- 」開頭):每點都要指出依據的數字(例如某部位佔熱損失幾 %、某立面窗牆比幾 %、
   某房間單位面積負荷多少)。可以建議先檢討哪個部位或哪個立面,但不要給出 JSON 沒有的改善幅度或數字。
4. 跨層的房間(spans_levels 為 true)面積只算最下層的樓板, 單位面積負荷偏高是這個原因, 提到時要說明。
5. results.ideal_loads 為 true 時,說明供暖、製冷是建築需要的冷熱量,不是空調實際耗能;
   為 false 時供暖、製冷是空調設備實際耗能,要說出空調系統的名稱。
6. 不要寫 JSON 的欄位名稱,改用白話;不要開場白、不要「作為 AI」、不要輸出思考過程;不要寫標題以外的格式。
輸出格式:
### 結論
(一段文字)
### 設計重點
- ...

JSON:
{json.dumps(fx, ensure_ascii=False)}"""


def llm_points(fx, context=""):
    key = os.environ.get("DBMCP_LLM_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")
    if not key:
        return None
    base = os.environ.get("DBMCP_LLM_BASE_URL", "https://api.deepseek.com").rstrip("/")
    model = os.environ.get("DBMCP_LLM_MODEL", "deepseek-chat")
    body = {"model": model, "temperature": 0.2, "messages": [{"role": "user", "content": prompt(fx, context)}]}
    req = urllib.request.Request(f"{base}/chat/completions", data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=180) as r:
        text = json.loads(r.read().decode("utf-8"))["choices"][0]["message"]["content"]
    return clean_answer(text)


NUM = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")


def unknown_numbers(text, fx):
    """AI 寫的數字裡, 在程式算好的數字中找不到的(四捨五入後相同就算有)。"""
    known = [float(x.replace(",", "")) for x in NUM.findall(json.dumps(fx, ensure_ascii=False))]
    bad = []
    for tok in NUM.findall(text):
        v = float(tok.replace(",", ""))
        dec = len(tok.split(".")[1]) if "." in tok else 0
        tol = 0.5 * 10 ** -dec + 1e-9
        if not any(abs(k - v) <= tol for k in known) and tok not in bad:
            bad.append(tok)
    return bad


def clean_answer(text):
    text = re.sub(r"(?s)<think>.*?</think>", "", text)
    if "</think>" in text:
        text = text.split("</think>", 1)[1]
    return text.strip()


# ---- 報告 -----------------------------------------------------------------------------------------

def _table(head, rows):
    out = ["| " + " | ".join(head) + " |", "|" + "|".join("---:" if h.endswith(("m²", "%", "W", "W/m²", "kWh", "kWh/年", "W/K"))
                                                         or h in ("U 值",) else "---" for h in head) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def to_markdown(fx, points, points_source):
    b, r = fx["building"], fx["results"]
    md = [f"# {b['name']} 能耗設計報告", ""]
    md += [f"來源模型:{b['ifc']}。氣象:{b['weather'] or b['location']}。"
           f"重點的寫法:{points_source};所有數字由程式從模擬結果整理,不是 AI 估算。", ""]
    md += ["## 重點", "", points, ""]
    md += ["## 建築與條件", ""]
    md += [_table(["項目", "內容"], [
        ["樓層數", b["levels"]], ["房間數 / 熱區數", f"{b['rooms']} / {b['thermal_zones']}"],
        ["樓地板面積", f"{_f(b['floor_m2'])} m²(有空調 {_f(b['conditioned_m2'])} m²)"],
        ["體積", f"{_f(b['volume_m3'])} m³"], ["建築類型", b["building_type"] or "—"],
        ["空調系統", b.get("hvac") or "—"],
        ["地點", f"{b['location']}(北緯 {_f(b['latitude'], 2)}、經度 {_f(b['longitude'], 2)})"]]), ""]
    md += ["## 全年用能", ""]
    if r.get("site_kWh"):
        md += [_table(["分項", "kWh/年", "佔比 %", "能源"],
                      [[u["name"], _f(u["kWh"]), _f(100 * u["kWh"] / r["site_kWh"], 1), u["fuel"]] for u in r["end_uses"]]
                      + [["**合計**", f"**{_f(r['site_kWh'])}**", "100", ""]]), ""]
        md += [f"單位面積能耗 **{_f(r.get('eui_kWh_m2'))} kWh/m²·年**;用電尖峰 {_f(r.get('peak_elec_kW'), 1)} kW"
               f"({r.get('peak_elec_time') or '—'})。依能源:" +
               "、".join(f"{k} {_f(v)} kWh" for k, v in r["by_fuel_kWh"].items()) + "。", ""]
    md += ["## 外殼", "", "### 各立面窗牆比", ""]
    md += [_table(["立面", "牆面積 m²", "窗面積 m²", "窗牆比 %"],
                  [[f["facade"], _f(f["wall_m2"], 1), _f(f["window_m2"], 1), _f(f["wwr_pct"], 1)] for f in fx["facades"]]), ""]
    if fx.get("skylight_roof_pct"):
        md += [f"天窗佔屋頂 {_f(fx['skylight_roof_pct'], 1)}%。", ""]
    md += ["### 各部位的構造與熱損失", "",
           "熱損失係數 UA = U 值 × 面積,代表室內外每差 1 °C 經過這個部位流失的熱(W/K);佔比只算接觸外氣的部位,地面另列。", ""]
    md += [_table(["部位", "構造", "面積 m²", "U 值", "UA W/K", "佔比 %", "資料來源"],
                  [[e["kind"], e["construction"], _f(e["area_m2"], 1), _f(e["u_value"], 2), _f(e["ua_W_K"], 1),
                    _f(e["share_pct"], 1), e["data_source"] or "—"] for e in fx["envelope"]]), ""]
    md += ["## 各房間", "", "設計負荷是 EnergyPlus 在設計日算出的尖峰顯熱負荷(未乘安全係數)。", ""]
    has_use = any(z["use"] for z in fx["zones"])
    rows = []
    for z in sorted(fx["zones"], key=lambda z: (z["level"], z["name"])):
        name = z["name"] + ("(跨層)" if z["spans_levels"] else "")
        rows.append([z["level"], name] + ([z["use"] or "—"] if has_use else []) + ["有" if z["conditioned"] else "無", _f(z["area_m2"], 1),
                     _f(z["window_floor_pct"], 0), _f(z["heating_W"]), _f(z["heating_W_m2"]), _f(z["cooling_W"]),
                     _f(z["cooling_W_m2"])])
    if any(z["spans_levels"] for z in fx["zones"]):
        md += ["跨層的房間只有最下面那層有樓板, 面積只算那一層, 所以單位面積負荷會偏高。", ""]
    md += [_table(["層", "房間"] + (["用途"] if has_use else []) + ["空調", "面積 m²", "窗/地板 %", "供暖 W", "供暖 W/m²", "製冷 W", "製冷 W/m²"], rows), ""]
    md += ["## 注意事項", ""] + [f"- {x}" for x in fx["limits"] + fx["notes"]] + [""]
    return "\n".join(md)


def to_html(md, title):
    """只轉這份報告用到的 Markdown(標題、表格、清單、粗體、段落)。"""
    def inline(s):
        return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", html.escape(s))
    out, lines, i = [], md.splitlines(), 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("#"):
            n = len(line) - len(line.lstrip("#"))
            out.append(f"<h{n}>{inline(line[n:].strip())}</h{n}>")
        elif line.startswith("|"):
            block = []
            while i < len(lines) and lines[i].startswith("|"):
                block.append([c.strip() for c in lines[i].strip("|").split("|")])
                i += 1
            right = [c.startswith("---:") for c in block[1]] if len(block) > 1 else []
            out.append("<table><tr>" + "".join(f"<th>{inline(c)}</th>" for c in block[0]) + "</tr>")
            for r in block[2:]:
                out.append("<tr>" + "".join(f"<td{' class=n' if k < len(right) and right[k] else ''}>{inline(c)}</td>"
                                            for k, c in enumerate(r)) + "</tr>")
            out.append("</table>")
            continue
        elif line.startswith("- "):
            out.append("<ul>")
            while i < len(lines) and lines[i].startswith("- "):
                out.append(f"<li>{inline(lines[i][2:])}</li>")
                i += 1
            out.append("</ul>")
            continue
        elif line.strip():
            out.append(f"<p>{inline(line)}</p>")
        i += 1
    css = ("body{font-family:system-ui,'Microsoft JhengHei',sans-serif;max-width:980px;margin:2em auto;padding:0 1em;"
           "line-height:1.6;color:#222}table{border-collapse:collapse;margin:.5em 0 1.2em;font-size:.92em}"
           "th,td{border:1px solid #ccc;padding:.3em .6em}th{background:#f2f2f2}td.n{text-align:right}"
           "h1{font-size:1.6em}h2{margin-top:1.6em;border-bottom:1px solid #ddd}")
    return (f"<!doctype html><html lang='zh-Hant'><head><meta charset='utf-8'><title>{html.escape(title)}</title>"
            f"<style>{css}</style></head><body>\n" + "\n".join(out) + "\n</body></html>\n")


def write_report(sim_dir, zones_info, offline=False, answer=None, context=""):
    """產生 report.md / report.html / report_facts.json; 回傳 {路徑..., "points_source": ...}。"""
    sim_dir = Path(sim_dir)
    fx = collect(sim_dir, zones_info)
    points, source = None, None
    if answer:
        points, source = clean_answer(answer), "由對話中的 AI 依程式算好的數字撰寫"
    elif not offline:
        try:
            points = llm_points(fx, context)
            source = "由大模型依程式算好的數字撰寫" if points else None
        except Exception as e:  # API 失敗就用規則
            fx["notes"].append(f"大模型呼叫失敗, 重點改用規則產生: {e}")
    if points:
        bad = unknown_numbers(points, fx)
        if bad:
            fx["notes"].insert(0, "AI 寫的重點裡有這些數字在模擬結果中找不到, 請核對:" + "、".join(bad))
    else:
        points, source = rule_points(fx), "由程式規則依數字列出"
    md = to_markdown(fx, points, source)
    title = f"{fx['building']['name']} 能耗設計報告"
    (sim_dir / "report_facts.json").write_text(json.dumps(fx, ensure_ascii=False, indent=1), encoding="utf-8")
    (sim_dir / "report.md").write_text(md, encoding="utf-8")
    (sim_dir / "report.html").write_text(to_html(md, title), encoding="utf-8")
    return {"report_md": str(sim_dir / "report.md"), "report_html": str(sim_dir / "report.html"),
            "facts": str(sim_dir / "report_facts.json"), "points_source": source}


def main():
    ap = argparse.ArgumentParser(description="模擬結果 → 設計報告")
    ap.add_argument("sim_dir", help="hb_simulate.py 的輸出資料夾(裡面有 eplustbl.htm)")
    ap.add_argument("--zones", required=True, help="ifc_import.py 寫的熱區表(room_uses.py 判斷過用途更好)")
    ap.add_argument("--offline", action="store_true", help="不呼叫大模型, 重點用規則產生")
    ap.add_argument("--prompt", action="store_true", help="只印出給 AI 的提示詞(含全部數字), 不寫報告")
    ap.add_argument("--answer-file", help="AI 照 --prompt 寫好的結論與設計重點(Markdown); 有給就不呼叫 API")
    ap.add_argument("--context", default="", help="給 AI 的補充說明, 例如「香港的住宅, 業主在意夏天電費」")
    a = ap.parse_args()
    zones_info = json.loads(Path(a.zones).read_text(encoding="utf-8"))
    if a.prompt:
        print(prompt(collect(a.sim_dir, zones_info), a.context))
        return
    answer = Path(a.answer_file).read_text(encoding="utf-8") if a.answer_file else None
    print(json.dumps(write_report(a.sim_dir, zones_info, a.offline, answer, a.context), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
