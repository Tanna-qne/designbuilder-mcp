"""Local standard time, hour beginning, 24 samples per date."""
from collections import defaultdict
from datetime import date, datetime, timedelta
import math
from prep_io import number, read_csv, save

CHANNELS = ["occupied", "people", "lighting", "equipment", "hvac"]
FIELDS = ["day_type", "start", "end", *CHANNELS]
SUMMARY = ["月份", "总小时", "使用小时", "人员等效小时", "照明等效小时", "设备等效小时", "空调等效小时"]


def day_profiles(path):
    profiles = {}
    for n, row in enumerate(read_csv(path, FIELDS, []), 2):
        label = f"{path.name} 第 {n} 行 "
        kind = row["day_type"]
        start, end = [number(row[k], label+k, integer=True, high=24) for k in ("start", "end")]
        if not kind or start >= end:
            raise ValueError(label+"日类型必填，跨夜区间请在 0 点拆分")
        values = [number(row[c], label+c, high=1, integer=(c == "occupied")) for c in CHANNELS]
        hours = profiles.setdefault(kind, [None]*24)
        for h in range(start, end):
            if hours[h] is not None:
                raise ValueError(label+f"{kind} 的 {h} 点重复")
            hours[h] = values
    for kind, hours in profiles.items():
        if None in hours:
            raise ValueError(f"{kind} 未覆盖 {hours.index(None)} 点")
    if not {"workday", "weekend"} <= profiles.keys():
        raise ValueError("profiles.csv 至少需要 workday 和 weekend")
    return profiles


def build(folder, year):
    year = number(year, "年份", positive=True, integer=True, high=9998)
    profiles = day_profiles(folder/"profiles.csv")
    override = {}
    if (folder/"calendar.csv").is_file():
        for row in read_csv(folder/"calendar.csv", ["date", "day_type"], []):
            d = date.fromisoformat(row["date"])
            if d.year != year or d in override or row["day_type"] not in profiles:
                raise ValueError(f"{d} 年份不符、重复日期或未知日类型")
            override[d] = row["day_type"]
    hours, months = [], defaultdict(list)
    d = date(year, 1, 1)
    while d.year == year:
        kind = override.get(d, "workday" if d.weekday() < 5 else "weekend")
        for h, values in enumerate(profiles[kind]):
            hours.append([f"{d.isoformat()} {h:02}:00", *values, kind])
            months[d.month].append(values)
        d += timedelta(days=1)
    summary = [[m, len(rows), *[round(math.fsum(vals), 6) for vals in zip(*rows)]]
               for m, rows in months.items()]
    return hours, summary


def attach(source, hours, dest):
    """Create an aligned copy for results_review. Never impute missing meter data."""
    rows = read_csv(source, ["timestamp", "base_kwh"])
    cols = [k for k in rows[0] if k not in ("timestamp", "occupied")]
    if any(not k.endswith("_kwh") or len(k) <= 4 or k.startswith(("=", "+", "-", "@")) for k in cols):
        raise ValueError("hourly.csv 除 timestamp、occupied 外仅接受 名称_kwh 列")
    lookup = {r[0]: r[1] for r in hours}
    output = []
    last = None
    for i, row in enumerate(rows, 2):
        stamp = row["timestamp"]
        if stamp not in lookup:
            raise ValueError(f"hourly.csv 第 {i} 行需同年整点 YYYY-MM-DD HH:00")
        now = datetime.fromisoformat(stamp)
        if last and now - last != timedelta(hours=1):
            raise ValueError(f"hourly.csv 第 {i} 行时间不连续")
        last = now
        flag = lookup[stamp]
        if "occupied" in row and row["occupied"] != str(flag):
            raise ValueError(f"{stamp} 现有 occupied 与新时刻表不一致，请先核对")
        output.append([stamp, flag, *[number(row[c], f"第 {i} 行 {c}") for c in cols]])
    target = dest/"results_ready"
    target.mkdir()
    save(target/"hourly.csv", ["timestamp", "occupied", *cols], output)


def run(folder, year, dest):
    hours, summary = build(folder, year)
    if (folder/"hourly.csv").exists():
        attach(folder/"hourly.csv", hours, dest)
    save(dest/"schedule.csv", ["timestamp", *CHANNELS, "day_type"], hours)
    save(dest/"monthly_hours.csv", SUMMARY, summary)
    return summary
