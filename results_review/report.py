"""Bind local records to a fixed, macro-free workbook template and CSV copies."""
import csv
from copy import deepcopy
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED
from layout import sections, formulas

TEMPLATE = Path(__file__).with_name("report_template.xlsx")
X = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
for prefix, uri in [
    ("x", X[1:-1]), ("c", C[1:-1]),
    ("a", "http://schemas.openxmlformats.org/drawingml/2006/main"),
    ("r", "http://schemas.openxmlformats.org/officeDocument/2006/relationships")
]:
    ET.register_namespace(prefix, uri)


def put(cell, value, formula=None):
    cell[:] = []
    cell.attrib.pop("t", None)
    if formula:
        ET.SubElement(cell, X+"f").text = formula
        if value is None:
            cell.set("t", "str")
            ET.SubElement(cell, X+"v").text = "n.a." if cell.get("r").startswith("E") else ""
            return
    if isinstance(value, str):
        if len(value) > 32767 or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", value):
            raise ValueError("文本太长或含异常字符，请检查输入")
        cell.set("t", "inlineStr")
        ET.SubElement(ET.SubElement(cell, X+"is"), X+"t").text = value
    elif value is not None:
        ET.SubElement(cell, X+"v").text = str(value)


def fill_sheet(root, tab):
    body = root.find(X+"sheetData")
    for ref, key in [("B5", "scope"), ("B6", "note")]:
        put(body.find(f".//{X}c[@r='{ref}']"), tab[key])
    prototypes = [r for r in body if int(r.get("r")) >= 8]
    for row in prototypes:
        body.remove(row)
    rows = tab["rows"]
    if len(rows) > 1048569:
        raise ValueError("行数超过 Excel 上限，请拆分输入")
    for n, values in enumerate(rows, 8):
        row = deepcopy(prototypes[(n-8) % len(prototypes)])
        row.set("r", str(n))
        calculated = formulas(tab["key"], n)
        if len(values) != len(row):
            raise ValueError("报表模板列数不匹配")
        for cell, val in zip(row, values):
            col = cell.get("r")[0]
            cell.set("r", f"{col}{n}")
            put(cell, val, calculated.get(col))
        body.append(row)
    for rule in root.findall(X+"conditionalFormatting"):
        col = rule.get("sqref")[0]
        rule.set("sqref", f"{col}8:{col}{max(8, len(rows)+7)}")


def fill_chart(root, tab):
    for kind, col in [("str", "B"), ("num", tab["chart"])]:
        ref = root.find(".//"+C+kind+"Ref")
        rows = tab["rows"]
        ref.find(C+"f").text = f"'{tab['name']}'!$"+col+"$8:$"+col+"$"+str(max(8,len(rows)+7))
        cache = ref.find(C+kind+"Cache")
        for p in cache.findall(C+"pt"):
            cache.remove(p)
        cache.find(C+"ptCount").set("val", str(len(rows)))
        for i, row in enumerate(rows):
            pt = ET.SubElement(cache, C+"pt", idx=str(i))
            ET.SubElement(pt, C+"v").text = str(row[ord(col)-ord("B")])


def workbook(path, tabs):
    parts = {f"xl/worksheets/sheet{i}.xml": (fill_sheet, t) for i,t in enumerate(tabs,1)}
    charts = [t for t in tabs if t["chart"]]
    parts.update({f"xl/drawings/charts/chart{i}.xml": (fill_chart,t) for i,t in enumerate(charts,1)})
    with ZipFile(TEMPLATE) as src, ZipFile(path,"x",ZIP_DEFLATED) as dst:
        if set(parts) - set(src.namelist()):
            raise ValueError("请恢复原版 report_template.xlsx")
        for part in src.namelist():
            data = src.read(part)
            if part in parts:
                fill, tab = parts[part]
                root = ET.fromstring(data)
                fill(root, tab)
                data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
            dst.writestr(part, data)


def safe(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
        return "'" + value
    return value


def export(data, dest, demo=False):
    tabs = sections(data, demo)
    path = dest/"建筑能耗复核.xlsx"
    workbook(path, tabs)
    for tab in tabs:
        with (dest/(tab["name"]+".csv")).open("x", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(tab["labels"])
            writer.writerows([safe(v) for v in row] for row in tab["rows"])
    with (dest/"limits_used.json").open("x", encoding="utf-8") as fp:
        json.dump(data["limits"], fp, indent=2)
    return path
