"""Offline, development-only paired CAD benchmark. Never feed reference polygons to intake."""
import argparse
import csv
import hashlib
import json
import shapely
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from html import escape
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from shapely.geometry import Polygon, shape


def match(scores, threshold=.5):
    """Maximise valid pair count first, then total IoU, as in plan-extract/fpeval."""
    import numpy as np
    from scipy.optimize import linear_sum_assignment
    scores = np.asarray(scores, dtype=float)
    if not scores.size:
        return []
    bonus = min(scores.shape) + 1
    ii, jj = linear_sum_assignment(scores + (scores >= threshold)*bonus, maximize=True)
    return [(int(i), int(j), float(scores[i, j])) for i, j in zip(ii, jj)
            if scores[i, j] >= threshold]


def grade(pred, truth):
    if any(g.is_empty or not g.is_valid or g.area <= 0 for g in pred + truth):
        raise ValueError("invalid geometry")
    for i, p in enumerate(pred):
        if any(p.intersection(q).area > 1e-7 for q in pred[:i]):
            raise ValueError("overlapping predictions")
    scores = []
    for p in pred:
        row = []
        for t in truth:
            overlap = p.intersection(t).area if p.intersects(t) else 0.
            row.append(overlap / (p.area + t.area - overlap))
        scores.append(row)
    pairs = match(scores)
    found = {j for i, j, q in pairs}
    missed = [j for j in range(len(truth)) if j not in found]
    return dict(pairs=pairs, missed=missed,
                extra=[i for i in range(len(pred)) if not any(k == i for k, _, _ in pairs)],
                small=sum(truth[j].area < 1.5 for j in missed),
                errors=[100*abs(pred[i].area/truth[j].area-1) for i,j,q in pairs])


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_text("utf-8"))


def roster(root):
    rows = [json.loads(line) for line in (root/"train.jsonl").read_text("utf-8").splitlines()]
    # Check split metadata only. Do not load held-out vectors or images.
    reserved = set()
    for split in ("val", "test"):
        for line in (root/(split+".jsonl")).read_text("utf-8").splitlines():
            reserved.add(str(json.loads(line)["site"]))
    if not rows or len(set(r["id"] for r in rows)) != len(rows) or len(set(r["plan"] for r in rows)) != len(rows):
        raise ValueError("Empty or duplicate cases")
    for r in rows:
        if str(r["site"]) in reserved or r["split"] != "train":
            raise ValueError("Split leakage")
        if r["id"] != f"S{int(r['site'])}-P{int(r['plan'])}-F{int(r['floor'])}" or r["vectors"] != "vectors/"+r["id"]+".json":
            raise ValueError("Invalid sample key")
    return rows


def detect(source):
    import flow  # Initialise the same module search path as cad_drop.
    import cad_auto
    with TemporaryDirectory() as folder:
        project = {"rooms": {}, "issues": []}
        try:
            result = cad_auto.load(source, Path(folder), project, {})
        except ValueError as exc:
            return [], "stopped", str(exc).splitlines()[-1], {}
        if not result["rooms"]:
            raise ValueError("Empty result")
        pred = [Polygon(r["polygon_m"], r.get("holes_m", [])) for r in result["rooms"]]
        return pred, project["cad"]["method"], result.get("original_error",""), result


def run_case(args):
    root, out, record, style = args
    key = record["id"]
    source = root/"cad-experiment"/style/key/(key+".dxf")
    vector = root/record["vectors"]
    pred, method, reason, obj = detect(source)
    v = read(vector)
    if any(str(v[k]) != str(record[k]) for k in ("site","floor","plan")):
        raise ValueError("Reference mismatch")
    truth = [shape(r["geometry"]) for r in v["areas"]]
    result = grade(pred, truth)
    categories = [str(area["category"]) for area in v["areas"]]
    result["missed_types"] = dict(Counter(categories[j] for j in result["missed"]))
    result["possible_merge"] = {}
    for i in result["extra"]:
        covered = [j for j in result["missed"] if pred[i].intersection(truth[j]).area >= .8*truth[j].area]
        if len(covered) >= 2:
            result["possible_merge"][i] = [{"index": j, "type": categories[j]} for j in covered]
    dest = out/style/key
    dest.mkdir(parents=True, exist_ok=True)
    (dest/"result.json").write_text(json.dumps(dict(geometry=obj, grading=result), ensure_ascii=False, allow_nan=False), "utf-8")
    a,b,c,d = shapely.total_bounds(truth+pred)
    def path(poly, color):
        def ring(r):
            return "M"+" L".join(f"{x:.5f},{-y:.5f}" for x,y,*_ in r.coords)+" Z"
        return "".join(f'<path d="{ring(p.exterior)} {" ".join(map(ring,p.interiors))}" fill="{color}" fill-opacity=".65" fill-rule="evenodd" stroke="#203947" stroke-width=".025"/>'
                       for p in getattr(poly,"geoms",[poly]))
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{a-.5} {-d-.5} {c-a+1} {d-b+1}">']
    svg.extend(path(t, "#f0a14b" if j in result["missed"] else "#42b899") for j,t in enumerate(truth))
    svg.extend(path(pred[i], "#c92e60") for i in result["extra"])
    (dest/"review.svg").write_text("".join(svg)+"</svg>","utf8")
    return dict(id=key, style=style, method=method, predictions=len(pred), reference=len(truth),
                matches=len(result["pairs"]), missed=len(result["missed"]), extra=len(result["extra"]),
                small_missed=result["small"], missed_types=result["missed_types"],
                possible_merge=len(result["possible_merge"]), median_error_pct=round(median(result["errors"]),4) if result["errors"] else None,
                iou_sum=sum(t for i,j,t in result["pairs"]), diagnostic=reason,
                dxf_sha256=digest(source), vector_sha256=digest(vector))


def compare(rows, old):
    def index(items):
        return {(r["id"], r["style"]): r for r in items}
    prior, current = index(old), index(rows)
    if set(prior) != set(current) or len(prior) != len(old) or len(current) != len(rows):
        raise ValueError("Changed exam roster")
    failures = []
    for key, r in current.items():
        before = prior[key]
        if any(before[k] != r[k] for k in ("dxf_sha256", "vector_sha256")):
            raise ValueError("Changed input: "+str(key))
        if before["method"] == "stopped" and r["method"] == "stopped" and before["diagnostic"] != r["diagnostic"]:
            failures.append(key)
        elif (r["matches"] < before["matches"] or r["extra"] > before["extra"]
                or (r["matches"] == before["matches"] and r["iou_sum"]+1e-6 < before["iou_sum"])
                or (r["method"]=="stopped" and before["method"]!="stopped")):
            failures.append(key)
    return failures


def render(out, rows, failures):
    doc = ['''<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>CAD 房間重建考試</title>
<style>body{max-width:1190px;margin:auto;background:#eff3f0;color:#183740;font:16px/1.6 "Microsoft JhengHei",sans-serif;padding:20px}header{background:#143744;padding:24px;color:white;border-radius:16px}h1,h2,p{margin:6px 0}small{color:#8ce4cc;letter-spacing:.1em}a{color:#007667}section{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(340px,100%),1fr));gap:16px;margin-top:18px}article{background:white;padding:16px;border-radius:12px;overflow-wrap:anywhere}img{width:100%;height:226px}details{font-size:14px;color:#476570}nav{margin:18px 0}</style>
<header><small>CAD LAB　/　 SWISS DWELLINGS　·　 DEV</small><h1>二維淨輪廓對照</h1>
<p>分層線稿與全 0 層線稿來自相同的合成平面。綠色為配對的來源區域，橘色為漏掉的來源區域，紅色為未配對的預測。配對要求交並比至少 0.5，每區只能使用一次。</p>''']
    for style, name in (("named","分層"),("zero","全 0 層")):
        group = [r for r in rows if r["style"]==style]
        count = sum(r["predictions"]>0 for r in group)
        found, pred, ref, small = (sum(r[k] for r in group) for k in ("matches","predictions","reference","small_missed"))
        msg = f"{name}　{count}/{len(group)} 份有輸出　配對 {found} / {ref}　候選 {pred}　漏區 {ref-found}（其中 {small} 個小於 1.5 m²）"
        doc.append("<p>"+msg+"</p>")
        print(msg)
        if pred:
            doc.append(f"<p>配對精確率 {found/pred:.1%}　來源區域召回率 {found/ref:.1%}　"
                       f"可能合併多區的候選 {sum(r['possible_merge'] for r in group)} 個</p>")
            types = sum((Counter(r["missed_types"]) for r in group), Counter())
            doc.append("<p>漏區類型　"+escape("　".join(f"{k} {v}" for k,v in types.most_common()))+"</p>")
    doc.append('''</header><nav><a href="scores.csv">逐圖評分 CSV</a>　｜　來源含陽台、井道等。僅供開發回歸，沒有測試盲圖或三維模型。</nav>''')
    if failures:
        doc.append("<p>回歸警示 "+escape(str(failures))+"</p>")
    doc.append("<section>")
    for r in rows:
        folder = r["style"]+"/"+r["id"]
        doc.append(f'''<article><b>{r["id"]}　{r["style"]}</b>
<a href="{folder}/review.svg"><img src="{folder}/review.svg" alt="來源區域配對"></a>
<p>配對 {r["matches"]} / {r["reference"]}　漏區 {r["missed"]}　多出 {r["extra"]}</p>
<p>小區域漏檢 {r["small_missed"]}　可能合併 {r["possible_merge"]}</p>
<details><summary>{r["method"]}　原始診斷</summary>{escape(r["diagnostic"])}</details>
<a href="{folder}/result.json">輪廓與配對細節</a></article>''')
    doc.append("</section></html>")
    (out/"index.html").write_text("".join(doc),"utf8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("root",type=Path)
    ap.add_argument("out",type=Path)
    ap.add_argument("--baseline",type=Path)
    args = ap.parse_args()
    out = args.out
    if args.baseline and args.baseline.resolve()==(out/"scores.json").resolve():
        ap.error("Do not overwrite the baseline")
    previous = read(args.baseline) if args.baseline else None
    cases = roster(args.root)
    import flow
    import cad_auto
    with ThreadPoolExecutor(3) as pool:
        rows = list(pool.map(run_case, [(args.root,out,r,style) for style in ("named","zero") for r in cases]))
    failures = compare(rows,previous) if previous is not None else []
    (out/"scores.json").write_text(json.dumps(rows,ensure_ascii=False,indent=2,allow_nan=False),"utf8")
    with (out/"scores.csv").open("w",encoding="utf-8-sig",newline="") as f:
        w = csv.DictWriter(f,fieldnames=list(rows[0]))
        w.writeheader()
        for row in rows:
            w.writerow({k: ("'" + v if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")) else v)
                        for k, v in row.items()})
    render(out,rows,failures)
    if failures or not any(r["matches"] for r in rows):
        raise SystemExit(1)


if __name__=="__main__":
    main()
