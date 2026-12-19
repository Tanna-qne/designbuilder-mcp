"""Offline energy review. Run with --demo, a CSV directory, or the folder chooser."""
import argparse
from pathlib import Path
import tempfile
import sys
import csv
from zipfile import BadZipFile
from analysis_core import analyze
import practice_data
from report import export


def run(source=None, out=None):
    demo = source is None
    if not demo:
        source = Path(source).resolve()
        data = analyze(source)
    parent = Path(out).resolve() if out else (Path.home()/"EnergyPractice" if demo else source)
    parent.mkdir(parents=True, exist_ok=True)
    dest = Path(tempfile.mkdtemp(prefix="demo-" if demo else "review-", dir=parent))
    if demo:
        source = dest/"input"
        practice_data.write(source)
        data = analyze(source)
    return export(data, dest, demo or (source/"DEMO.txt").exists())


def main():
    parser = argparse.ArgumentParser(description="建筑能耗复核，仅读取本地 CSV")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("folder", nargs="?", type=Path, help="输入文件夹，不指定则弹窗选择")
    group.add_argument("--demo", action="store_true", help="生成全年练习数据与报告")
    parser.add_argument("--out", type=Path, help="输出根目录，每次新建子目录")
    args = parser.parse_args()
    if not args.demo and args.folder is None:
        try:
            import tkinter as tk
            from tkinter import filedialog
            root = tk.Tk()
            root.withdraw()
            selected = filedialog.askdirectory(title="选择包含 CSV 的文件夹")
            root.destroy()
            if not selected:
                return 0
            args.folder = Path(selected)
        except Exception as err:
            print(f"无法显示选择框，请在命令行指定输入文件夹。{err}", file=sys.stderr)
            return 1
    try:
        book = run(args.folder, args.out)
    except (OSError, ValueError, OverflowError, csv.Error, BadZipFile) as err:
        print(f"未完成复核。{err}", file=sys.stderr)
        return 1
    print("报告已保存", book)
    if sys.platform == "win32" and len(sys.argv) <= 2:
        import os
        try:
            os.startfile(str(book.parent))
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
