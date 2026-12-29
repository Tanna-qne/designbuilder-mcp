"""Self-contained verification for cad2ies.py (Mode A Chinese, Mode A 2-floor, Mode B real DXF)."""
from __future__ import annotations

import csv
import re
import shutil
import subprocess
import sys
from pathlib import Path

import ezdxf
from honeybee_ies.reader import model_from_ies

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "cad2ies.py"
OUT = HERE / "test_out"


def _add_rect(msp, x, y, w, h, layer):
    pts = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    msp.add_lwpolyline(pts, close=True, dxfattribs={"layer": layer})


def _add_text(msp, s, x, y, layer="TEXT"):
    t = msp.add_text(s, height=300, dxfattribs={"layer": layer})
    t.set_placement((x, y))


def _make_chinese_office_dxf(path: Path) -> None:
    """6-room Chinese office (mm) with 200 mm BO wall gaps between rooms."""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4  # mm
    msp = doc.modelspace()
    doc.layers.add("IES_ROOMS")
    doc.layers.add("TEXT")
    doc.layers.add("A-DIM")

    # Row 1 (y=0..6000): 开放办公区 (0..10000), 会议室 (10200..15200), 经理室 (15400..19400)
    # Corridor (y=6200..8200): 走廊 (0..19400)
    # Row 2 (y=8400..12400): 茶水间 (0..6000), 卫生间 (6200..10200)
    rooms = [
        ("开放办公区", 0, 0, 10000, 6000),
        ("会议室", 10200, 0, 5000, 6000),
        ("经理室", 15400, 0, 4000, 6000),
        ("走廊", 0, 6200, 19400, 2000),
        ("茶水间", 0, 8400, 6000, 4000),
        ("卫生间", 6200, 8400, 4000, 4000),
    ]
    for name, x, y, w, h in rooms:
        _add_rect(msp, x, y, w, h, "IES_ROOMS")
        _add_text(msp, name, x + w / 2, y + h / 2, "TEXT")
    # noise tags that must be ignored
    _add_text(msp, "M1021", 500, 500, "TEXT")
    _add_text(msp, "±0.000", 12000, 500, "TEXT")
    _add_text(msp, "10000", 5000, -500, "A-DIM")
    doc.saveas(path)


def _make_two_floor_dxf(path: Path) -> None:
    """2-floor DXF using IES_F1 and IES_F2 layers."""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4  # mm
    msp = doc.modelspace()
    doc.layers.add("IES_F1")
    doc.layers.add("IES_F2")
    doc.layers.add("TEXT")
    for fl, layer in [(1, "IES_F1"), (2, "IES_F2")]:
        _add_rect(msp, 0, 0, 8000, 6000, layer)
        _add_text(msp, f"{fl}F 办公区", 4000, 3000, "TEXT")
        _add_rect(msp, 8200, 0, 4000, 6000, layer)
        _add_text(msp, f"{fl}F 会议室", 10200, 3000, "TEXT")
    doc.saveas(path)


def _run(args):
    cmd = [sys.executable, str(SCRIPT), *args]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    print(res.stdout)
    if res.returncode != 0:
        print(res.stderr)
        raise AssertionError(f"cad2ies failed with exit {res.returncode}")


def test_1_mode_a_chinese_office():
    print("\n=== TEST 1: Mode A Chinese mm office (200mm BO gaps) ===")
    d = OUT / "t1"
    d.mkdir(parents=True, exist_ok=True)
    dxf = d / "office_cn.dxf"
    _make_chinese_office_dxf(dxf)
    out = d / "res"
    _run([str(dxf), "--out", str(out), "--height", "3.2", "--wwr", "0.3"])

    gem = out / "office_cn.gem"
    xml = out / "office_cn.xml"
    csvfile = out / "office_cn_rooms.csv"
    underlay = out / "office_cn_clean_underlay.dxf"
    for p in (gem, xml, csvfile, underlay):
        assert p.exists() and p.stat().st_size > 100, f"Missing/empty: {p}"

    gem_model = model_from_ies(str(gem))
    assert len(gem_model.rooms) == 6, f"Expected 6 GEM rooms, got {len(gem_model.rooms)}"

    xml_text = xml.read_text(encoding="utf-8")
    assert len(re.findall(r"<Space\b", xml_text)) == 6, "Expected 6 gbXML Spaces"
    assert 'surfaceType="InteriorWall"' in xml_text, "Expected paired InteriorWall surfaces in gbXML"

    rows = list(csv.DictReader(csvfile.open(encoding="utf-8-sig")))
    assert len(rows) == 6, f"Expected 6 CSV rows, got {len(rows)}"
    names = {r["name"] for r in rows}
    expected = {"开放办公区", "会议室", "经理室", "走廊", "茶水间", "卫生间"}
    assert names == expected, f"Name mismatch: {names}"
    total_area = sum(float(r["area_m2"]) for r in rows)
    print(f"OK T1: GEM={len(gem_model.rooms)} rooms, total_area={total_area:.1f} m2")


def test_2_mode_a_two_floor():
    print("\n=== TEST 2: Mode A 2-floor DXF (IES_F1 + IES_F2) ===")
    d = OUT / "t2"
    d.mkdir(parents=True, exist_ok=True)
    dxf = d / "two_floor.dxf"
    _make_two_floor_dxf(dxf)
    out = d / "res"
    _run([str(dxf), "--out", str(out), "--height", "3.5", "--wwr", "0.25"])

    gem = out / "two_floor.gem"
    xml = out / "two_floor.xml"
    underlay = out / "two_floor_clean_underlay.dxf"
    for p in (gem, xml, underlay):
        assert p.exists() and p.stat().st_size > 100, f"Missing/empty: {p}"

    gem_model = model_from_ies(str(gem))
    assert len(gem_model.rooms) == 4, f"Expected 4 GEM rooms, got {len(gem_model.rooms)}"
    xml_text = xml.read_text(encoding="utf-8")
    assert len(re.findall(r"<Space\b", xml_text)) == 4
    assert 'surfaceType="InteriorFloor"' in xml_text or 'surfaceType="Ceiling"' in xml_text, \
        "Expected inter-floor shared surfaces"
    print(f"OK T2: GEM={len(gem_model.rooms)} rooms across 2 floors")


def test_3_mode_b_real_dxf():
    print("\n=== TEST 3: Mode B real messy floorplan.dxf ===")
    real_dxf = Path(r"C:\Users\kiri\.gemini\antigravity\scratch\dxf2gbxml\floorplan.dxf")
    if not real_dxf.exists():
        print("SKIP T3: sample floorplan.dxf not present")
        return
    d = OUT / "t3"
    out = d / "res"
    _run([str(real_dxf), "--units", "in", "--out", str(out), "--height", "2.44", "--wwr", "0.15"])

    gem = out / "floorplan.gem"
    xml = out / "floorplan.xml"
    underlay = out / "floorplan_clean_underlay.dxf"
    for p in (gem, xml, underlay):
        assert p.exists() and p.stat().st_size > 100, f"Missing/empty: {p}"

    gem_model = model_from_ies(str(gem))
    assert len(gem_model.rooms) >= 8, f"Expected >=8 rooms in real floorplan GEM, got {len(gem_model.rooms)}"

    raw_cnt = len(list(ezdxf.readfile(str(real_dxf)).modelspace()))
    clean_doc = ezdxf.readfile(str(underlay))
    clean_layers = {e.dxf.layer for e in clean_doc.modelspace()}
    clean_cnt = len(list(clean_doc.modelspace()))
    assert clean_layers.issubset({"01_WALLS", "02_OPENINGS", "03_ROOM_NAMES"}), f"Unexpected layers: {clean_layers}"
    assert clean_cnt < raw_cnt, f"Clean underlay should have fewer entities: {clean_cnt} vs {raw_cnt}"
    print(f"OK T3: GEM={len(gem_model.rooms)} rooms, underlay {clean_cnt}/{raw_cnt} entities, layers={sorted(clean_layers)}")


def test_4_per_floor_heights():
    print("\n=== TEST 4: Per-floor heights (--height 4.5,3.2) ===")
    d = OUT / "t4"
    d.mkdir(parents=True, exist_ok=True)
    dxf = d / "two_floor_h.dxf"
    _make_two_floor_dxf(dxf)
    out = d / "res"
    _run([str(dxf), "--out", str(out), "--height", "4.5,3.2", "--wwr", "0.25"])

    gem = out / "two_floor_h.gem"
    csvfile = out / "two_floor_h_rooms.csv"
    gem_model = model_from_ies(str(gem))
    assert len(gem_model.rooms) == 4
    rows = list(csv.DictReader(csvfile.open(encoding="utf-8-sig")))
    f1_rows = [r for r in rows if r["floor"] == "F1"]
    f2_rows = [r for r in rows if r["floor"] == "F2"]
    assert all(abs(float(r["height_m"]) - 4.5) < 0.01 for r in f1_rows), f"F1 heights wrong: {f1_rows}"
    assert all(abs(float(r["height_m"]) - 3.2) < 0.01 for r in f2_rows), f"F2 heights wrong: {f2_rows}"
    # Verify F2 z_base == 4.5 m in GEM round-trip
    f2_min_zs = [min(v.z for v in rm.geometry.vertices) for rm in gem_model.rooms if "2F" in rm.display_name]
    assert f2_min_zs and all(abs(z - 4.5) < 0.01 for z in f2_min_zs), f"F2 z_base wrong: {f2_min_zs}"
    # Verify total volume: (8.1*6 + 4.1*6)*4.5 + (8.1*6 + 4.1*6)*3.2 = 73.2*7.7 = 563.64 m3
    tot_vol = sum(float(r["volume_m3"]) for r in rows)
    assert abs(tot_vol - 563.6) < 2.0, f"Unexpected total volume: {tot_vol}"
    print(f"OK T4: F1 h=4.5m, F2 z=4.5m h=3.2m, total_vol={tot_vol:.1f} m3")


def test_5_slanted_wall_two_floor():
    print("\n=== TEST 5: Slanted-wall 2-floor building (rotated 30 deg wing) ===")
    import math
    d = OUT / "t5"
    d.mkdir(parents=True, exist_ok=True)
    dxf = d / "slanted.dxf"
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    doc.layers.add("IES_F1")
    doc.layers.add("IES_F2")
    doc.layers.add("TEXT")
    ang = math.radians(30)
    ca, sa = math.cos(ang), math.sin(ang)

    def rot(x, y):
        return (x * ca - y * sa, x * sa + y * ca)

    for fl, layer in [(1, "IES_F1"), (2, "IES_F2")]:
        # Straight block + angled wing meeting at slanted boundary
        msp.add_lwpolyline([(0, 0), (8000, 0), (8000, 6000), (0, 6000)], close=True, dxfattribs={"layer": layer})
        _add_text(msp, f"{fl}F 四人宿舍", 4000, 3000, "TEXT")
        pts_w = [rot(0, 0), rot(0, -6000), rot(6000, -6000), rot(6000, 0)]
        # Offset slightly so it forms a slanted neighbour
        pts_w = [(x - 6200, y + 6000) for x, y in pts_w]
        msp.add_lwpolyline(pts_w, close=True, dxfattribs={"layer": layer})
        cx = sum(p[0] for p in pts_w) / 4
        cy = sum(p[1] for p in pts_w) / 4
        _add_text(msp, f"{fl}F 学习交流室", cx, cy, "TEXT")
    doc.saveas(dxf)

    out = d / "res"
    _run([str(dxf), "--out", str(out), "--height", "3.6,3.6"])
    gem = out / "slanted.gem"
    gem_model = model_from_ies(str(gem))
    assert len(gem_model.rooms) == 4, f"Expected 4 rooms, got {len(gem_model.rooms)}"
    assert all(not r.check_solid(0.01, 1, False) for r in gem_model.rooms), "Expected all slanted rooms solid!"
    print(f"OK T5: GEM={len(gem_model.rooms)} solid rooms across 2 floors with 30 deg wing")


def test_6_split_core():
    print("\n=== TEST 6: --split-core on 30x20m open office ===")
    d = OUT / "t6"
    d.mkdir(parents=True, exist_ok=True)
    dxf = d / "big_office.dxf"
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    doc.layers.add("IES_ROOMS")
    doc.layers.add("TEXT")
    _add_rect(msp, 0, 0, 30000, 20000, "IES_ROOMS")
    _add_text(msp, "开放办公区", 15000, 10000, "TEXT")
    doc.saveas(dxf)

    out = d / "res"
    _run([str(dxf), "--out", str(out), "--height", "3.6", "--split-core", "--wwr", "0.3"])
    gem = out / "big_office.gem"
    csvfile = out / "big_office_rooms.csv"
    gem_model = model_from_ies(str(gem))
    assert len(gem_model.rooms) == 5, f"Expected 1 Core + 4 Perimeter = 5 rooms, got {len(gem_model.rooms)}"
    rows = list(csv.DictReader(csvfile.open(encoding="utf-8-sig")))
    tot_area = sum(float(r["area_m2"]) for r in rows)
    assert abs(tot_area - 600.0) < 2.0, f"Area not preserved: {tot_area}"
    assert any("(Core)" in r["name"] for r in rows)
    assert any("Perim-N" in r["name"] for r in rows)
    print(f"OK T6: split into {len(rows)} zones, total_area={tot_area:.1f} m2")


def test_7_room_params():
    print("\n=== TEST 7: room_params.py classification, zone_id & LPD/OA math ===")
    sys.path.insert(0, str(HERE))
    import room_params

    d = OUT / "t7"
    d.mkdir(parents=True, exist_ok=True)
    rooms_csv = d / "sample_rooms.csv"
    rooms_csv.write_text(
        "floor,room_id,name,area_m2,height_m,volume_m3,conditioned,exterior_wall_m2,window_m2,exposure,perimeter_hint\n"
        "F1,RM000001,开放办公区,200,3.6,720,Yes,40,12,S,建议切4.5m周边/核心区\n"
        "F1,RM000002,开放办公区 2,100,3.6,360,Yes,20,6,S,\n"
        "F1,RM000003,四人,30,3.6,108,Yes,12,0,N,\n"
        "F1,RM000004,洗衣房,20,3.6,72,Yes,0,0,Core,\n"
        "F1,RM000005,学习交流室,40,3.6,144,Yes,15,4,Multi(N+E),\n"
        "F1,RM000006,神秘空间,15,3.6,54,Yes,0,0,Core,\n",
        encoding="utf-8-sig",
    )
    # Build temporary filled tables (do NOT commit unverified values)
    lpd_tmp = d / "lpd_tmp.csv"
    oa_tmp = d / "oa_tmp.csv"
    src_lpd = list(csv.DictReader((HERE / "tables" / "lpd_90_1.csv").open(encoding="utf-8-sig")))
    with lpd_tmp.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(src_lpd[0].keys()))
        w.writeheader()
        for r in src_lpd:
            r["lpd_w_per_ft2"] = "1.0"
            w.writerow(r)
    src_oa = list(csv.DictReader((HERE / "tables" / "oa_62_1.csv").open(encoding="utf-8-sig")))
    with oa_tmp.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(src_oa[0].keys()))
        w.writeheader()
        for r in src_oa:
            r["rp_cfm_per_person"] = "5"
            r["ra_cfm_per_ft2"] = "0.06"
            r["default_people_per_1000ft2"] = "5"
            w.writerow(r)

    out_csv = d / "sample_params.csv"
    stats = room_params.generate_params(rooms_csv, out_csv, lpd_csv=lpd_tmp, oa_csv=oa_tmp, ez=0.8)
    assert stats["rooms"] == 6 and stats["classified"] == 5 and stats["unmatched"] == ["神秘空间"], f"Stats: {stats}"
    rows = {r["room_id"]: r for r in csv.DictReader(out_csv.open(encoding="utf-8-sig")) if r["room_id"]}
    # Two South-facing open offices must share zone_id
    assert rows["RM000001"]["zone_id"] == rows["RM000002"]["zone_id"]
    # Dormitory & laundry classified
    assert rows["RM000003"]["space_type"] == "Dormitory"
    assert rows["RM000004"]["space_type"] == "Laundry"
    # Multi-exposure room stays isolated
    assert rows["RM000005"]["zone_id"] == "F1_RM000005"
    # Check math for RM000001: 200 m2 = 2152.78 ft2, LPD=1.0 -> 2153 W
    assert abs(float(rows["RM000001"]["allowance_w"]) - 2153.0) <= 1.0
    print(f"OK T7: classified {stats['classified']}/{stats['rooms']}, zones={stats['zones']}, math verified")


def test_8_directional_wwr():
    print("\n=== TEST 8: Directional WWR (--wwr N:0.1,S:0.4,E:0.2,W:0.2) ===")
    d = OUT / "t8"
    d.mkdir(parents=True, exist_ok=True)
    dxf = d / "dir_wwr.dxf"
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    doc.layers.add("IES_ROOMS")
    doc.layers.add("TEXT")
    _add_rect(msp, 0, 0, 10000, 10000, "IES_ROOMS")
    _add_text(msp, "开放办公区", 5000, 5000, "TEXT")
    doc.saveas(dxf)

    out = d / "res"
    _run([str(dxf), "--out", str(out), "--height", "3.5", "--wwr", "N:0.1,S:0.4,E:0.2,W:0.2"])
    gem_model = model_from_ies(str(out / "dir_wwr.gem"))
    assert len(gem_model.rooms) == 1
    rm = gem_model.rooms[0]
    by_dir = {}
    for fc in rm.faces:
        if fc.type.name == "Wall":
            n = fc.geometry.normal
            if n.y > 0.9:
                by_dir["N"] = sum(ap.geometry.area for ap in fc.apertures)
            elif n.y < -0.9:
                by_dir["S"] = sum(ap.geometry.area for ap in fc.apertures)
            elif n.x > 0.9:
                by_dir["E"] = sum(ap.geometry.area for ap in fc.apertures)
            elif n.x < -0.9:
                by_dir["W"] = sum(ap.geometry.area for ap in fc.apertures)
    assert by_dir["S"] > by_dir["E"] > by_dir["N"] > 0, f"Unexpected directional WWR areas: {by_dir}"
    assert abs(by_dir["S"] / by_dir["N"] - 4.0) < 0.25, f"Expected S~4xN, got {by_dir}"
    print(f"OK T8: window areas m2 = { {k: round(v,2) for k,v in by_dir.items()} }")


def test_9_params_xlsx():
    print("\n=== TEST 9: room_params.py live-formula Excel export ===")
    import openpyxl
    sys.path.insert(0, str(HERE))
    import room_params

    d = OUT / "t9"
    d.mkdir(parents=True, exist_ok=True)
    rooms_csv = d / "r.csv"
    rooms_csv.write_text(
        "floor,room_id,name,area_m2,height_m,volume_m3,conditioned,exterior_wall_m2,window_m2,exposure,perimeter_hint\n"
        "F1,RM000001,开放办公区,200,3.6,720,Yes,40,12,S,建议切4.5m周边/核心区\n"
        "F1,RM000002,小隔间,12,3.6,43.2,Yes,0,0,Core,\n",
        encoding="utf-8-sig",
    )
    out_csv = d / "r_params.csv"
    stats = room_params.generate_params(rooms_csv, out_csv)
    xlsx = Path(stats["out_xlsx"])
    assert xlsx.exists() and xlsx.stat().st_size > 1000
    wb = openpyxl.load_workbook(xlsx, data_only=False)
    assert wb.sheetnames == ["Rooms", "Tables_90_1_62_1", "Zone_Summary"], wb.sheetnames
    ws = wb["Rooms"]
    assert str(ws["E2"].value).startswith("=ROUND(D2*10.7639"), f"Expected area_ft2 formula: {ws['E2'].value}"
    assert str(ws["L2"].value).startswith("=IF("), f"Expected LPD lookup formula: {ws['L2'].value}"
    assert str(ws["D4"].value).startswith("=SUM("), f"Expected TOTAL SUM formula: {ws['D4'].value}"
    # Unmatched row 3 should have warning fill
    assert ws["A3"].fill.fgColor.rgb.endswith("FCE4D6"), f"Expected warn fill on row 3, got {ws['A3'].fill.fgColor.rgb}"
    print(f"OK T9: xlsx sheets={wb.sheetnames}, formulas & highlight verified")


def test_10_check_tools():
    print("\n=== TEST 10: check_tools.py uvalue + loads ===")
    sys.path.insert(0, str(HERE))
    import check_tools

    d = OUT / "t10"
    d.mkdir(parents=True, exist_ok=True)
    # 20mm plaster + 200mm aerated concrete + 50mm rock wool + 20mm plaster
    # R = 0.13 + 0.04 + 0.02/0.93 + 0.20/0.22 + 0.05/0.042 + 0.02/0.93 = 2.3125 -> U = 0.432
    layers_csv = d / "layers.csv"
    layers_csv.write_text(
        "construction,element_type,material,thickness_mm,conductivity_w_mk\n"
        "ExtWall_1,wall,水泥砂浆,20,\n"
        "ExtWall_1,wall,加气混凝土,200,\n"
        "ExtWall_1,wall,岩棉,50,\n"
        "ExtWall_1,wall,水泥砂浆,20,\n",
        encoding="utf-8-sig",
    )
    ures = check_tools.compute_uvalues(layers_csv, d / "u.csv")
    assert len(ures) == 1
    assert abs(float(ures[0]["u_w_m2k"]) - 0.432) < 0.01, f"Unexpected U: {ures[0]}"

    loads_csv = d / "loads.csv"
    loads_csv.write_text(
        "room_id,name,area_m2,conditioned,cooling_kw,heating_kw\n"
        "RM01,正常办公室,100,Yes,12,8\n"
        "RM02,漏设模板房间,50,Yes,0,0\n"
        "RM03,过热房间,20,Yes,7,2\n"
        "RM04,车库,40,No,0,0\n",
        encoding="utf-8-sig",
    )
    lres = check_tools.check_loads(loads_csv, cool_max=220, heat_max=180, out_csv=d / "lc.csv")
    flagged_names = {r["name"]: r["flags"] for r in lres["flagged"]}
    assert "漏设模板房间" in flagged_names and "ZERO_COOLING" in flagged_names["漏设模板房间"]
    assert "过热房间" in flagged_names and "HIGH_COOLING" in flagged_names["过热房间"]
    assert "车库" not in flagged_names and "正常办公室" not in flagged_names
    print(f"OK T10: U={ures[0]['u_w_m2k']} W/m2K, flagged={flagged_names}")


def test_11_ascii_gem():
    print("\n=== TEST 11: --ascii-gem produces pure ASCII GEM while CSV keeps Chinese ===")
    d = OUT / "t11"
    d.mkdir(parents=True, exist_ok=True)
    dxf = d / "office_cn_ascii.dxf"
    _make_chinese_office_dxf(dxf)
    out = d / "res"
    _run([str(dxf), "--out", str(out), "--height", "3.2", "--ascii-gem"])

    gem = out / "office_cn_ascii.gem"
    gem_txt = gem.read_text(encoding="utf-8")
    non_ascii = [ch for ch in gem_txt if ord(ch) >= 128]
    assert not non_ascii, f"Found non-ASCII chars in --ascii-gem output: {non_ascii[:10]}"
    gm = model_from_ies(str(gem))
    assert len(gm.rooms) == 6
    rows = list(csv.DictReader((out / "office_cn_ascii_rooms.csv").open(encoding="utf-8-sig")))
    assert {"开放办公区", "会议室", "茶水间"}.issubset({r["name"] for r in rows})
    print(f"OK T11: pure ASCII GEM ({len(gm.rooms)} rooms), Chinese names preserved in CSV")


def test_12_iesve_apply_params_mock():
    print("\n=== TEST 12: iesve_apply_params.py with mock iesve API ===")
    sys.path.insert(0, str(HERE))
    import types
    import iesve_apply_params as iap

    d = OUT / "t12"
    d.mkdir(parents=True, exist_ok=True)
    pcsv = d / "mock_params.csv"
    pcsv.write_text(
        "floor,room_id,name,area_m2,space_type,zone_id\n"
        "F1,RM000001,开放办公区,200,Office - open plan,F1_Office_S\n"
        "F1,RM000002,会议室,35,Conference/meeting,F1_Conf_N\n"
        "F1,RM000003,走廊,50,Corridor,F1_Corr_Core\n",
        encoding="utf-8-sig",
    )

    calls = {"schemes": [], "groups": [], "group_assigns": [], "tpl_assigns": [], "const_assigns": [], "rebuilt": 0}

    class FakeSurf:
        def __init__(self, stype, ori):
            self._p = {"type": stype, "orientation": ori, "is_external": True}
        def get_properties(self):
            return self._p

    class FakeBody:
        def __init__(self, bid, name, surfs):
            self.id = bid
            self.name = name
            self.type = "room"
            self._surfs = surfs
        def get_surfaces(self):
            return self._surfs
        def assign_construction(self, cobj, surf):
            calls["const_assigns"].append((self.id, cobj, surf.get_properties()["orientation"]))

    class FakeModel:
        def __init__(self, bodies):
            self._bodies = bodies
        def get_bodies(self, selectedOnly=False):
            return self._bodies
        def assign_thermal_template_to_rooms(self, tpl, rids):
            calls["tpl_assigns"].append((tpl.name, list(rids)))
        def rebuild_adjacencies(self):
            calls["rebuilt"] += 1

    class FakeTpl:
        def __init__(self, name):
            self.name = name

    class FakeProject:
        def __init__(self, model):
            self.models = [model]
        def thermal_templates(self, assigned=False):
            return {
                "h1": FakeTpl("Office - Open Plan"),
                "h2": FakeTpl("Conference"),
                "h3": FakeTpl("Corridor"),
            }

    class FakeRoomGroups:
        def create_grouping_scheme(self, name):
            calls["schemes"].append(name)
            return 101
        def create_room_group(self, scheme, name, colour=(0, 0, 0)):
            calls["groups"].append((scheme, name))
            return f"g_{name}"
        def assign_rooms_to_group(self, scheme, gh, rids):
            calls["group_assigns"].append((scheme, gh, list(rids)))

    class FakeCdbProj:
        def get_constructions(self):
            return {"GLZ_S": "OBJ_GLZ_S", "WALL_ALL": "OBJ_WALL_ALL"}

    class FakeCdb:
        @staticmethod
        def get_current_database():
            obj = types.SimpleNamespace(get_projects=lambda: [FakeCdbProj()])
            return obj

    b1 = FakeBody("RM000001", "开放办公区", [FakeSurf("ext_wall", 180.0), FakeSurf("ext_glazing", 180.0)])
    b2 = FakeBody("RM000002", "会议室", [FakeSurf("ext_wall", 0.0)])
    b3 = FakeBody("RM000003", "走廊", [])
    proj = FakeProject(FakeModel([b1, b2, b3]))

    fake_iesve = types.SimpleNamespace(
        VEBody_type=types.SimpleNamespace(room="room"),
        VEProject=types.SimpleNamespace(get_current_project=lambda: proj),
        RoomGroups=FakeRoomGroups,
        VECdbDatabase=FakeCdb,
    )

    # Step 1: DRY_RUN auto-generates iesve_mapping.csv with fuzzy-matched VE templates (zero dict editing!)
    s1 = iap.apply_params(params_csv=str(pcsv), dry_run=True, iesve_mod=fake_iesve)
    m_csv = Path(s1["mapping_csv"])
    assert m_csv.exists(), "Expected auto-generated iesve_mapping.csv"
    tmap_auto, _, _ = iap.read_mapping_csv(m_csv)
    assert tmap_auto["Office - open plan"] == "Office - Open Plan", f"Fuzzy match failed: {tmap_auto}"
    assert tmap_auto["Conference/meeting"] == "Conference", f"Fuzzy match failed: {tmap_auto}"
    assert tmap_auto["Corridor"] == "Corridor", f"Fuzzy match failed: {tmap_auto}"

    # Simulate user filling 2 facade rows in Excel (iesve_mapping.csv) and running DRY_RUN=False
    m_rows = list(csv.DictReader(m_csv.open(encoding="utf-8-sig")))
    for r in m_rows:
        if r["kind"] == "facade_wall" and r["cad2ies_key"] == "*":
            r["ve_target"] = "WALL_ALL"
        if r["kind"] == "facade_glazing" and r["cad2ies_key"] == "S":
            r["ve_target"] = "GLZ_S"
    with m_csv.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(m_rows[0].keys()))
        w.writeheader()
        w.writerows(m_rows)

    stats = iap.apply_params(params_csv=str(pcsv), dry_run=False, iesve_mod=fake_iesve)
    assert stats["matched_rooms"] == 3 and stats["groups"] == 3 and stats["template_assigned_rooms"] == 3
    assert stats["facade_surfaces"] == 3 and calls["rebuilt"] == 1
    assert ("RM000001", "OBJ_GLZ_S", 180.0) in calls["const_assigns"]
    print(f"OK T12: auto iesve_mapping.csv + mock iesve apply_params verified ({stats})")


def test_13_auto_3d_checklist_and_export_loads():
    print("\n=== TEST 13: auto _3d.html, _待确认清单.txt, and iesve_export_loads.py ===")
    import types
    import openpyxl
    sys.path.insert(0, str(HERE))
    import iesve_export_loads as iel

    # Verify T1 automatically generated _3d.html and _待确认清单.txt
    t1_res = OUT / "t1" / "res"
    html3d = t1_res / "office_cn_3d.html"
    chk = t1_res / "office_cn_待确认清单.txt"
    assert html3d.exists() and html3d.stat().st_size > 4000, f"Missing/small 3D HTML: {html3d}"
    assert "GEM 实读回检" in html3d.read_text(encoding="utf-8")
    assert chk.exists(), f"Missing checklist: {chk}"
    chk_txt = chk.read_text(encoding="utf-8")
    assert "老师您好" in chk_txt and "共 6 个空间" in chk_txt, f"Unexpected checklist:\n{chk_txt}"

    # Mock iesve.ResultsReader for iesve_export_loads.py
    d = OUT / "t13"
    d.mkdir(parents=True, exist_ok=True)
    aps = d / "demo.aps"
    aps.write_text("mock", encoding="utf-8")

    class FakeBody:
        def __init__(self, bid, name, area):
            self.id = bid; self.name = name; self.floor_area = area; self.type = "room"

    class FakeReader:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_room_results(self, rid, aps_var, vista_var, level, s, e):
            data = {
                ("RM01", "Cooling plant sensible load"): [4.0, 12.0, 8.0],
                ("RM01", "Heating plant sensible load"): [2.0, 6.0],
                ("RM02", "Cooling plant sensible load"): [0.0, 0.0],
                ("RM02", "Heating plant sensible load"): [0.0, 0.0],
                ("RM03", "Cooling plant sensible load"): [1.0, 8.0],  # 8 kW / 20 m2 = 400 W/m2
                ("RM03", "Heating plant sensible load"): [1.0, 2.0],
            }
            return data.get((rid, aps_var))

    fake_proj = types.SimpleNamespace(
        models=[types.SimpleNamespace(get_bodies=lambda selectedOnly=False: [
            FakeBody("RM01", "开放办公区", 100.0),
            FakeBody("RM02", "漏设模板房", 40.0),
            FakeBody("RM03", "西晒过热房", 20.0),
        ])]
    )
    fake_iesve = types.SimpleNamespace(
        VEBody_type=types.SimpleNamespace(room="room"),
        VEProject=types.SimpleNamespace(get_current_project=lambda: fake_proj),
        ResultsReader=types.SimpleNamespace(open=lambda p: FakeReader()),
    )
    res = iel.export_loads(str(aps), out_dir=str(d), iesve_mod=fake_iesve)
    flagged = {r["name"]: r["flags"] for r in res["flagged"]}
    assert "漏设模板房" in flagged and "ZERO_COOLING" in flagged["漏设模板房"]
    assert "西晒过热房" in flagged and "HIGH_COOLING" in flagged["西晒过热房"]
    assert "开放办公区" not in flagged
    wb = openpyxl.load_workbook(res["out_xlsx"])
    assert wb.sheetnames == ["Room_Loads", "Summary"]
    print(f"OK T13: 3D HTML + checklist + mock iesve_export_loads verified (flagged={flagged})")


def test_14_company_keyword_learning():
    print("\n=== TEST 14: room_params.py auto-learning company keywords ===")
    sys.path.insert(0, str(HERE))
    import room_params

    d = OUT / "t14"
    d.mkdir(parents=True, exist_ok=True)
    custom_kw = d / "custom_keywords.csv"
    edited = d / "edited_params.csv"
    edited.write_text(
        "floor,room_id,name,area_m2,space_type,classified_by\n"
        "F1,RM01,小隔间,4.5,Storage,manual\n"
        "F1,RM02,茶歇区,18.0,Break room/pantry,manual\n",
        encoding="utf-8-sig",
    )
    learned = room_params.learn_from_params(edited, custom_csv=custom_kw)
    assert len(learned) == 2 and custom_kw.exists(), f"Expected 2 learned keywords: {learned}"

    # Next project automatically recognizes both company terms!
    next_rooms = d / "next_rooms.csv"
    next_rooms.write_text(
        "floor,room_id,name,area_m2,conditioned,exposure\n"
        "F2,RM01,2F 小隔间,5.0,Yes,Core\n"
        "F2,RM02,员工茶歇区,22.0,Yes,N\n",
        encoding="utf-8-sig",
    )
    stats = room_params.generate_params(next_rooms, d / "next_params.csv", custom_csv=custom_kw)
    assert stats["classified"] == 2 and not stats["unmatched"], f"Expected auto-classification: {stats}"
    print(f"OK T14: learned {learned}, auto-classified 2/2 on next project")


def test_15_project_hub_auto_match_and_diff():
    print("\n=== TEST 15: project_hub.py auto-match, Rev A->B diff & edit carry-over ===")
    sys.path.insert(0, str(HERE))
    import project_hub

    d = OUT / "t15"
    ws = d / "workspace"
    custom_kw = d / "custom_kw.csv"
    d.mkdir(parents=True, exist_ok=True)

    rev_a = d / "TowerA_Rev1_rooms.csv"
    rev_a.write_text(
        "floor,room_id,name,area_m2,conditioned,exposure\n"
        "F1,RM01,开放办公区,200,Yes,S\n"
        "F1,RM02,会议室,30,Yes,N\n"
        "F1,RM03,走廊,50,Yes,Core\n"
        "F1,RM04,旧杂物角,10,No,Core\n",
        encoding="utf-8-sig",
    )
    r1 = project_hub.ingest_revision(ws, rev_a, project_name="上海A楼", custom_keywords_csv=custom_kw)
    assert r1["project"] == "上海A楼" and not r1["matched_existing"]

    # Simulate user manually classifying 旧杂物角 and setting people=15 on 会议室 in v01 params.csv
    v1_params = Path(r1["version_dir"]) / "params.csv"
    rows = list(csv.DictReader(v1_params.open(encoding="utf-8-sig")))
    for r in rows:
        if r["name"] == "会议室":
            r["people"] = "15"
            r["people_from"] = "manual"
    with v1_params.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    # Remove v01 xlsx so ingest reads our edited v01 params.csv
    (Path(r1["version_dir"]) / "params.xlsx").unlink(missing_ok=True)

    # Now drop a completely differently named Rev B file WITHOUT specifying --project!
    rev_b = d / "20270112_建筑师改图_rooms.csv"
    rev_b.write_text(
        "floor,room_id,name,area_m2,conditioned,exposure\n"
        "F1,RM01,开放办公区,230,Yes,S\n"   # area changed +30 m2
        "F1,RM02,会议室,30,Yes,N\n"         # unchanged (should carry over people=15!)
        "F1,RM03,走廊,50,Yes,Core\n"        # unchanged
        "F1,RM04,新增茶水间,18,Yes,E\n",    # added; 旧杂物角 removed
        encoding="utf-8-sig",
    )
    r2 = project_hub.ingest_revision(ws, rev_b, custom_keywords_csv=custom_kw)
    assert r2["matched_existing"] and r2["project"] == "上海A楼", f"Should auto-match 上海A楼: {r2}"
    assert r2["carried_over_rooms"] >= 2, f"Should carry over manual edits: {r2}"
    counts = r2["diff"]["counts"]
    assert counts.get("ADDED") == 1 and counts.get("REMOVED") == 1 and counts.get("AREA_CHANGED") == 1 and counts.get("UNCHANGED") == 2, counts
    assert Path(r2["diff"]["out_xlsx"]).exists() and Path(r2["diff"]["out_txt"]).exists()
    # Verify people=15 was carried over to v02 rooms.csv
    v2_rows = {r["name"]: r for r in csv.DictReader((Path(r2["version_dir"]) / "rooms.csv").open(encoding="utf-8-sig"))}
    assert v2_rows["会议室"]["people"] == "15", f"Expected carried-over people=15: {v2_rows['会议室']}"
    print(f"OK T15: auto-matched '{r2['project']}' ({r2['similarity']:.0%}), diff={counts}, carried={r2['carried_over_rooms']}")


def test_16_baseline_vs_proposed_compare():
    print("\n=== TEST 16: iesve_export_loads.py Baseline vs Proposed comparison + BarChart ===")
    import openpyxl
    sys.path.insert(0, str(HERE))
    import iesve_export_loads as iel

    d = OUT / "t16"
    d.mkdir(parents=True, exist_ok=True)
    b_csv = d / "baseline.csv"
    p_csv = d / "proposed.csv"
    b_csv.write_text("category,kwh\nHeating,40000\nCooling,80000\nLighting,50000\nEquipment,30000\n", encoding="utf-8-sig")
    p_csv.write_text("category,kwh\nHeating,32000\nCooling,60000\nLighting,35000\nEquipment,28000\n", encoding="utf-8-sig")

    out_xlsx = d / "compare.xlsx"
    res = iel.compare_results(b_csv, p_csv, out_xlsx, total_area_m2=2000.0)
    # 200000 -> 155000 = 45000 kWh saved = 22.5%
    assert abs(res["savings_kwh"] - 45000.0) < 0.1 and abs(res["savings_pct"] - 22.5) < 0.1, res
    wb = openpyxl.load_workbook(out_xlsx, data_only=False)
    ws = wb["EndUse_Comparison"]
    assert str(ws["D2"].value) == "=B2-C2"
    assert len(ws._charts) == 1, "Expected embedded BarChart in EndUse_Comparison"
    print(f"OK T16: Baseline 200k -> Proposed 155k kWh, savings={res['savings_pct']}%, BarChart verified")


if __name__ == "__main__":
    if OUT.exists():
        shutil.rmtree(OUT)
    test_1_mode_a_chinese_office()
    test_2_mode_a_two_floor()
    test_3_mode_b_real_dxf()
    test_4_per_floor_heights()
    test_5_slanted_wall_two_floor()
    test_6_split_core()
    test_7_room_params()
    test_8_directional_wwr()
    test_9_params_xlsx()
    test_10_check_tools()
    test_11_ascii_gem()
    test_12_iesve_apply_params_mock()
    test_13_auto_3d_checklist_and_export_loads()
    test_14_company_keyword_learning()
    test_15_project_hub_auto_match_and_diff()
    test_16_baseline_vs_proposed_compare()
    print("\nALL TESTS PASSED")
