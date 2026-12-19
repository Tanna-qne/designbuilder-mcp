"""Local file picker and launcher for review.py. No web or API dependencies."""
from pathlib import Path
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, ttk, messagebox

from review import HERE, Session, parser


def options(fields, memory, model):
    for key in ("source", "directory", "project", "version"):
        if not fields[key]:
            raise ValueError("请填写原文件、输出目录、项目代号和参数版本")
    if bool(fields["lpd"]) != bool(fields["oa"]):
        raise ValueError("请同时选照明和新风参数表，或都留空使用演示参数")
    if fields["lpd"] and fields["version"].upper() == "DEMO":
        raise ValueError("使用自选参数时，请填写实际版本")
    args = [fields["source"]]
    for key in ("directory", "project", "version", "unit", "lpd", "oa", "decisions", "ez"):
        if fields[key]:
            args.append("--" + key + "=" + fields[key])
    if memory:
        args.append("--remember")
    if model:
        args.append("--gbxml")
    try:
        return parser().parse_args(args)
    except SystemExit as err:
        raise ValueError("请检查参数和 Ez 数值") from err


def main():
    root = tk.Tk()
    root.title("房间复核  ·  DXF / 照明 / 新风")
    root.minsize(660, 520)
    panel = ttk.Frame(root, padding=18)
    panel.pack(fill="both", expand=True)
    panel.columnconfigure(1, weight=1)
    ttk.Label(panel, text="房间复核", font=("TkDefaultFont", 17, "bold"),
              foreground="#145b50").grid(row=0, column=0, sticky="w")
    ttk.Label(panel, text="本机计算   /   两张参数表均留空时，仅作演示").grid(row=0,column=1,sticky="w")
    fields = {}

    def browse(key):
        if key == "directory":
            path = filedialog.askdirectory()
        else:
            pattern = {"source": "*.csv *.json *.dxf", "decisions": "*.xlsx"}.get(key, "*.csv")
            path = filedialog.askopenfilename(filetypes=[("输入文件", pattern), ("全部文件", "*")])
        if path:
            fields[key].set(path)

    for i, (key, label, default) in enumerate([
            ("source", "原始图纸或清单", sys.argv[1] if len(sys.argv)>1 else ""),
            ("directory", "本地输出目录", ""), ("project", "项目代号", ""),
            ("version", "参数版本", "DEMO"), ("unit", "DXF 单位", "auto"),
            ("ez", "默认 Ez", "1"), ("lpd", "照明参数 CSV", ""),
            ("oa", "新风参数 CSV", ""), ("decisions", "回填复核表（可选）", "")], 1):
        var = fields[key] = tk.StringVar(value=default)
        ttk.Label(panel, text=label).grid(row=i, column=0, sticky="w", padx=(0, 12))
        if key == "unit":
            widget = ttk.Combobox(panel, textvariable=var, values=("auto", "mm", "m", "inch"), state="readonly")
        else:
            widget = ttk.Entry(panel, textvariable=var, width=46)
        widget.grid(row=i, column=1, sticky="ew", pady=5)
        if key in ("source", "directory", "lpd", "oa", "decisions"):
            ttk.Button(panel, text="浏览", command=lambda k=key: browse(k)).grid(row=i, column=2, padx=(8,0))
    memory, model = tk.BooleanVar(), tk.BooleanVar()
    ttk.Checkbutton(panel, text="启用项目记忆（仅记录复核表里选了「是」的分类）",
                    variable=memory).grid(row=10, columnspan=3, sticky="w", pady=(8, 0))
    ttk.Checkbutton(panel, text="另存 gbXML 几何初稿（层高 3 m，窗墙比 15%，需另行核对）",
                    variable=model).grid(row=11, columnspan=3, sticky="w")
    status = tk.StringVar(value="请选仓库外的本地目录。演示可使用同目录中的 example.csv。")
    ttk.Label(panel, textvariable=status, wraplength=600, foreground="#145b50").grid(
        row=12, columnspan=3, sticky="w", pady=12)
    events = queue.Queue()

    def work(opts):
        try:
            session = Session(opts)
            out = session.save(opts.gbxml)
            count = sum(bool(r["review"]) for r in session.rows)
            msg = ("演示" if session.project.demo else "自选参数") + (
                f"  ·  {len(session.rows)} 间，{count} 间待复核，未分配图块 {len(session.unassigned)} 个")
            events.put((out, msg, session.messages))
        except Exception as e:
            events.put((None, str(e), []))

    def poll():
        try:
            out, message, warnings = events.get_nowait()
        except queue.Empty:
            root.after(120, poll)
            return
        go.configure(state="normal")
        if not out:
            status.set("本次处理未完成")
            messagebox.showerror("请检查输入", message)
            return
        status.set(message + "\n" + str(out))
        if any(warnings):
            messagebox.showwarning("请核对模型", "\n".join(warnings)[-1200:])
        if sys.platform == "win32":
            os.startfile(str(out))
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(out)])

    def run():
        try:
            opts = options({k: v.get().strip() for k, v in fields.items()}, memory.get(), model.get())
        except ValueError as err:
            messagebox.showerror("输入不完整", str(err))
            return
        go.configure(state="disabled")
        status.set("正在本地处理，请稍候…")
        threading.Thread(target=work, args=(opts,)).start()
        root.after(120, poll)

    go = ttk.Button(panel, text="生成新复核表", command=run)
    go.grid(row=13, columnspan=3, sticky="ew")
    root.mainloop()


if __name__ == "__main__":
    main()
