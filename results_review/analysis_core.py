"""Deterministic screening of local, normalized CSV exports. No cloud dependencies."""
from collections import defaultdict
import calendar
import csv
from datetime import datetime, timedelta
import json
import math
from pathlib import Path
from statistics import median

DEFAULTS = dict(off_ratio=0.65, spike_ratio=2.0, min_rise_kwh=2.0,
                cooling_w_m2=250, heating_w_m2=180, peer_ratio=2.0,
                heat_base_c=18, cool_base_c=26, humid_pct=80)


def settings(folder):
    limits = DEFAULTS.copy()
    f = folder / "limits.json"
    if f.exists():
        raw = json.loads(f.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict) or set(raw) - limits.keys():
            raise ValueError("limits.json 存在未知设置，请对照示例")
        limits.update(raw)
    for k, v in limits.items():
        if type(v) not in (float, int) or not math.isfinite(v) or (not k.endswith("_c") and v <= 0):
            raise ValueError(f"阈值错误 {k}")
    if (limits["heat_base_c"] > limits["cool_base_c"] or limits["humid_pct"] > 100
            or min(limits["peer_ratio"], limits["spike_ratio"]) <= 1):
        raise ValueError("请检查温度基准、湿度或倍数设置")
    return limits


def read(path, fields):
    with path.open(encoding="utf-8-sig", newline="") as fp:
        reader = csv.reader(fp)
        head = [s.strip() for s in next(reader, [])]
        if not set(fields.split()) <= set(head) or len(head) != len(set(head)) or "" in head:
            raise ValueError(f"{path.name} 表头必须唯一，且包含 {fields}")
        data = []
        for line, row in enumerate(reader, 2):
            if len(row) != len(head) or reader.line_num != line:
                raise ValueError(f"{path.name} 第 {line} 行列数不一致或含跨行记录")
            data.append({k: v.strip() for k, v in zip(head, row)})
    if not data:
        raise ValueError(f"{path.name} 没有数据")
    return data


def number(row, key, line, low=0, high=math.inf):
    try:
        value = float(row[key])
        if math.isfinite(value) and low <= value <= high:
            return value
    except ValueError:
        pass
    raise ValueError(f"第 {line} 行 {key} 缺失或无效，不会按零处理")


def series(path, fields):
    rows = read(path, "timestamp " + fields)
    times = []
    for i, row in enumerate(rows, 2):
        try:
            dt = datetime.fromisoformat(row["timestamp"])
            if len(row["timestamp"]) < 13 or dt.tzinfo or dt.minute or dt.second or dt.microsecond:
                raise ValueError
        except ValueError:
            raise ValueError(f"{path.name} 第 {i} 行需要本地整点 YYYY-MM-DD HH:00") from None
        if times and dt - times[-1] != timedelta(hours=1):
            raise ValueError(f"{path.name} 第 {i} 行时间重复、倒序或有缺口，上一时刻 {times[-1]}")
        if times and dt.year != times[0].year:
            raise ValueError("请按自然年分开导出，一次最多处理一个自然年")
        times.append(dt)
    return times, rows


def energy(path, rules):
    times, rows = series(path, "base_kwh")
    cols = ["base_kwh"] + [k for k in rows[0] if k not in ("timestamp", "occupied", "base_kwh")]
    if any(not k.endswith("_kwh") or not k[:-4] for k in cols):
        raise ValueError("方案列请命名为 方案名称_kwh，勿把功率、分项或温度列当作方案")
    data = {k: [number(r, k, i) for i, r in enumerate(rows, 2)] for k in cols}
    occ = []
    for i, row in enumerate(rows, 2):
        flag = row.get("occupied", "")
        if "occupied" in row and flag not in ("0", "1"):
            raise ValueError(f"第 {i} 行 occupied 应为 0 或 1")
        occ.append(int(flag) if flag else None)
    base = data["base_kwh"]
    total = math.fsum(base)
    cases, months, flags = [], [], []
    for k, values in data.items():
        used = math.fsum(values)
        peak = max(values)
        cases.append(["基准" if k == "base_kwh" else k[:-4], used, total-used,
                      (total-used)/total if total else None, peak,
                      times[values.index(peak)].strftime("%m-%d %H:%M")])
    active = [v for v, use in zip(base, occ) if use == 1]
    typical = median(active) if active else None
    groups, by_month = defaultdict(list), defaultdict(list)
    for i, t in enumerate(times):
        groups[(t.hour, occ[i])].append(base[i])
        by_month[t.month].append(i)
    typicals = {k: median(v) for k, v in groups.items() if len(v) >= 5}
    for m, ix in by_month.items():
        months.append([f"{m}月", math.fsum(base[i] for i in ix),
                       math.fsum(base[i] for i in ix if occ[i] == 0) if occ[0] is not None else None,
                       max(base[i] for i in ix), len(ix)])
    for i, (t, v, use) in enumerate(zip(times, base, occ)):
        ref = typicals.get((t.hour, use))
        notes = []
        if use == 0 and typical and v > typical * rules["off_ratio"]:
            notes.append("非使用时段用电高，查设备时刻表")
        if ref is not None and v > ref*rules["spike_ratio"] and v-ref >= rules["min_rise_kwh"]:
            notes.append("同一时段突增，查分项电表及单位")
        if use == 1 and v == 0:
            notes.append("使用时段零用电，查缺测或停机")
        if notes:
            flags.append([t.strftime("%m-%d %H:%M"), i+2, {0:"非使用", 1:"使用", None:"未知"}[use],
                          v, ref, "；".join(notes)])
    return times, cases, months, flags


def rooms(path, rules):
    data = read(path, "room_id name area_m2 cooling_kw heating_kw")
    result, peers, seen = [], defaultdict(list), set()
    for i, r in enumerate(data, 2):
        uid = r["room_id"]
        if not uid or uid in seen or not r["name"]:
            raise ValueError(f"第 {i} 行房间编号为空或重复，或缺少房间名")
        seen.add(uid)
        area = number(r, "area_m2", i)
        if area <= 0:
            raise ValueError(f"{uid} 面积必须大于零")
        kw = [number(r, k, i) if r[k] else None for k in ("cooling_kw", "heating_kw")]
        intensity = [v*1000/area if v is not None else None for v in kw]
        typ = r.get("space_type", "")
        row = [uid, r["name"], typ, area, *kw, *intensity]
        result.append(row)
        if typ:
            peers[typ].append(row)
    medians = {}
    for typ, group in peers.items():
        for idx in (6, 7):
            vals = [r[idx] for r in group if r[idx] is not None]
            if len(vals) >= 3:
                medians[typ, idx] = median(vals)
    for row in result:
        notes = []
        for idx, label, cutoff in [(6, "冷", "cooling_w_m2"), (7, "热", "heating_w_m2")]:
            v, ref = row[idx], medians.get((row[2], idx))
            if v is None:
                notes.append(label+"负荷缺失")
            elif v == 0:
                notes.append(label+"负荷为零，查空调范围")
            elif v > rules[cutoff]:
                notes.append(label+"负荷偏高，查面积与单位")
            elif ref and not ref/rules["peer_ratio"] <= v <= ref*rules["peer_ratio"]:
                notes.append(label+"负荷偏离同类中位数")
        row.append("；".join(notes))
    return result


def weather(path, rules):
    times, rows = series(path, "dry_bulb_c rh_pct")
    days = defaultdict(list)
    for i, (t, r) in enumerate(zip(times, rows), 2):
        days[t.date()].append((number(r, "dry_bulb_c", i, -100, 80), number(r, "rh_pct", i, 0, 100)))
    months = defaultdict(list)
    for day, obs in days.items():
        if len(obs) != 24:
            raise ValueError(f"气象日 {day} 不足 24 小时，不能计算日均温度和度日数")
        months[day.month].append(obs)
    result = []
    for m, group in months.items():
        temp = [v for day in group for v, _ in day]
        rh = [v for day in group for _, v in day]
        means = [math.fsum(v for v, _ in day)/24 for day in group]
        result.append([f"{m}月", len(group), math.fsum(temp)/len(temp), min(temp), max(temp),
                       math.fsum(rh)/len(rh), sum(v >= rules["humid_pct"] for v in rh),
                       sum(max(0, rules["heat_base_c"]-v) for v in means),
                       sum(max(0, v-rules["cool_base_c"]) for v in means)])
    return times, result


def analyze(folder):
    folder = Path(folder)
    rules = settings(folder)
    data = dict(cases=[], monthly=[], alerts=[], rooms=[], weather=[], limits=rules)
    times = []
    if (folder/"hourly.csv").is_file():
        times, data["cases"], data["monthly"], data["alerts"] = energy(folder/"hourly.csv", rules)
    if (folder/"rooms.csv").is_file():
        data["rooms"] = rooms(folder/"rooms.csv", rules)
    if (folder/"weather.csv").is_file():
        dates, data["weather"] = weather(folder/"weather.csv", rules)
        if times and dates != times:
            raise ValueError("用电与气象时间范围不同，请对齐或分文件夹运行")
        times = dates
    if not times and not data["rooms"]:
        raise ValueError("请选择含 hourly.csv、rooms.csv 或 weather.csv 的目录")
    data["period"] = "仅房间数据"
    if times:
        full = len(times) == (8784 if calendar.isleap(times[0].year) else 8760)
        data["period"] = (f"{times[0]:%Y-%m-%d %H:%M} 至 {times[-1]:%m-%d %H:%M}，"
                          f"{len(times)} 小时" + ("（全年）" if full else "（部分时段）"))
    data["schedule"] = bool(data["monthly"] and data["monthly"][0][2] is not None)
    return data
