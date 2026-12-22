"""Shared rules and local project history. No network clients or model services."""
from collections import defaultdict
from datetime import datetime, timezone
from difflib import get_close_matches
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import statistics
import sys
import unicodedata

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "lighting_oa"))
import lighting_oa as calc
from workbook import write_book

DEMO = ROOT / "lighting_oa" / "demo"
DEFAULT_LPD = DEMO / "lpd_2019_demo.csv"
DEFAULT_OA = DEMO / "oa_2016s_demo.csv"
COUNTS = {"desk": "工位", "chair": "椅", "wc": "便器", "urinal": "小便器",
          "rack": "机柜", "light": "灯", "table": "会议桌"}


def digest(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True,
                                     default=str).encode()).hexdigest()


def canon(s):
    return " ".join(unicodedata.normalize("NFKC", s).casefold().split())


def base_name(name):
    return re.sub(r"[ _-]*\d+[a-z]?$", "", canon(name)).strip()


def note(row, reason):
    row["status"] = "REVIEW"
    row["review"] = " | ".join(filter(None, [row["review"], reason]))


def evidence(raw):
    counts = raw.get("counts") or {}
    parts = [f"{v} × {COUNTS[k]}" for k, v in counts.items() if k in COUNTS]
    if counts.get("light"):
        w = raw.get("lamp_hint_w")
        parts.append(f"图示 {w:g} W" if w is not None else "灯具功率待查")
    return " · ".join(parts)


def load_rules(path):
    values = json.loads((HERE / "rules.json").read_text(encoding="utf-8"))
    if path:
        overrides = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if set(overrides) - set(values):
            raise ValueError("规则文件存在未知配置项")
        values.update(overrides)
    for key, value in values.items():
        if key != "aliases" and (not isinstance(value, (int, float))
                                 or not math.isfinite(value) or value <= 0):
            raise ValueError("检查阈值必须为正数 " + key)
    return values


def classify(name, lpd, aliases):
    """Prefer literal evidence. Tied or unrelated competing labels stay unresolved."""
    n = canon(name)
    found, vocab = [], defaultdict(set)
    for typ, entry in lpd.items():
        for raw in [typ, *entry["keywords"].split(";")]:
            word = canon(raw)
            if not word:
                continue
            for kw in [word, *map(canon, aliases.get(word, []))]:
                if not kw:
                    continue
                vocab[kw].add(typ)
                pattern = re.escape(kw)
                if kw.isascii():
                    pattern = r"(?<![a-z])" + pattern + r"(?![a-z])"
                for m in re.finditer(pattern, n):
                    found.append((m.start(), m.end(), typ, kw, word))
    hits = [h for h in found if not any(a <= h[0] and b >= h[1] and b-a > h[1]-h[0]
                                       for a, b, *_ in found)]
    types = sorted({h[2] for h in hits})
    if len(types) == 1:
        _, _, typ, kw, word = max(hits, key=lambda h: len(h[3]))
        return typ, ("同义词" if kw != word else "精确" if kw == n else "关键词"), kw, types
    if types:
        return "", "多义", "多个用途", types
    similar = get_close_matches(base_name(n), list(vocab), n=3, cutoff=.78)
    return "", "未匹配", "需人工分类", sorted({t for k in similar for t in vocab[k]})


def history(db, scope, updates=()):
    if not db or (not updates and not db.exists()):
        return {}
    con = sqlite3.connect(db)
    try:
        with con:
            con.execute("""CREATE TABLE IF NOT EXISTS decisions(
                id INTEGER PRIMARY KEY, scope TEXT, name TEXT, lpd TEXT, oa TEXT, saved TEXT)""")
            con.executemany("INSERT INTO decisions(scope,name,lpd,oa,saved) VALUES(?,?,?,?,?)",
                            [(scope, name, st, ot, datetime.now(timezone.utc).isoformat())
                             for name, st, ot in updates])
            records = con.execute("SELECT name,lpd,oa FROM decisions WHERE scope=? ORDER BY id",
                                  (scope,))
            latest = {n: (st, ot) for n, st, ot in records}
            values = defaultdict(set)
            for n, pair in latest.items():
                if base_name(n):
                    values[base_name(n)].add(pair)
            return {k: next(iter(v)) for k, v in values.items() if len(v) == 1}
    finally:
        con.close()


def audit(rooms, rows, limits):
    peers, repeats = defaultdict(list), defaultdict(list)
    for raw, r in zip(rooms, rows):
        area, people, power = r["area_m2"], r["people"], r["installed_w"]
        if not area:
            continue
        if area > limits["max_area_m2"]:
            note(r, "房间面积偏大，请核实图纸单位")
        if calc.field(raw, "model_area_m2"):
            model = calc.number(calc.field(raw, "model_area_m2"), "model_area_m2", [], positive=True)
            if not model or abs(area-model)/area > limits["area_delta"]:
                note(r, "请复核净面积与建模面积差异")
        if people is not None and r["people_from"] == "given":
            if people/area > limits["max_people_m2"]:
                note(r, "人员密度偏高")
            if (re.search(r"meeting|会议|洽谈|conference", r["space_type"]+" "+r["name"], re.I)
                    and people/area < limits["min_meeting_people_m2"]):
                note(r, "会议室人数偏低")
        if calc.field(raw, "ies_area_m2"):
            ref = calc.number(calc.field(raw, "ies_area_m2"), "ies_area_m2", [], positive=True)
            if ref is None:
                note(r, "IES 面积无效")
            elif math.isclose(max(ref, area)/min(ref, area), calc.FT2_PER_M2, rel_tol=.03):
                note(r, "疑似混用 ft² 与 m²")
            elif abs(area-ref)/ref > limits["area_delta"]:
                note(r, f"面积相差 {abs(area-ref)/ref:.1%}")
        if power is not None and r["space_type"]:
            peers[r["space_type"]].append((r, power/area))
        if calc.field(raw, "repeat_id") and r["floor"]:
            repeats[calc.field(raw, "repeat_id")].append(r)
        if r["lighting_ok"] == "NO":
            note(r, "照明超出逐房间参考值")
        hints = raw.get("counts") or {}
        if hints.get("rack") and not re.search("机房|server|computer|electrical", r["space_type"], re.I):
            note(r, "机柜图块与房间类别需核对")
        if hints.get("wc") or hints.get("urinal"):
            note(r, "核实洁具数量与排风依据")
        if hints.get("light") and raw.get("lamp_hint_w") is None:
            note(r, "灯具功率未全部匹配")
        if raw.get("lamp_hint_w") is not None and power is not None and not math.isclose(
                power, raw["lamp_hint_w"], rel_tol=.01):
            note(r, "图示灯具功率与输入不符")
    for group in peers.values():
        if len(group) >= 3:
            median = statistics.median(w for _, w in group)
            for r, w in group:
                if w > median * limits["peer_factor"]:
                    note(r, "照明密度高于同类中位数阈值")
    for group in repeats.values():
        for r in group:
            other = [s for s in group if s["floor"] != r["floor"]]
            for key, label in (("area_m2", "面积"), ("installed_w", "照明"), ("people", "人数")):
                vals = [s[key] for s in other if s[key] is not None]
                if vals and r[key] is not None and not math.isclose(
                        r[key], statistics.median(vals), rel_tol=limits["repeat_delta"]):
                    note(r, "同户型跨层差异 · " + label)


class Project:
    def __init__(self, directory, project, version, lpd=DEFAULT_LPD, oa=DEFAULT_OA,
                 ez=1., rules=None, remember=False):
        if not project.strip() or not version.strip() or not math.isfinite(ez) or ez <= 0:
            raise ValueError("请填写项目代号、版本及正数 Ez")
        self.directory = Path(directory)
        self.project, self.version, self.ez = project.strip(), version.strip(), ez
        self.lpd, self.oa = Path(lpd), Path(oa)
        self.demo = self.lpd.resolve() == DEFAULT_LPD.resolve() or self.oa.resolve() == DEFAULT_OA.resolve()
        self.light = calc.table(self.lpd, "keywords", "lpd_w_per_ft2")
        self.air = calc.table(self.oa, "rp_cfm_per_person", "ra_cfm_per_ft2", "default_people_per_1000ft2")
        self.limits = load_rules(rules)
        self.scope = digest(self.project, self.version, self.light, self.air, self.limits)
        self.db = self.directory / "decisions.sqlite3" if remember else None
        self.memory = history(self.db, self.scope)

    def run(self, rooms, edits=None):
        edits = edits or {}
        rows = []
        for i, raw in enumerate(rooms, 1):
            source = {**raw, **edits.get(i, {})}
            name = calc.field(source, "name")
            typ, level, detail, choices = classify(name, self.light, self.limits["aliases"])
            if raw.get("cad_hint",{}).get("status") == "衝突或多名":
                typ, level, detail = "", "待核", "多個房名或圖塊用途衝突"
            past = self.memory.get(base_name(name))
            if calc.field(source, "space_type"):
                typ, level, detail = calc.field(source, "space_type"), "指定", "人工或原表"
            source["space_type"] = typ
            # Never let the legacy substring fallback decide ambiguous or unknown cases.
            row = calc.calculate(source, i, self.light if typ else {}, self.air, self.ez)
            row.update(classified_by=level + " · " + detail, confidence=level,
                       candidates=" / ".join(choices), hints=evidence(raw),
                       previous=" · ".join(past) if past else "")
            if not typ:
                note(row, "请从候选中确认用途" if choices else "用途待确认")
            if past and typ and level != "指定" and past != (typ, row["oa_type"]):
                note(row, "与本项目历史确认不一致")
            if self.demo and row["area_ft2"] and (
                    (typ == "Small private office" and row["area_ft2"] > 250)
                    or (typ == "Dry storage" and row["area_ft2"] < 50)):
                row.update(allowance_w=None, lighting_ok="", lpd_w_ft2=None, lpd_w_m2=None)
                note(row, "超出演示参数面积分档")
            if any(isinstance(v, float) and not math.isfinite(v) for v in row.values()):
                raise ValueError(f"第 {i} 个房间数值溢出")
            rows.append(row)
        for key in ("installed_w", "exhaust_cfm"):
            if any(r[key] is not None for r in rows):
                for r in rows:
                    if r[key] is None:
                        note(r, "缺项 " + key)
        audit(rooms, rows, self.limits)
        return rows

    def save_choices(self, rooms, rows, remember_ids):
        if self.db and remember_ids:
            updates = []
            for i in sorted(remember_ids):
                row = rows[i-1]
                if row["space_type"] not in self.light or row["oa_type"] not in self.air:
                    raise ValueError("只能记住参数表中的分类")
                updates.append((rooms[i-1]["name"], row["space_type"], row["oa_type"]))
            self.memory = history(self.db, self.scope, updates)
