"""Single-file static report. No remote assets or JavaScript."""
from collections import Counter
from html import escape
import envelope
import revisions
import timetable

STYLE = """
*{box-sizing:border-box}body{font:15px/1.65 system-ui,'Microsoft YaHei',sans-serif;
margin:0;color:#173643;background:#f1f5f5}main{max-width:1180px;margin:auto;padding:4vw}
header{border-top:5px solid #006c66;padding:22px 0 4px}
h1,h2,p{margin:0 0 10px}h1{font-size:32px}h2{font-size:21px}
small{color:#08665d;font-weight:bold;letter-spacing:.08em}section{margin:24px 0;
padding:24px;background:white;border:1px solid #dae3e4;border-radius:8px;break-inside:avoid}
p,.foot{color:#48636f}div{overflow-x:auto}table{border-collapse:collapse;
width:100%;font-size:14px;font-variant-numeric:tabular-nums}th,td{padding:9px 10px;
border-bottom:1px solid #dfebeb;text-align:left;vertical-align:top;min-width:64px}
th{color:#16575a;background:#e8f3f2;white-space:nowrap}td:first-child{white-space:nowrap}
tr:nth-child(even){background:#f8fafa}.flag{color:#9e4616;background:#fff0db;font-weight:bold}
b{color:#006c66}.foot{font-size:13px}@media print{body{background:white}main{padding:0}
section{padding:10px}td,th{font-size:10px;min-width:0;padding:4px;white-space:normal}
@page{size:A4 landscape;margin:12mm}}
"""


def text(value):
    if value is None or value == "":
        return "—"
    if isinstance(value, float):
        return f"{value:,.6f}".rstrip("0").rstrip(".")
    return escape(str(value))


def table(cols, rows):
    lines = ["<div><table><thead><tr>", *[f"<th>{text(c)}</th>" for c in cols], "</tr></thead><tbody>"]
    for row in rows:
        lines.append("<tr>")
        for v in row:
            css = ' class="flag"' if v in ("待匹配", "超过目标", "疑似删除", "疑似新增", "有变化") else ""
            lines.append(f"<td{css}>{text(v)}</td>")
        lines.append("</tr>")
    return "".join(lines)+"</tbody></table></div>"


def write(dest, demo, year, tol, changes=None, walls=None, hours=None):
    tag = "合成练习数据 · 假期与材料仅供演示" if demo else "本地资料 · 初步复核"
    parts = ['<!doctype html><html lang="zh-CN"><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width,initial-scale=1">',
             '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">',
             '<title>建模准备复核单</title><style>', STYLE, '</style><body><main>',
             f'<header><small>{tag}</small><h1>建模准备复核单</h1></header>']
    if changes:
        counts = Counter(r[0] for r in changes)
        pending = [r for r in changes if r[0] != "未见变化"]
        cols = [0, 1, 4, 5, 6, 7, 10, 11]
        parts.extend(['<section><h2>房间变更</h2><p><b>',
                      "　".join(f"{k} {v}" for k, v in counts.items()),
                      f'</b></p><p>面积容差 {tol:g} m²。优先显示前 50 条需核对的记录。编号、匹配依据与全部结果见 changes.csv。'
                      '请核对原点、图层和单位，未见变化仅覆盖已比较字段。</p>'])
        if pending:
            parts.append(table([revisions.HEADER[i] for i in cols], [[r[i] for i in cols] for r in pending[:50]]))
        if any(dest.glob("*/warnings.txt")):
            parts.append("<p>DXF 识别有提示，请查 old 或 new 目录下的 warnings.txt。</p>")
        parts.append("</section>")
    if walls:
        parts.extend(['<section><h2>围护结构传热系数</h2><p>热阻单位为 m²·K/W。U 为总热阻的倒数，用计算值对比输入目标。'
                      '仅用于均质平层一维稳态估算，不含热桥。逐层计算见 resistances.csv。</p>',
                      table(envelope.SUMMARY, walls), '</section>'])
    if hours:
        totals = ["全年", *[round(sum(col), 6) for col in list(zip(*hours))[1:]]]
        parts.extend([f'<section><h2>{year} 年运行时刻表</h2><p><b>{totals[1]:,} 个小时　使用 {totals[2]:,.0f} 小时</b></p>',
                      '<p>逐时倍率求和得到各项等效满负荷小时。使用标记与各项倍率独立。逐时数据见 schedule.csv。</p>',
                      table(timetable.SUMMARY, hours+[totals]), '</section>'])
    parts.append('<p class="foot">复核单仅列出输入文件可推算的结果。缺项请查原始数据，目标值须由项目组确认。</p></main></body></html>')
    (dest/"report.html").write_text("".join(parts), encoding="utf-8")
