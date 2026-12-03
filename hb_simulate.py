"""honeybee 模型(HBJSON)→ EnergyPlus 直接模擬, 不需要 DesignBuilder。用 tools/modeler 的 venv 執行:

    tools/modeler/.venv/Scripts/python.exe tools/designbuilder_mcp/hb_simulate.py 模型.hbjson 氣象.epw 輸出資料夾 \
        [--zones 模型_zones.json] [--program 2019::MidriseApartment::Apartment] [--hvac VRF] [--energyplus energyplus.exe 的路徑]

有空調的熱區(ifc_import 會給理想空調)套同一個 honeybee 用途範本(人員、照明、設備、作息), 其餘用 honeybee 預設構造;
設計日取氣象檔旁的 .ddy。結果用 eplus_summary 整理成摘要(summary.md); 有 --zones 時另用 hb_report 寫設計報告
(report.md / report.html, 重點用規則產生; 要 AI 寫結論再單獨跑 hb_report.py)。
EnergyPlus 路徑沒給時找環境變數 ENERGYPLUS_EXE, 再找 %LOCALAPPDATA%/Programs 底下的 EnergyPlus。
空調預設是理想空調(只算建築需要的冷熱量); --hvac 換成真的系統(honeybee 的範本, 例如 VRF、ResidentialHP、PTHP、
DOAS_VRF、FCU_Chiller_Boiler), 設備容量自動計算、效率照 ASHRAE 90.1-2019, 結果是設備實際耗的電與燃料。
真的系統要經 OpenStudio(venv 裡的 openstudio 套件)轉成 IDF, 再用 EnergyPlus 附的版本轉換程式升到 EnergyPlus 的版本。
原型限制: 構造、用途都是預設值, 數字用來比較方案, 不是最終設計值。
"""
import argparse
import glob
import json
import os
import re
import shutil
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


HVAC_HELP = {  # 常用的幾種; 其他 honeybee 範本的設備名稱也可以直接用
    "ideal": "理想空調: 只算冷熱需求, 不算設備",
    "VRF": "變頻多聯機(VRF), 每個熱區一台室內機",
    "DOAS_VRF": "VRF + 獨立新風(DOAS)",
    "ResidentialHP": "住宅用空氣源熱泵(冷暖)",
    "ResidentialAC_ElectricBaseboard": "住宅冷氣 + 電暖器",
    "PTHP": "窗型/壁掛一體式熱泵(PTHP)",
    "WindowAC": "窗型冷氣(只冷)",
    "FCU_Chiller_Boiler": "冰水主機 + 鍋爐 + 風機盤管",
    "Furnace": "燃氣暖爐(只暖)",
}


def make_hvac(equipment):
    """honeybee 範本的設備名稱(例如 VRF、PTHP)→ HVAC 物件。"""
    from honeybee_energy.hvac import HVAC_TYPES_DICT
    for cls in HVAC_TYPES_DICT.values():
        if equipment in getattr(cls, "EQUIPMENT_TYPES", ()):
            return cls(f"HVAC {equipment}", equipment_type=equipment)
    names = sorted({t for c in HVAC_TYPES_DICT.values() for t in getattr(c, "EQUIPMENT_TYPES", ())})
    raise SystemExit(f"不認得的空調系統 {equipment}; 可用: ideal、" + "、".join(names))


def openstudio_idf(model, sp):
    """經 OpenStudio 轉成 IDF(真的空調系統要靠 OpenStudio 把設備、管路、控制接起來)。"""
    from honeybee_openstudio.openstudio import openstudio
    from honeybee_openstudio.simulation import simulation_parameter_to_openstudio
    from honeybee_openstudio.writer import model_to_openstudio
    # 跨層空間的熱區名稱和下段房間同名時, honeybee 會把那個房間改名成 "..._Space0", 但空氣邊界還用舊名字找,
    # 轉 OpenStudio 時會 KeyError(honeybee-openstudio 0.10)。熱區改叫 "..._Zone" 避開。
    shared = {r.zone for r in model.rooms if r.zone != r.identifier}
    for r in model.rooms:
        if r.zone in shared and not r.zone.endswith("_Zone"):
            r.zone = r.zone + "_Zone"
    osm = model_to_openstudio(model, seed_model=simulation_parameter_to_openstudio(sp))
    ft = openstudio.energyplus.ForwardTranslator()
    ws = ft.translateModel(osm)
    errors = [str(e.logMessage()) for e in ft.errors()]
    if errors:
        raise SystemExit("OpenStudio 轉換失敗:\n" + "\n".join(errors[:10]))
    return str(ws.toIdfFile())


def _version(text):
    m = re.search(r"Version,\s*(\d+)\.(\d+)", text)
    return (int(m.group(1)), int(m.group(2))) if m else None


def upgrade_idf(idf, ep):
    """IDF 版本比 EnergyPlus 舊時, 用 EnergyPlus 附的 Transition 程式一版一版升上去。
    Transition 會在自己的資料夾寫記錄檔, 所以把要用的檔案複製到 modeler home 底下的快取執行。"""
    target = _version((ep.parent / "Energy+.idd").read_text(errors="replace")[:200].replace("IDD_Version", "Version,"))
    src = ep.parent / "PreProcess" / "IDFVersionUpdater"
    steps = {}
    for exe in src.glob("Transition-V*-to-V*.exe"):
        m = re.match(r"Transition-V(\d+)-(\d+)-0-to-V(\d+)-(\d+)-0", exe.stem)
        if m:
            steps[(int(m.group(1)), int(m.group(2)))] = ((int(m.group(3)), int(m.group(4))), exe)
    cache = Path(_home) / "eplus_transition" / ep.parent.name
    cache.mkdir(parents=True, exist_ok=True)
    ver = _version(idf.read_text(encoding="utf-8", errors="replace")[:2000])
    while ver and target and ver < target:
        if ver not in steps:
            raise SystemExit(f"找不到 {ver[0]}.{ver[1]} 版的轉換程式")
        new, exe = steps[ver]
        a, b = f"{ver[0]}-{ver[1]}-0", f"{new[0]}-{new[1]}-0"
        for f in [exe, src / f"V{a}-Energy+.idd", src / f"V{b}-Energy+.idd", src / f"Report Variables {a} to {b}.csv"]:
            if f.is_file() and not (cache / f.name).is_file():
                shutil.copy2(f, cache / f.name)
        r = subprocess.run([str(cache / exe.name), str(idf.resolve())], cwd=cache, capture_output=True, text=True,
                           errors="replace")
        upgraded = idf.with_suffix(".idfnew")
        if r.returncode != 0 or not upgraded.is_file():
            raise SystemExit(f"IDF 版本轉換 {a} → {b} 失敗:\n" + r.stdout[-500:])
        upgraded.replace(idf)
        idf.with_suffix(".idfold").unlink(missing_ok=True)
        ver = new


def find_energyplus(given=None):
    cands = [given, os.environ.get("ENERGYPLUS_EXE")]
    local = os.path.expandvars(r"%LOCALAPPDATA%\Programs")
    cands += sorted(glob.glob(os.path.join(local, "EnergyPlus*", "**", "energyplus.exe"), recursive=True), reverse=True)
    cands += sorted(glob.glob(r"C:\EnergyPlusV*\energyplus.exe"), reverse=True)
    for c in cands:
        if c and Path(c).is_file():
            return Path(c)
    raise SystemExit("找不到 energyplus.exe; 用 --energyplus 指定路徑")


def write_ideal_idf(model, sp, path):
    idf = sp.to_idf() + "\n\n" + model.to.idf(model)
    # ExpandObjects(展開理想空調範本, 26.2 實測)會隨機崩潰(0xC0000409), 觸發點是 "!-" 欄位註解, 跟非 ASCII 無關;
    # 註解拿掉後實測 30/30 成功。註解只給人看, 拿掉不影響模擬。保險起見失敗時再重跑最多兩次。
    idf = "\n".join(line.split("!", 1)[0].rstrip() for line in idf.splitlines())
    path.write_text(idf + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("hbjson")
    ap.add_argument("epw")
    ap.add_argument("out_dir")
    ap.add_argument("--zones", help="room_uses.py 判斷過用途的 zones.json: 每個熱區照自己的用途套範本, 無空調的拿掉空調")
    ap.add_argument("--program", default="2019::MidriseApartment::Apartment", help="沒有 --zones 時所有有空調熱區用這個範本")
    ap.add_argument("--hvac", default="ideal", help="空調系統: " + "; ".join(f"{k} = {v}" for k, v in HVAC_HELP.items()))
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
    if a.hvac != "ideal":
        hvac = make_hvac(a.hvac)
        for r in conditioned:
            r.properties.energy.hvac = hvac

    sp = SimulationParameter()
    sp.output.add_zone_energy_use()
    sp.output.add_summary_report("AllSummary")
    ddy = Path(a.epw).with_suffix(".ddy")
    if ddy.is_file():
        sp.sizing_parameter.add_from_ddy_996_004(str(ddy))
    ep = find_energyplus(a.energyplus)
    if a.hvac != "ideal":
        (out / "in.idf").write_text(openstudio_idf(model, sp), encoding="utf-8")
        upgrade_idf(out / "in.idf", ep)
    else:
        write_ideal_idf(model, sp, out / "in.idf")
    (out / "run_info.json").write_text(json.dumps({"hvac": a.hvac, "hvac_name": HVAC_HELP.get(a.hvac, a.hvac)},
                                                  ensure_ascii=False), encoding="utf-8")
    for attempt in range(3):
        for old in ("eplustbl.htm", "eplusout.err"):  # 失敗時不要讀到上一次的結果
            (out / old).unlink(missing_ok=True)
        # -x: 先展開 honeybee 理想空調寫成的 HVACTemplate 物件(真的系統不需要)
        r = subprocess.run([str(ep)] + (["-x"] if a.hvac == "ideal" else []) +
                           ["-w", str(Path(a.epw).resolve()), "-d", str(out.resolve()), str((out / "in.idf").resolve())],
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
    print(json.dumps({"energyplus": str(ep), "hvac": a.hvac, "conditioned_rooms": len(conditioned), "rooms": len(model.rooms),
                      "programs": used, "severe_errors": len(severe), "summary": str(out / "summary.md"),
                      "report": report},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
