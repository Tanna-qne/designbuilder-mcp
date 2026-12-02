"""honeybee 模型(HBJSON)→ EnergyPlus 直接模擬, 不需要 DesignBuilder。用 tools/modeler 的 venv 執行:

    tools/modeler/.venv/Scripts/python.exe tools/designbuilder_mcp/hb_simulate.py 模型.hbjson 氣象.epw 輸出資料夾 \
        [--zones 模型_zones.json] [--program 2019::MidriseApartment::Apartment] [--energyplus energyplus.exe 的路徑]

有空調的熱區(ifc_import 會給理想空調)套同一個 honeybee 用途範本(人員、照明、設備、作息), 其餘用 honeybee 預設構造;
設計日取氣象檔旁的 .ddy。結果用 eplus_summary 整理成摘要(summary.md); 有 --zones 時另用 hb_report 寫設計報告
(report.md / report.html, 重點用規則產生; 要 AI 寫結論再單獨跑 hb_report.py)。
EnergyPlus 路徑沒給時找環境變數 ENERGYPLUS_EXE, 再找 %LOCALAPPDATA%/Programs 底下的 EnergyPlus。
原型限制: 構造、空調都是預設值(理想空調 = 只算冷熱需求), 數字用來比較方案, 不是最終設計值。
"""
import argparse
import glob
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
_home = os.environ.get("DBMCP_MODELER_HOME") or (
    HERE.parent / "modeler" / "home" if (HERE.parent / "modeler").exists() else HERE / ".modeler_home")
os.environ["HOME"] = os.environ["APPDATA"] = str(_home)

from honeybee.model import Model  # noqa: E402
from honeybee_energy.lib.programtypes import program_type_by_identifier  # noqa: E402
from honeybee_energy.simulation.parameter import SimulationParameter  # noqa: E402

sys.path.insert(0, str(HERE))
from eplus_summary import summarize, to_markdown  # noqa: E402
from hb_report import write_report  # noqa: E402


def find_energyplus(given=None):
    cands = [given, os.environ.get("ENERGYPLUS_EXE")]
    local = os.path.expandvars(r"%LOCALAPPDATA%\Programs")
    cands += sorted(glob.glob(os.path.join(local, "EnergyPlus*", "**", "energyplus.exe"), recursive=True), reverse=True)
    cands += sorted(glob.glob(r"C:\EnergyPlusV*\energyplus.exe"), reverse=True)
    for c in cands:
        if c and Path(c).is_file():
            return Path(c)
    raise SystemExit("找不到 energyplus.exe; 用 --energyplus 指定路徑")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("hbjson")
    ap.add_argument("epw")
    ap.add_argument("out_dir")
    ap.add_argument("--zones", help="room_uses.py 判斷過用途的 zones.json: 每個熱區照自己的用途套範本, 無空調的拿掉空調")
    ap.add_argument("--program", default="2019::MidriseApartment::Apartment", help="沒有 --zones 時所有有空調熱區用這個範本")
    ap.add_argument("--energyplus")
    a = ap.parse_args()
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    model = Model.from_dict(json.loads(Path(a.hbjson).read_text(encoding="utf-8")))
    by_room = {}
    if a.zones:
        zinfo = json.loads(Path(a.zones).read_text(encoding="utf-8"))
        by_room = {z["identifier"]: z for z in zinfo["zones"] if z.get("use")}
    programs, used = {}, {}
    for r in model.rooms:
        z = by_room.get(r.identifier)
        if z is not None:  # 照判斷的用途: 無空調拿掉空調, 其他確保有理想空調
            if not z.get("program"):
                r.properties.energy.hvac = None
                continue
            if r.properties.energy.hvac is None:
                r.properties.energy.add_default_ideal_air()
            pid = z["program"]
        elif r.properties.energy.hvac is not None:  # 有空調 = ifc_import 給了理想空調的熱區
            pid = a.program
        else:
            continue
        if pid not in programs:
            programs[pid] = program_type_by_identifier(pid)
        r.properties.energy.program_type = programs[pid]
        used[pid] = used.get(pid, 0) + 1
    conditioned = [r for r in model.rooms if r.properties.energy.hvac is not None]

    sp = SimulationParameter()
    sp.output.add_zone_energy_use()
    sp.output.add_summary_report("AllSummary")
    ddy = Path(a.epw).with_suffix(".ddy")
    if ddy.is_file():
        sp.sizing_parameter.add_from_ddy_996_004(str(ddy))
    idf = sp.to_idf() + "\n\n" + model.to.idf(model)
    # ExpandObjects(展開理想空調範本, 26.2 實測)會隨機崩潰(0xC0000409), 觸發點是 "!-" 欄位註解, 跟非 ASCII 無關;
    # 註解拿掉後實測 30/30 成功。註解只給人看, 拿掉不影響模擬。保險起見失敗時再重跑最多兩次。
    idf = "\n".join(line.split("!", 1)[0].rstrip() for line in idf.splitlines())
    (out / "in.idf").write_text(idf + "\n", encoding="utf-8")

    ep = find_energyplus(a.energyplus)
    for attempt in range(3):
        for old in ("eplustbl.htm", "eplusout.err"):  # 失敗時不要讀到上一次的結果
            (out / old).unlink(missing_ok=True)
        # -x: 先展開 honeybee 理想空調寫成的 HVACTemplate 物件
        r = subprocess.run([str(ep), "-x", "-w", str(Path(a.epw).resolve()), "-d", str(out.resolve()),
                            str((out / "in.idf").resolve())],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        if "ExpandObjects failed" not in r.stdout + r.stderr:
            break
    err = out / "eplusout.err"
    severe = [l.strip() for l in err.read_text(errors="replace").splitlines() if "** Severe" in l or "**  Fatal" in l] \
        if err.is_file() else []
    if r.returncode != 0 or not (out / "eplustbl.htm").is_file():
        raise SystemExit(f"EnergyPlus 失敗(代碼 {r.returncode}):\n" + "\n".join(severe[:10] or r.stdout.splitlines()[-10:]))
    s = summarize(out / "eplustbl.htm")
    (out / "summary.md").write_text(to_markdown(s, f"{model.display_name} 模擬結果摘要"), encoding="utf-8")
    report = write_report(out, zinfo, offline=True)["report_html"] if a.zones else None
    print(json.dumps({"energyplus": str(ep), "conditioned_rooms": len(conditioned), "rooms": len(model.rooms),
                      "programs": used, "severe_errors": len(severe), "summary": str(out / "summary.md"),
                      "report": report},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
