"""Combine existing synthetic room and annual fixtures, with staggered peaks."""
import csv
import math
from datetime import datetime
import examples
import practice_data
import airloads
import facade
from prep_io import save, read_csv


def write(folder):
    practice_data.write(folder)
    seed = folder/"examples"
    examples.write(seed,2025)
    for name in ("layers.csv","profiles.csv","year.txt"):
        (seed/name).rename(folder/name)
    for f in seed.iterdir():
        f.unlink()
    seed.rmdir()
    room_table = read_csv(folder/"rooms.csv",["room_id"])
    zone = []
    for i,r in enumerate(room_table):
        zone.append([r["room_id"],r["name"],r["area_m2"],"1F",r["space_type"],
                     "AHU-1" if i<4 else "AHU-2","办公日",["R02","R01","","","","",""][i],
                     "内区" if i>=4 else ""])
    head = "room_id name area_m2 floor space_type system schedule adjacent exposure".split()
    save(folder/"new.csv",head,zone)
    old = [r[:] for r in zone]
    old[2][2] = 28
    save(folder/"old.csv",head,old)
    (folder/"north.txt").write_text("0",encoding="utf-8")
    save(folder/"walls.csv",facade.FACES,[
        ["W1","R01",0,0,15,0,3.5,16],["W2","R02",15,0,18,0,3.5,5],
        ["W3","R03",18,0,18,5,3.5,7],["W4","R04",18,5,10,5,3.5,12]])
    save(folder/"air.csv",airloads.INPUT,[["夏季",35,60,26,50,101.325,1200],
                                        ["冬季",2,60,20,40,101.325,1200]])
    weather = read_csv(folder/"weather.csv",["timestamp"])
    for mode, cap in [("cooling",[45,2.2,12.16,5.5,2.7,2.6,0]),("heating",[23,1.3,1.8,2.4,1.4,1,0])]:
        with (folder/(mode+".csv")).open("x",newline="",encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["timestamp",*[r[0] for r in zone]])
            for t in weather:
                stamp = datetime.fromisoformat(t["timestamp"])
                temp = float(t["dry_bulb_c"])
                severity = max(0,temp-17)/17 if mode=="cooling" else max(0,16-temp)/16
                use = 1 if stamp.weekday()<5 and 7<=stamp.hour<18 else 0.08
                w.writerow([t["timestamp"],*[round(v*severity*use*(.7+.3*math.cos((stamp.hour-9-i%4*2)*.6)),4)
                                             for i,v in enumerate(cap)]])
