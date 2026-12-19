"""Offline prep from a project folder. The demo needs only the standard library."""
import argparse
import csv
from datetime import datetime
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import envelope
import examples
from prep_io import number
import preview
import revisions
import timetable


def plan(folder, stem):
    choices = [p for p in folder.iterdir() if p.stem.lower() == stem and p.is_file()
               and p.suffix.lower() in (".dxf", ".csv", ".json", ".dwg")]
    if len(choices) > 1:
        raise ValueError(f"请只保留一份 {stem} 版本的房间清单或图纸")
    return choices[0] if choices else None


def run(folder=None, out=None, year=None, tolerance=0.1, **options):
    demo = folder is None
    if not demo:
        folder = Path(folder).resolve()
        if not folder.is_dir():
            raise ValueError("请选择输入目录")
    target = Path(out).resolve() if out else (Path.home()/"EnergyPractice" if demo else folder)
    tolerance = number(tolerance, "面积容差")
    if options.get("scale") is not None:
        options["scale"] = number(options["scale"], "图纸比例", positive=True)
    target.mkdir(parents=True, exist_ok=True)
    prefix = ("demo-" if demo else "prep-")+datetime.now().strftime("%Y%m%d-%H%M%S-")
    with TemporaryDirectory(prefix="building-", dir=target) as tmp:
        work = Path(tmp)
        dest = work/"reports"
        dest.mkdir()
        if demo:
            folder = dest/"input"
            year = number(2027 if year is None else year, "年份", positive=True, integer=True, high=9998)
            examples.write(folder, year)
        old, new = plan(folder, "old"), plan(folder, "new")
        if bool(old) != bool(new):
            raise ValueError("比较需要 old 和 new 两个文件")
        changes = walls = hours = None
        if old:
            changes = revisions.run(old, new, dest, dict(options, tolerance=tolerance))
        if (folder/"layers.csv").exists():
            walls = envelope.run(folder/"layers.csv", dest)
        if (folder/"profiles.csv").exists():
            if year is None:
                if not (folder/"year.txt").exists():
                    raise ValueError("请用 year.txt 或 --year 指定时刻表年份")
                year = (folder/"year.txt").read_text(encoding="utf-8-sig").strip()
            year = number(year, "年份", positive=True, integer=True, high=9998)
            hours = timetable.run(folder, year, dest)
        elif (folder/"calendar.csv").exists() or (folder/"hourly.csv").exists():
            raise ValueError("calendar.csv 或 hourly.csv 需要搭配 profiles.csv 使用")
        if not any([changes, walls, hours]):
            raise ValueError("未找到 old 和 new、layers.csv 或 profiles.csv，请参考演示目录")
        preview.write(dest, demo or (folder/"DEMO.txt").exists(), year, tolerance, changes, walls, hours)
        final = target/(prefix+work.name[-8:])
        if final.exists():
            raise FileExistsError(final)
        dest.rename(final)
    return final


def main():
    parser = argparse.ArgumentParser(description="本机建模准备工具")
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("folder", nargs="?", help="输入目录")
    choice.add_argument("--demo", action="store_true", help="生成练习数据和报告")
    parser.add_argument("--out", help="输出根目录，默认在输入目录下新建子目录")
    parser.add_argument("--year", type=int, help="时刻表年份，优先于 year.txt")
    parser.add_argument("--tolerance", type=float, default=0.1, help="面积差异容差 m²")
    parser.add_argument("--scale", type=float, help="两张 DXF 的图纸单位折合多少米")
    for name in ("wall", "label", "bridge"):
        parser.add_argument("--"+name, help="DXF 图层筛选")
    args = vars(parser.parse_args())
    if not args.pop("demo") and not args["folder"]:
        try:
            import tkinter as tk
            from tkinter import filedialog
            root = tk.Tk()
            root.withdraw()
            args["folder"] = filedialog.askdirectory(title="选择建模准备资料目录")
            root.destroy()
            if not args["folder"]:
                return 0
        except Exception as exc:
            print(f"无法选择文件夹，请用命令行传入目录。{exc}", file=sys.stderr)
            return 1
    try:
        output = run(**args)
    except (OSError, ValueError, csv.Error, OverflowError) as exc:
        print(f"未生成报告。{exc}", file=sys.stderr)
        return 1
    print("复核单", output/"report.html")
    if sys.platform == "win32" and len(sys.argv) <= 2:
        try:
            os.startfile(str(output))
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
