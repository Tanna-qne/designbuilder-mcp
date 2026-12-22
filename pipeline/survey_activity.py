"""Local, opt-in DesignBuilder activity scenarios, independent of confirmed inputs."""
from pathlib import Path
import sys

from prep_io import number, save
from survey_evidence import classify

TYPES = {
    "Office - enclosed": "辦公", "Office - open plan": "辦公", "Storage": "儲藏",
    "Break room/pantry": "茶水間", "Food preparation": "廚房", "Restroom": "廁所",
    "Electrical/mechanical": "機房", "Stairwell": "樓梯", "Corridor": "走廊",
    "Conference/meeting": "會議", "Lobby": "大廳",
}
EQUIPMENT = ("Computers", "Equipment", "Miscellaneous", "Catering")
HEAD = {
    "id": "房號", "native": "原生區名", "floor": "樓層", "area": "試算面積 m²", "basis": "面積來源",
    "label": "圖面文字", "fixtures": "潔具圖元", "boundary": "跨界圖元", "steps": "踏步線圖元",
    "guess": "圖面用途", "use": "試算用途", "source": "判定依據", "status": "狀態",
    "density": "人/m²", "people": "等效人數", "rp": "L/s·人", "ra": "L/s·m²", "ez": "Ez",
    "air": "新風 L/s", "flow": "新風 m³/h", "lpd": "照明 W/m²", "lighting": "照明 W",
    "epd": "設備 W/m²", "equipment": "設備 W", "components": "啟用設備 W/m²",
    "activity_id": "活動 ID", "activity_name": "活動範本", "activity_source": "活動來源",
    "light_id": "照明 ID", "light_name": "照明範本", "light_source": "照明來源", "note": "核對事項",
}


def equipment(row):
    active = {}
    for key in EQUIPMENT:
        flag = row.get(key+"On")
        if flag == "0":
            continue
        if flag != "1" or row.get(key+"AbsoluteValue") != "0":
            raise ValueError(key+" 缺少開關或不適用面積密度")
        active[key] = number(row.get(key+"Value"), key)
    return active


def estimate(row, tpl, light, ez, calc):
    area, use = row["area"], row["use"]
    density, rp, ra = [number(tpl.get(k), k) for k in
                       ("OccupancyValue", "MinFreshAir", "MinFreshAirPerArea")]
    if light.get("FluorescentLightingOn") != "1" or light.get("TungstenLightingOn") != "0":
        raise ValueError("照明開關不適用單一功率密度")
    lpd = number(light.get("FluorescentLightingValue"), "LPD")
    components = equipment(tpl)
    epd = sum(components.values())
    # Use the existing lighting/OA calculator in its native input units.
    ft, ls = calc.FT2_PER_M2, calc.LS_PER_CFM
    air = dict(rp_cfm_per_person=rp/ls, ra_cfm_per_ft2=ra/(ls*ft))
    result = calc.calculate(dict(name=row["id"], area_m2=area, space_type=use, people=area*density),
                            1, {use: dict(lpd_w_per_ft2=lpd/ft)}, {use: air}, ez)
    if result["voz_l_s"] is None or result["allowance_w"] is None:
        raise ValueError(result["review"])
    rate = number(result["voz_l_s"], "Voz")
    row.update(activity_id=tpl["Id"], activity_name=tpl["Name"], activity_source=tpl["Source"],
               light_id=light["Id"], light_name=light["Name"], light_source=light["Source"],
               density=density, people=result["people"], rp=rp, ra=ra, ez=ez, air=rate,
               flow=number(rate*3.6, "m³/h"), lpd=lpd, lighting=number(result["allowance_w"], "照明"),
               epd=epd, equipment=number(epd*area, "設備"),
               components=" / ".join(f"{k} {v:g}" for k, v in components.items()) or "全關",
               status="範本試算")


def preview(uid, room, ez, db, calc):
    guess, eligible, notes = classify(room)
    symbols = room.get("symbols", {})
    review = room.get("review", {})
    explicit = room.get("use")
    category = room.get("confirmed", {}).get("space_type") or room.get("space_type")
    source = "圖面線索"
    use = guess if eligible else ""
    if category:
        use = TYPES.get(category, "")
        source = "覆核分類或原表"
        if not use:
            notes.append("無對應範本 "+category)
        elif explicit and explicit != use:
            use = ""
            notes.append("指定用途與覆核分類不一致")
    elif explicit:
        use, source = explicit, "指定用途"
    if use and (not eligible or use != guess):
        notes.append("人工資料與圖面不同，核對用途")
    if room.get("model_area_check") is not None:
        original = number(room["model_area_check"], "輪廓檢查", positive=True)
        from survey_readback import area_mismatch
        if area_mismatch(room["model_area_m2"], original):
            raise ValueError("輪廓與面積表版本不符 "+uid)
    area = number(review.get("area_m2", room["area_m2"]), "面積", positive=True)
    basis = "人工覆核" if "area_m2" in room.get("confirmed", {}) else room["area_source"]
    row = dict(id=uid, native=room.get("native_title", ""), floor=room["floor"], area=area,
               basis=basis, guess=guess, use=use, source=source, status="待確認",
               label=" / ".join(room.get("labels", [])),
               fixtures=" ".join(symbols.get("wc", [])), boundary=" ".join(symbols.get("boundary", [])),
               steps=" ".join(symbols.get("steps", [])))
    if use:
        try:
            tpl, light = db.resolve_space(use), db.lighting_for_space(use)
            if not light:
                raise ValueError("本機缺照明範本")
            estimate(row, tpl, light, ez, calc)
        except (KeyError, ValueError) as error:
            notes.append(str(error))
        if use in ("廚房", "廁所"):
            notes.append("另核排風與補風，未計烹飪工藝")
        if use == "樓梯":
            notes.append("走廊活動範本代理，核對空調邊界")
        if use == "辦公":
            notes.append("暫按開放辦公照明")
    row["note"] = "。".join(notes)
    return row


def export(project, out, root):
    if str(root) not in sys.path:
        sys.path.append(str(root))
    import dblibrary
    from engine import calc
    from activity_view import render

    ez = number(project["settings"].get("ez", 1), "Ez", positive=True)
    rows = []
    for uid, room in sorted(project["rooms"].items()):
        row = preview(uid, room, ez, dblibrary, calc)
        room["activity_preview"] = row
        rows.append(row)
        if row["note"]:
            project["issues"].append([uid, row["note"]])
    folder = Path(out)/"review"
    save(folder/"activity.csv", HEAD.values(), ([r.get(k) for k in HEAD] for r in rows))
    render(folder/"activity.html", rows, project["rooms"])
    project["issues"].append(["試算", "活動及照明取自本機範本，未替代設計值、未寫入原生檔或系統新風。"])
