"""Coincident space load and time-aligned energy summaries. SI, local clock hours."""
from collections import defaultdict
from math import fsum, sqrt
from statistics import mean
from analysis_core import series
from prep_io import number, save

LABELS = ["工况","范围","房间数","同时峰值 kW","首次峰值时刻","单间峰值之和 kW","同时系数","等效满载小时"]
TYPES = {"cooling":"冷","heating":"热"}


def compute(folder, dest, times, systems):
    heads, curves, monthly, peakroom, monthly_rows = [], [], {}, [], []
    for kind, label in TYPES.items():
        path = folder/(kind+".csv")
        if not path.exists():
            continue
        stamps, rows = series(path,"")
        if times and stamps!=times:
            raise ValueError(path.name+" 与其他逐时文件范围不一致")
        times = stamps
        ids = [c for c in rows[0] if c!="timestamp"]
        if not ids:
            raise ValueError(path.name+" 需要逐时房间列")
        if systems and set(ids)-systems.keys():
            raise ValueError(path.name+" 存在分区清单外的房间编号")
        groups = defaultdict(list)
        totals = [0.]*len(rows)
        maxima = {}
        for uid in ids:
            values = [number(r[uid], f"{path.name} 第 {n} 行 {uid}") for n,r in enumerate(rows,2)]
            maxima[uid] = max(values)
            peakroom.append([label,uid,maxima[uid],str(stamps[values.index(maxima[uid])])])
            if systems.get(uid):
                groups[systems[uid]].append(uid)
            for j,v in enumerate(values):
                totals[j] += v
        for system, keys in [(None,ids),*sorted(groups.items())]:
            profile = totals if system is None else [fsum(float(r[u]) for u in keys) for r in rows]
            tag = "全部输入房间" if system is None else "系统 "+system
            top = max(profile)
            individual = fsum(maxima[k] for k in keys)
            heads.append([label,tag,len(keys),top,stamps[profile.index(top)].strftime("%Y-%m-%d %H:%M"),
                          individual,top/individual if individual else None,fsum(profile)/top if top else None])
            ranked = sorted(range(len(profile)),key=lambda i:-profile[i])
            if system is None:
                curves.append([label,[profile[i] for i in ranked]])
                by_month = defaultdict(list)
                for i,t in enumerate(stamps):
                    by_month[t.month].append(profile[i])
                monthly[label] = []
                for m, vals in by_month.items():
                    monthly[label].append((m,max(vals)))
                    monthly_rows.append([label,m,len(vals),max(vals),fsum(vals)])
            yield_rows = ([label,tag,n,stamps[i].strftime("%Y-%m-%d %H:%M"),profile[i],
                           profile[i]/top if top else None] for n,i in enumerate(ranked,1))
            save(dest/f"{kind}_duration_{sum(h[0]==label for h in heads):03}.csv",
                 ["工况","范围","持续小时排序","原时刻","负荷 kW","相对峰值"],yield_rows)
    if heads:
        save(dest/"peaks.csv",LABELS,heads)
        save(dest/"load_months.csv",["工况","月份","小时","峰值 kW","累计热量 kWh"],monthly_rows)
        save(dest/"room_peaks.csv",["工况","房间编号","峰值 kW","首次峰值时刻"],peakroom)
    return heads,curves,monthly


def energy_stats(path, dest):
    times, rows = series(path/"hourly.csv","base_kwh")
    vals = [float(r["base_kwh"]) for r in rows]
    stats = []
    for label,mask in [("周一至周五",[t.weekday()<5 for t in times]),
                       ("周末",[t.weekday()>=5 for t in times]),
                       ("使用",[r.get("occupied")=="1" for r in rows]),
                       ("非使用",[r.get("occupied")=="0" for r in rows])]:
        group = [v for v,keep in zip(vals,mask) if keep]
        if group:
            stats.append([label,len(group),mean(group),fsum(group)])
    save(dest/"energy_periods.csv",["时段","小时数","每小时均值 kWh","合计 kWh"],stats)
    corr = None
    if (path/"weather.csv").exists():
        weather_times, weather = series(path/"weather.csv","dry_bulb_c")
        if times != weather_times:
            raise ValueError("气象与用电数据未对齐")
        temp = [float(r["dry_bulb_c"]) for r in weather]
        x0,y0 = mean(temp),mean(vals)
        xx = [x-x0 for x in temp]
        yy = [y-y0 for y in vals]
        den = sqrt(fsum(x*x for x in xx)*fsum(y*y for y in yy))
        if den:
            corr = fsum(x*y for x,y in zip(xx,yy))/den
    return stats,times,vals,corr
