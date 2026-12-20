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
import connect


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
        for row in data["zones"]:
            if row[0] in data["project"]["rooms"]:
                data["project"]["rooms"][row[0]]["suggestion"]=row[7]
        log.append(["热区建议","model/zones.csv · 不改动实际模型"])
    if (src/"air.csv").exists():
        data["air"] = airloads.run(src/"air.csv",out)
        log.append(["空气状态和新风","model/air_states.csv · model/fresh_air.csv"])
    return year


def evaluate(src, out, data, year, temp):
    log = data["log"]
    systems = {r[0]:r[4] for r in data.get("zones",[])}
    project=data["project"]
    systems=connect.load_links(src,project,systems)
    list_only=project.get("list_only")
    if list_only:
        log.append(["房间复核","仅输入面积与用途，未提供设计冷热负荷"])
    times = []
    if any((src/name).is_file() for name in ("hourly.csv","rooms.csv","weather.csv")
           if not (name=="rooms.csv" and list_only)):
        # Previous review reads a folder. Stage only explicitly supported local inputs.
        chosen = temp/"review_input"
        chosen.mkdir()
        for name in ("hourly.csv","rooms.csv","weather.csv","limits.json"):
            if list_only and name=="rooms.csv":
                continue
            f = src/name
            if name=="hourly.csv" and (out/"model"/"results_ready"/name).is_file():
                f=out/"model"/"results_ready"/name
            if f.is_file():
                shutil.copyfile(f,chosen/name)
        review = data["review"] = analysis_core.analyze(chosen)
        review_dir = out/"review"
        review_dir.mkdir(exist_ok=True)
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
        log.append(["下一步","本次只做建模准备。无历史逐时数据，跳过结果分析。"])
    connect.finish(src,out,data,data["history_dir"])
    save(out/"run_log.csv",["步骤","处理结果"],log)
    dashboard.write(out,data)


def run(folder=None, output=None, decisions=None):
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
        source=src
        src=temp/"project_input"
        data["history_dir"]=source/".review-history"
        project=connect.stage(source,src,out,data,decisions)
        year=preflight(src,model,data) or project["year"]
        connect.package_geometry(src,model,project)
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
            state=connect.contents(run_dir/"project.json")
            results.append([folder.name,state["status"],run_dir.name+"/dashboard.html",
                            f'{len(state["issues"])} 个复核项' if state["issues"] else ""])
        except Exception as exc:
            results.append([folder.name,"未完成","",str(exc)])
    save(dest/"failed_inputs.csv",["项目","输入文件","记录或错误","建议"],
         ([name,", ".join(sorted(p.name for p in (parent/name).iterdir() if p.is_file())),issue,
           "核对报错所列记录、单位、版本和编号后重试该项目"] for name,status,_,issue in results if status=="未完成"))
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
    parser.add_argument("--decisions",help="同一项目同版本的人工确认工作簿")
    parser.add_argument("--out",help="结果根目录")
    args=parser.parse_args()
    if args.decisions and (args.batch or args.demo):
        parser.error("批处理请在各项目内分别放置 decisions.xlsx")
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
            dest=run(args.project,args.out,args.decisions)
            entry=dest/"dashboard.html"
            failed=0
            print(connect.contents(dest/"project.json")["status"])
    except (ValueError,OSError,OverflowError,ImportError,csv.Error,zipfile.BadZipFile,KeyError,TypeError) as exc:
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