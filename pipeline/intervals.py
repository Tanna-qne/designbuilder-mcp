"""Normalize explicitly mapped historical one-hour exports. No result synthesis."""
from datetime import datetime
import csv
import re

from prep_io import number, read_csv, save


def convert(path, dest, mapping, year, project):
    rows=read_csv(path,[])
    names=list(rows[0])
    hourly=dest.name=="hourly.csv"
    ending=names[:2]==["月","日"] and len(names)>2 and names[2] in (
        "時(1–24,該小時結束)","hour_end","时(1–24,该小时结束)")
    if ending and not year:
        raise ValueError(path.name+" 小时结束标记缺年份，请提供 year.txt")
    if not ending and names[0]!="timestamp":
        raise ValueError(path.name+" 缺 timestamp 或月、日、小时结束标记")
    cols=names[3 if ending else 1:]
    outcols, factors=[], []
    if set(mapping)-set(cols):
        raise ValueError(path.name+" 指定的原列不存在 "+str(sorted(set(mapping)-set(cols))))
    for c in cols:
        if c=="occupied" and hourly:
            outcols.append(c)
            factors.append(None)
            continue
        match=re.fullmatch(r"(.+?)\s*[\[(](W|kW|J|kWh)[\])]",c)
        unit=("kWh" if hourly else "kW")
        key=c
        if match:
            key,unit=match.groups()
        elif ending or any(k in c for k in "[]()"):
            raise ValueError(f"{path.name} {c} 缺少或不支持单位，需 [W] [kW] [J] 或 [kWh]")
        target=mapping.get(c,key)
        if not isinstance(target,str) or not target.strip() or target in ("occupied","timestamp"):
            raise ValueError(path.name+" 目标列无效")
        if hourly:
            if unit in ("W","kW"):
                raise ValueError("hourly.csv 只接受电量 kWh 或 J；不可将冷热功率当作电耗")
            if not target.endswith("_kwh") and match and c in mapping:
                target+="_kwh"
        elif unit in ("J","kWh") and c not in mapping:
            raise ValueError(f"{c} 请显式确认该列为一小时冷热能量，不能使用电表")
        factor={"kWh":1,"kW":1,"W":.001,"J":1/3600000}[unit]
        project["conversions"].append([path.name,c,unit,target,"kWh" if hourly else "kW",factor,60,
                                       "1–24 → 0–23" if ending else "小时起点"])
        outcols.append(target)
        factors.append(factor)
    if len(set(outcols))!=len(outcols):
        raise ValueError(path.name+" 目标 ID 重复，不得重复累计同一热区")
    def records():
        for i,r in enumerate(rows,2):
            if ending:
                try:
                    stamp=datetime(int(year),int(r["月"]),int(r["日"]),int(r[names[2]])-1)
                except (ValueError,OverflowError):
                    raise ValueError(f"{path.name} 第 {i} 行年月日或小时无效")
                stamp=stamp.isoformat(" ",timespec="minutes")
            else:
                stamp=r["timestamp"]
            yield [stamp,*[r[c] if k is None else number(r[c],f"{path.name} 第 {i} 行 {c}")*k
                           for c,k in zip(cols,factors)]]
    with dest.open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.writer(f)
        w.writerow(["timestamp",*outcols])
        w.writerows(records())
    return len(rows)
