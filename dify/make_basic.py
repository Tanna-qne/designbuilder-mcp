"""由完整版工作流(designbuilder-workflow.yml)產生基本版(designbuilder-workflow-basic.yml)。

基本版只留一般人需要的欄位, 其他欄位用伺服器的預設值(矩形量體、ASHRAE 基準構造、窗牆比 0.4、正南北)。
改了完整版之後重跑一次:

    python dify/make_basic.py
"""
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FULL = HERE / "designbuilder-workflow.yml"
BASIC = HERE / "designbuilder-workflow-basic.yml"
KEEP = ["mode", "location", "building_type", "hvac", "run_measures", "width", "depth", "stories", "uses", "dsb_path"]


def entries(block):
    """start / 程式碼節點的 variables 區塊 → [(變數名, 整段文字)]。每段從「        - variable:」開始。"""
    parts = re.split(r"(?m)^(?=        - variable: )", block)
    return parts[0], [(re.match(r"        - variable: (\w+)", p).group(1), p) for p in parts[1:]]


def keep_only(text, start_marker, end_marker):
    """把 start_marker 之後、end_marker 之前的 variables 區塊只留 KEEP 裡的欄位。"""
    i = text.index(start_marker)
    j = text.index(end_marker, i)
    head, items = entries(text[i:j])
    found = [n for n, _ in items]
    missing = [k for k in KEEP if k not in found]
    if missing:
        raise SystemExit(f"完整版裡找不到欄位: {missing}")
    return text[:i] + head + "".join(p for n, p in items if n in KEEP) + text[j:]


def main():
    t = FULL.read_text(encoding="utf-8").replace("\r\n", "\n")
    # 表單(start 節點)的欄位
    t = keep_only(t, "        variables:\n        - variable: mode\n          label:", "    - id: form\n")
    # 整理表單(程式碼節點)的參數與變數
    sig = re.search(r"def main\((.*?)\) -> dict:", t, re.S)
    t = t[:sig.start(1)] + ", ".join(KEEP) + t[sig.end(1):]
    i = t.index("title: 整理表單")
    k = t.index("        variables:\n", i)
    j = t.index("        outputs:\n", k)
    head, items = entries(t[k:j])
    t = t[:k] + head + "".join(p for n, p in items if n in KEEP) + t[j:]
    t = t.replace("  name: 建築能耗分析(DesignBuilder)\n", "  name: 建築能耗分析(基本版)\n", 1)
    t = t.replace("  description: 填表", "  description: 基本版:只填地點、空調、尺寸、層數、各層用途,其他用預設值。填表", 1)
    BASIC.write_text(t, encoding="utf-8", newline="\n")
    print(f"寫好 {BASIC.name}: {len(KEEP)} 個欄位")


if __name__ == "__main__":
    sys.exit(main())
