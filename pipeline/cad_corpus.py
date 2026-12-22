"""Batch benchmark of raw drawings. Keep failed cases and original first-pass results."""
import argparse
import csv
import hashlib
from html import escape
import json
from pathlib import Path
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.parse import quote

ENTRY=Path(__file__).with_name("cad_drop.py")


def run_one(file, folder):
    path=folder/file.stem
    result=None
    try:
        result=subprocess.run([sys.executable,str(ENTRY),"--no-open","--out",str(path),str(file)],
                              capture_output=True,encoding="utf8",errors="replace",timeout=180)
        if result.returncode:
            reason=(result.stderr or result.stdout).strip().splitlines()[-1][:230]
            if "No enclosed rooms" in reason:
                reason="牆線未圍合成房間，需核對單位、封口和圖層"
            raise ValueError(reason)
        page=Path(result.stdout.strip().splitlines()[-1])
        obj=json.loads((page.parent/"project.json").read_text("utf8"))
        openings=obj.get("cad_openings",obj.get("survey",{}).get("openings",[]))
        placed=[o for o in openings if "model_id" in o]
        windows=sum(o["type"]=="window" for o in placed)
        notes=obj["cad"]["notes"]
        warnings=[s for s in notes if any(k in s for k in ("漏間","混合圖層","单位冲突","不完整"))]
        if obj["cad_delivery"].get("gem_error"):
            warnings.append("GEM 回讀未過")
        if not obj.get("draft"):
            warnings.extend(v for k,v in obj["issues"] if k in ("草模","CAD"))
        if not any(r.get("labels") for r in obj["rooms"].values()):
            warnings.append("無房名，需核對覆蓋範圍")
        return dict(page=page.relative_to(folder.parent).as_posix(),status="3D" if obj.get("draft") else "2D",
                    rooms=len(obj["rooms"]),candidates=len(openings),doors=len(placed)-windows,
                    windows=windows,paired=sum("peer" in o for o in placed),
                    unmatched=len(openings)-len(placed),gem="gem" in obj.get("cad_delivery",{}),
                    gbxml=obj.get("export",{}).get("openings"),note=" ".join(warnings) or "範圍及尺度待核")
    except (OSError,ValueError,IndexError,KeyError,subprocess.TimeoutExpired) as e:
        reason = str(e)[:250]
        if isinstance(e, ValueError) and result is not None and result.returncode:
            from cad_rescue import try_review
            partial, detail = try_review(file, path, reason)
            if partial:
                return dict(status="局部", **partial,
                            page=detail.relative_to(folder.parent).as_posix(),
                            note="只供核對、未建模。"+reason)
            if detail:
                reason += " / " + detail
        return dict(status="停止",note=reason)


def report(folder,rows):
    fields=["group","file","status","rooms","doors","windows","paired","candidates","unmatched","gbxml","gem","note","sha256","page","views","regions","single","scale_review"]
    with (folder/"audit.csv").open("w",encoding="utf-8-sig",newline="") as stream:
        writer=csv.DictWriter(stream,fieldnames=fields)
        writer.writeheader()
        for r in rows:
            writer.writerow({k:("'"+v if isinstance(v,str) and v.startswith(("=","+","-","@")) else v)
                             for k,v in r.items()})
    html=['''<!doctype html><html lang="zh-Hant"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1"><title>跨來源 CAD 測試</title>
    <style>body{font:15px/1.55 system-ui,sans-serif;color:#173642;background:#f3f6f7;margin:3%}h1{margin:0}
    section{overflow:auto;border-radius:12px;background:white}table{width:100%;border-collapse:collapse}
    th,td{text-align:left;padding:9px 12px;border-bottom:1px solid #e4eded}th{color:white;background:#254553;white-space:nowrap}
    a{color:#046860;font-weight:650}small{color:#506878}b{color:#a45114}td:last-child{min-width:220px;max-width:350px}
    td:first-child{min-width:140px}td{overflow-wrap:anywhere}tr:hover{background:#fff7dc}</style>
    <h1>跨來源 CAD 測試</h1><p>點選圖名檢查平面與分層軸測。3D 只代表輸出幾何，未驗證整層完整性或 VE 匯入。
    「局部」僅為自動分圖的候選輪廓，不能當成房間數或熱區。高度單元預設 3 m。內門計一次，已含在門數中。<a href="audit.csv">下載逐圖結果</a></p>''']
    for group in dict.fromkeys(r["group"] for r in rows):
        group_rows=[r for r in rows if r["group"]==group]
        n=sum(r["status"]=="3D" for r in group_rows)
        html.append(f'<h2>{escape(group)}　<small>{n} / {len(group_rows)} 份有三維草模</small></h2>')
        html.append('<section><table><tr>'+''.join(f'<th>{t}</th>' for t in
                    ('圖名','輸出','候選房間','門','窗','其中內門','未放開口','GEM 回讀','檢查事項'))+'</tr>')
        for r in group_rows:
            title=escape(r["file"])
            if r.get("page"):
                title=f'<a href="{quote(r["page"])}">{title}</a>'
            status=escape(r["status"])
            if status!="3D":
                status=f'<b>{status}</b>'
            values=[title,status,*[str(r.get(k,"—")) for k in ("rooms","doors","windows","paired","unmatched")],
                    "通過" if r.get("gem") else "—",escape(r["note"])]
            html.append('<tr>'+''.join(f'<td>{v}</td>' for v in values)+'</tr>')
        html.append('</table></section>')
    (folder/"index.html").write_text("".join(html)+"</html>",encoding="utf8")


def benchmark(root,folder,workers=2):
    files=sorted(f for f in root.rglob("*") if f.is_file() and f.suffix.lower() in (".dwg",".dxf"))
    if not files or root.resolve() in folder.resolve().parents:
        raise ValueError("請選擇有圖紙的來源目錄，並把結果放在來源目錄外")
    folder.mkdir(parents=True,exist_ok=False)
    rows=[]
    seen={}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        jobs=[]
        for i,f in enumerate(files):
            digest=hashlib.sha256(f.read_bytes()).hexdigest()
            row=dict(file=f.name,group=f.relative_to(root).parent.as_posix(),sha256=digest)
            if digest in seen:
                row.update(status="重複",note="與 "+seen[digest]+" 完全相同，不重跑")
            else:
                seen[digest]=str(f.relative_to(root))
                jobs.append((row,pool.submit(run_one,f,folder/f"case-{i+1:03}")))
            rows.append(row)
        for row,future in jobs:
            row.update(future.result())
            print(row["file"],row["status"],flush=True)
    report(folder,rows)
    return rows


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("root",type=Path,nargs="?")
    parser.add_argument("--open",action="store_true")
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    if args.root is None:
        from tkinter import Tk, filedialog
        window=Tk()
        window.withdraw()
        directory=filedialog.askdirectory(title="選取 CAD 圖紙資料夾")
        window.destroy()
        if not directory:
            sys.exit(0)
        args.root=Path(directory)
    dest=args.out.resolve()/datetime.now().strftime("corpus-%Y%m%d-%H%M%S")
    benchmark(args.root.resolve(),dest)
    print(dest/"index.html")
    if args.open:
        import webbrowser
        webbrowser.open((dest/"index.html").as_uri())
