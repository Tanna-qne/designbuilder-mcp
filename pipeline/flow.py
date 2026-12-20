"""One local folder in, one new run directory out. No solver or web service."""
import argparse
import json
import csv
from datetime import datetime
import os
from pathlib import Path
import shutil
import sys
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(HERE),str(ROOT/"model_prep"),str(ROOT/"results_review")]

import analysis_core
import report
import prepare
import preview
import envelope
import revisions
import timetable
from prep_io import number, save, read_csv
import airloads
import dashboard
import facade
import peaks
import sample


def preflight(src, out, data):
    """Reuse the prep modules without forcing unrelated hourly inputs into that stage."""
    log = data["log"]
    old, new = prepare.plan(src,"old"), prepare.plan(src,"new")
    if old and not new:
        raise ValueError("提供了 old 但缺少 new")
    changes = walls = hours = year = None
    if old:
        changes = revisions.run(old,new,out,{"tolerance":0.1})
        log.append(["版本比对",f"{len(changes)} 条记录 · model/changes.csv"])
    plan = prepare.plan(src,"plan")
    if not plan and new and new.suffix.lower() in (".dxf",".json"):
        plan = out/"new"/"rooms.json" if old and new.suffix.lower()==".dxf" else new
        if plan.suffix.lower()==".json" and old:
            doc=json.loads(plan.read_text(encoding="utf-8-sig"))
            if not all("polygon_m" in r for r in doc["rooms"]):
                plan=None
                log.append(["几何提取","新版清单缺轮廓，仅比对房间记录"])
    if plan:
        count,edges = facade.extract(plan,out)
        log.append(["几何提取",f"{count} 间房、{edges} 段候选外墙。核对 model 下的两个 candidate 文件，补齐再运行。"])
    if (src/"layers.csv").is_file():
        walls = envelope.run(src/"layers.csv", out)
        log.append(["围护结构",f"{len(walls)} 个构件，{sum(r[-1]=='超过目标' for r in walls)} 个超过输入目标"])
    if (src/"profiles.csv").is_file():
        if not (src/"year.txt").is_file():
            raise ValueError("profiles.csv 需同目录 year.txt 指定年份")
        year = number((src/"year.txt").read_text(encoding="utf-8-sig").strip(),
                      "年份",positive=True,integer=True,high=9998)
        hours = timetable.run(src,year,out)
        log.append(["时刻表",f"{year} 年 {sum(h[1] for h in hours)} 小时 · model/schedule.csv"])
    elif (src/"calendar.csv").is_file():
        raise ValueError("有 calendar.csv 时需提供 profiles.csv")
    if changes or walls or hours:
        preview.write(out,data["demo"],year,0.1,changes,walls,hours)
        log.append(["建模准备","model/report.html"])
    bins = {}
    if (src/"walls.csv").is_file():
        bins,data["facade"] = facade.evaluate(src,out)
        log.append(["窗墙比","已按面积加权 · model/wwr.csv"])
    elif (src/"north.txt").exists():
        raise ValueError("已提供 north.txt，请补充核对后的 walls.csv")
    zonefile = src/"zones.csv"
    if not zonefile.is_file() and new and new.suffix.lower()==".csv":
        ids = [r.get("room_id") for r in read_csv(new, ["name"])]
        if all(ids) and len(set(ids))==len(ids):
            zonefile = new
        elif old:
            log.append(["分区跳过","新版房间清单缺全局唯一编号，请另备 zones.csv"])
        else:
            raise ValueError("单独的 new.csv 用于分区，需要全局唯一 room_id")
    if zonefile.is_file():
        data["zones"] = facade.zones(zonefile,out,bins)
        log.append(["热区建议","model/zones.csv · 不改动实际模型"])
    if (src/"air.csv").exists():
        data["air"] = airloads.run(src/"air.csv",out)
        log.append(["空气状态和新风","model/air_states.csv · model/fresh_air.csv"])
    return year


def evaluate(src, out, data, year, temp):
    log = data["log"]
    systems = {r[0]:r[4] for r in data.get("zones",[])}
    times = []
    if any((src/name).is_file() for name in ("hourly.csv","rooms.csv","weather.csv")):
        # Previous review reads a folder. Stage only explicitly supported local inputs.
        chosen = temp/"review_input"
        chosen.mkdir()
        for name in ("hourly.csv","rooms.csv","weather.csv","limits.json"):
            f = src/name
            if name=="hourly.csv" and (out/"model"/"results_ready"/name).is_file():
                f=out/"model"/"results_ready"/name
            if f.is_file():
                shutil.copyfile(f,chosen/name)
        review = data["review"] = analysis_core.analyze(chosen)
        review_dir = out/"review"
        review_dir.mkdir()
        report.export(review,review_dir,data["demo"])
        log.append(["模拟复核",f'{review["period"]} · review/建筑能耗复核.xlsx'])
        if review["cases"]:
            data["energy"]=peaks.energy_stats(chosen,review_dir)
            times=data["energy"][1]
        elif review["weather"]:
            times,_ = analysis_core.series(chosen/"weather.csv","dry_bulb_c rh_pct")
    if any((src/(k+".csv")).is_file() for k in peaks.TYPES):
        loads = out/"loads"
        loads.mkdir()
        if not times:
            name=next(k for k in peaks.TYPES if (src/(k+".csv")).is_file())
            times,_=analysis_core.series(src/(name+".csv"),"")
        data["peaks"]=peaks.compute(src,loads,times,systems)
        log.append(["逐时冷热负荷",f"{len(times)} 个小时 · loads/peaks.csv · 各范围持续曲线 CSV"])
    if times:
        if year and year != times[0].year:
            raise ValueError("时刻表年份和逐时文件不一致")
        data["scope"]=f"{times[0]:%Y-%m-%d %H:%M} 至 {times[-1]:%Y-%m-%d %H:%M} · {len(times):,} 小时"
    else:
        data["scope"]="建模准备 · 暂无逐时结果"
    if not log:
        raise ValueError("未发现支持的输入文件。请选包含 CSV 或图纸的目录，参考 demo 的 input 文件夹。")
    if not times:
        log.append(["下一步","完成模拟后，将规范化的逐时 CSV 放回输入目录再运行。"])
    save(out/"run_log.csv",["步骤","处理结果"],log)
    dashboard.write(out,data)


def run(folder=None, output=None):
    demo = folder is None
    src = None if demo else Path(folder).resolve()
    if not demo and not src.is_dir():
        raise ValueError("请选择本地项目目录")
    parent = Path(output).resolve() if output else (Path.home()/"EnergyPractice" if demo else src)
    if parent == ROOT or ROOT in parent.parents:
        raise ValueError("请将结果保存在仓库外的本地项目目录，可用 --out 另选")
    parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="flow-",dir=parent) as t:
        temp=Path(t)
        out=temp/"output"
        out.mkdir()
        if demo:
            src=out/"input"
            sample.write(src)
        data={"demo":demo or (src/"DEMO.txt").exists(),"log":[]}
        model=out/"model"
        model.mkdir()
        year=preflight(src,model,data)
        if not any(model.iterdir()):
            model.rmdir()
        evaluate(src,out,data,year,temp)
        prefix = "practice" if data["demo"] else "review"
        dest=parent/f"{prefix}-{datetime.now():%Y%m%d-%H%M%S}-{temp.name[-8:]}"
        if dest.exists():
            raise FileExistsError(dest)
        out.rename(dest)
    return dest


def batch(parent, output=None):
    """Run sibling project directories independently, preserving successes after errors."""
    parent = Path(parent).resolve()
    if not parent.is_dir():
        raise ValueError("批处理需要一个父目录")
    target = Path(output).resolve() if output else parent/"_reports"
    if target == ROOT or ROOT in target.parents:
        raise ValueError("请选择仓库外的结果目录")
    folders = sorted(p for p in parent.iterdir() if p.is_dir() and not p.is_symlink()
                     and not p.name.startswith((".", "_")) and p.resolve()!=target
                     and not (p/"dashboard.html").exists())
    if not folders:
        raise ValueError("批处理未找到项目子目录")
    target.mkdir(parents=True,exist_ok=True)
    dest = Path(tempfile.mkdtemp(prefix="batch-",dir=target))
    results = []
    for folder in folders:
        try:
            run_dir = run(folder,dest)
            results.append([folder.name,"完成",run_dir.name+"/dashboard.html",""])
        except Exception as exc:
            results.append([folder.name,"未完成","",str(exc)])
    save(dest/"index.csv",["项目","结果","看板相对路径","检查提示"],results)
    links = []
    for name,status,path,issue in results:
        content = f'<a href="{path}">查看结果</a>' if path else dashboard.fmt(issue)
        links.append(f"<tr><td>{dashboard.fmt(name)}</td><td>{status}</td><td>{content}</td></tr>")
    (dest/"index.html").write_text(
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>批量复核</title>'
        '<meta name="viewport" content="width=device-width,initial-scale=1"><style>'+dashboard.CSS+
        '</style><body><main><section><h1>批量复核</h1><table><tr><th>项目</th><th>状态</th><th>报告或错误信息</th></tr>'+
        "".join(links)+'</table></section></main></body></html>',encoding="utf-8")
    return dest, sum(r[1]=="未完成" for r in results)


def main():
    parser = argparse.ArgumentParser(description="建筑性能离线流水线")
    choice=parser.add_mutually_exclusive_group()
    choice.add_argument("--demo",action="store_true",help="生成全年练习数据并运行")
    choice.add_argument("project",nargs="?",help="包含输入文件的目录，留空则弹出文件夹选择框")
    parser.add_argument("--batch",action="store_true",help="将所选目录下每个子目录视为一个项目")
    parser.add_argument("--out",help="结果根目录")
    args=parser.parse_args()
    if args.demo and args.batch:
        parser.error("--demo 与 --batch 请选择其一")
    if not args.demo and not args.project:
        try:
            import tkinter as tk
            from tkinter import filedialog
            root=tk.Tk()
            root.withdraw()
            args.project=filedialog.askdirectory(title="选择本地项目资料目录")
            root.destroy()
            if not args.project:
                return 0
        except Exception as exc:
            print(f"请在命令行指定文件夹。{exc}",file=sys.stderr)
            return 1
    try:
        if args.batch:
            dest, failed = batch(args.project,args.out)
            entry = dest/"index.html"
            print(f"未完成项目 {failed} 个，详见汇总表")
        else:
            dest=run(args.project,args.out)
            entry=dest/"dashboard.html"
            failed=0
    except (ValueError,OSError,OverflowError,ImportError,csv.Error,zipfile.BadZipFile) as exc:
        print(f"未生成新报告。{exc}",file=sys.stderr)
        return 1
    print("打开本地看板",entry)
    if sys.platform=="win32" and len(sys.argv)<=2:
        try:
            os.startfile(str(entry))
        except OSError:
            pass
    return 1 if failed else 0


if __name__=="__main__":
    sys.exit(main())
