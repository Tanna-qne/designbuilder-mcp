"""Synthetic practice signals. The seven names and areas mirror lighting_oa/demo/office_7.csv."""
import csv
from datetime import datetime, timedelta
import json
from math import sin, pi

from analysis_core import DEFAULTS


def write(folder):
    folder.mkdir(parents=True, exist_ok=False)
    (folder/"limits.json").write_text(json.dumps(DEFAULTS, indent=2), encoding="utf-8")
    (folder/"DEMO.txt").write_text("合成练习数据，不代表真实项目、气象站或模拟结果。", encoding="utf-8")
    def file(name):
        return (folder/name).open("w", encoding="utf-8-sig", newline="")
    with file("rooms.csv") as f:
        csv.writer(f).writerows([
            ["room_id","name","space_type","area_m2","cooling_kw","heating_kw"],
            ["R01","Open Office 1F","办公",420,45,23],
            ["R02","Manager Office 1","办公",18,2.2,1.3],
            ["R03","Meeting Room A","会议",32,12.16,1.8],
            ["R04","Reception","接待",45,5.5,2.4],
            ["R05","Corridor 1F","走廊",60,2.7,1.4],
            ["R06","Pantry","茶水间",16,2.6,1],
            ["R07","Storage","库房",9,"",0]])
    with file("hourly.csv") as fp, file("weather.csv") as wf:
        e, w = csv.writer(fp), csv.writer(wf)
        e.writerow(["timestamp","occupied","base_kwh","照明改造_kwh","空调时控_kwh","延时运行_kwh"])
        w.writerow(["timestamp","dry_bulb_c","rh_pct"])
        for i in range(8760):
            dt = datetime(2025,1,1) + timedelta(hours=i)
            t = dt.strftime("%Y-%m-%d %H:%M")
            on = int(dt.weekday() < 5 and 8 <= dt.hour < 18)
            temp = 17 + 13*sin(2*pi*(i/24-110)/365) + 4*sin(2*pi*(dt.hour-9)/24)
            rh = 66 + 17*sin(2*pi*(dt.hour+3)/24) + 6*sin(i/71)
            w.writerow([t, round(temp,2), round(rh,2)])
            hvac = (max(0,temp-24)*1.4 + max(0,16-temp)*.7)*on
            kwh = 3 + 16*on + hvac
            if t in ("2025-07-12 02:00", "2025-07-12 03:00"):
                kwh = 36
            if t == "2025-08-11 11:00":
                kwh = 0
            e.writerow([t, on, round(kwh,3), round(max(0,kwh-2*on),3),
                        round(max(0,kwh-0.15*hvac) if on else min(3,kwh),3),
                        round(kwh+5*(dt.weekday()<5 and 18<=dt.hour<21),3)])
