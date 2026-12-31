"""Self-contained verification for cad2ies.py (Mode A Chinese, Mode A 2-floor, Mode B real DXF)."""
from __future__ import annotations

import csv
import os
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
    print("\n=== TEST 5: Slanted-wall 2-floor positive (2x 4x3m, 0.2m gap, rotated 30 deg) + overlap block (#11) ===")
    import math
    d = OUT / "t5"
    d.mkdir(parents=True, exist_ok=True)
    ang = math.radians(30)
    ca, sa = math.cos(ang), math.sin(ang)

    def rot(x, y):
        return (x * ca - y * sa, x * sa + y * ca)

    # 5a: Positive case — two 4x3m rectangles separated by 200 mm, both rotated 30 deg
    dxf_ok = d / "slanted_ok.dxf"
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    doc.layers.add("IES_F1")
    doc.layers.add("IES_F2")
    doc.layers.add("TEXT")
    for fl, layer in [(1, "IES_F1"), (2, "IES_F2")]:
        r1 = [rot(0, 0), rot(4000, 0), rot(4000, 3000), rot(0, 3000)]
        r2 = [rot(4200, 0), rot(8200, 0), rot(8200, 3000), rot(4200, 3000)]
        msp.add_lwpolyline(r1, close=True, dxfattribs={"layer": layer})
        msp.add_lwpolyline(r2, close=True, dxfattribs={"layer": layer})
        _add_text(msp, f"{fl}F 四人宿舍", *rot(2000, 1500), "TEXT")
        _add_text(msp, f"{fl}F 学习交流室", *rot(6200, 1500), "TEXT")
    doc.saveas(dxf_ok)

    out_ok = d / "res_ok"
    _run([str(dxf_ok), "--out", str(out_ok), "--height", "3.0,3.0"])
    gem = out_ok / "slanted_ok.gem"
    gem_model = model_from_ies(str(gem))
    assert len(gem_model.rooms) == 4, f"Expected 4 rooms, got {len(gem_model.rooms)}"
    assert all(not r.check_solid(0.001, 1, False) for r in gem_model.rooms), "Expected all slanted rooms solid!"
    # Verify non-overlapping footprint area per floor (~24.6 m2) and paired interior walls
    rows = list(csv.DictReader((out_ok / "slanted_ok_rooms.csv").open(encoding="utf-8-sig")))
    f1_area = sum(float(r["area_m2"]) for r in rows if r["floor"] == "F1")
    assert abs(f1_area - 24.6) < 0.3, f"Expected ~24.6 m2 centerline area per floor, got {f1_area}"

    # 5b: Negative case (#11) — overlapping input outlines must be blocked with non-zero exit and no GEM
    dxf_bad = d / "slanted_overlap.dxf"
    doc2 = ezdxf.new("R2010")
    doc2.header["$INSUNITS"] = 4
    msp2 = doc2.modelspace()
    doc2.layers.add("IES_F1")
    doc2.layers.add("TEXT")
    msp2.add_lwpolyline([(0, 0), (8000, 0), (8000, 6000), (0, 6000)], close=True, dxfattribs={"layer": "IES_F1"})
    _add_text(msp2, "1F 宿舍", 4000, 3000, "TEXT")
    pts_ov = [(rot(x, y)[0] - 6200, rot(x, y)[1] + 6000) for x, y in [(0, 0), (0, -6000), (6000, -6000), (6000, 0)]]
    msp2.add_lwpolyline(pts_ov, close=True, dxfattribs={"layer": "IES_F1"})
    _add_text(msp2, "1F 交流室", sum(p[0] for p in pts_ov) / 4, sum(p[1] for p in pts_ov) / 4, "TEXT")
    doc2.saveas(dxf_bad)

    out_bad = d / "res_bad"
    res_bad = subprocess.run(
        [sys.executable, str(SCRIPT), str(dxf_bad), "--out", str(out_bad), "--height", "3.6"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    assert res_bad.returncode != 0, "Expected non-zero exit on overlapping input rooms!"
    assert "重叠" in res_bad.stdout, f"Expected overlap diagnostic:\n{res_bad.stdout}"
    assert not (out_bad / "slanted_overlap.gem").exists(), "Must not export broken overlapping GEM!"

    # 5c: Reused explicit --out folder (#11 follow-up): failed overlap run must archive stale GEM/CSV
    import json as _json
    reuse_dxf = d / "reuse.dxf"
    reuse_out = d / "res_reuse"
    shutil.copyfile(dxf_ok, reuse_dxf)
    _run([str(reuse_dxf), "--out", str(reuse_out), "--height", "3.0,3.0"])
    assert (reuse_out / "reuse.gem").exists()
    shutil.copyfile(dxf_bad, reuse_dxf)
    res_reuse = subprocess.run(
        [sys.executable, str(SCRIPT), str(reuse_dxf), "--out", str(reuse_out), "--height", "3.6"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    assert res_reuse.returncode == 2
    assert not (reuse_out / "reuse.gem").exists(), "Stale GEM must be archived out of reused --out on failure (#11)!"
    assert not (reuse_out / "reuse_rooms.csv").exists(), "Stale CSV must be archived out of reused --out on failure (#11)!"
    manifest = _json.loads((reuse_out / "run_manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "FAILED_OVERLAP" and manifest.get("archived_previous_dir")
    assert (reuse_out / manifest["archived_previous_dir"] / "reuse.gem").exists(), "Old GEM should stay archived for inspection"

    # 5d: Reused explicit --out folder (#11 follow-up): 0-room DXF must publish UNDERLAY_ONLY and archive stale GEM
    reuse_out2 = d / "res_reuse_empty"
    shutil.copyfile(dxf_ok, reuse_dxf)
    _run([str(reuse_dxf), "--out", str(reuse_out2), "--height", "3.0,3.0"])
    assert (reuse_out2 / "reuse.gem").exists()
    doc_empty = ezdxf.new("R2010")
    doc_empty.header["$INSUNITS"] = 4
    doc_empty.modelspace().add_line((0, 0), (6000, 0), dxfattribs={"layer": "WALL"})
    doc_empty.saveas(reuse_dxf)
    _run([str(reuse_dxf), "--out", str(reuse_out2), "--height", "3.0,3.0"])
    assert not (reuse_out2 / "reuse.gem").exists(), "Stale GEM must be archived when 0 rooms extracted (#11)!"
    manifest2 = _json.loads((reuse_out2 / "run_manifest.json").read_text(encoding="utf-8"))
    assert manifest2["status"] == "UNDERLAY_ONLY" and not manifest2["published_files"] and manifest2.get("archived_previous_dir")

    # 5e: Multi-floor missing / corrupted DXF guard (#19): default fails cleanly without publishing half-building!
    import cad2ies as _cad2ies
    m19_dir = d / "m19"
    m19_dir.mkdir(parents=True, exist_ok=True)
    f1_ok = m19_dir / "1F.dxf"
    f2_missing = m19_dir / "2F.dxf"
    f2_bad = m19_dir / "2F_corrupt.dxf"
    shutil.copyfile(OUT / "t1" / "office_cn.dxf", f1_ok)
    f2_bad.write_text("NOT_A_VALID_DXF_CONTENT", encoding="utf-8")

    # Subcase 1: missing 2F.dxf -> exit 2, status=FAILED_INPUT, failed_inputs recorded, published_files=[]
    out_miss = m19_dir / "out_miss"
    rc_miss = _cad2ies.main([str(f1_ok), str(f2_missing), "--out", str(out_miss), "--height", "3.0,3.0"])
    assert rc_miss == 2, f"Expected exit 2 on missing floor DXF (#19), got {rc_miss}"
    mf_miss = _json.loads((out_miss / "run_manifest.json").read_text(encoding="utf-8"))
    assert mf_miss["status"] == "FAILED_INPUT" and not mf_miss["published_files"]
    assert len(mf_miss["failed_inputs"]) == 1 and mf_miss["failed_inputs"][0]["reason"] == "not_found", mf_miss
    assert not list(out_miss.glob("*.gem")), "Must not publish half-building GEM when a floor DXF is missing (#19)!"

    # Subcase 2: corrupted 2F_corrupt.dxf -> exit 2, status=FAILED_INPUT, reason=read_error
    out_corrupt = m19_dir / "out_corrupt"
    rc_cor = _cad2ies.main([str(f1_ok), str(f2_bad), "--out", str(out_corrupt), "--height", "3.0,3.0"])
    assert rc_cor == 2, f"Expected exit 2 on corrupted floor DXF (#19), got {rc_cor}"
    mf_cor = _json.loads((out_corrupt / "run_manifest.json").read_text(encoding="utf-8"))
    assert mf_cor["status"] == "FAILED_INPUT" and not mf_cor["published_files"]
    assert len(mf_cor["failed_inputs"]) == 1 and mf_cor["failed_inputs"][0]["reason"] == "read_error", mf_cor

    # Subcase 3: explicit --allow-partial -> status=PARTIAL, published_files=[], draft isolated under partial_draft/
    out_part = m19_dir / "out_partial"
    rc_part = _cad2ies.main([str(f1_ok), str(f2_missing), "--out", str(out_part), "--height", "3.0,3.0", "--allow-partial"])
    assert rc_part == 0
    mf_part = _json.loads((out_part / "run_manifest.json").read_text(encoding="utf-8"))
    assert mf_part["status"] == "PARTIAL" and not mf_part["published_files"] and mf_part.get("draft_files"), mf_part
    assert not list(out_part.glob("*.gem")) and (out_part / "partial_draft" / "1F_multi.gem").exists()

    # Subcase 4: both floors present -> exit 0, status=OK, 12 rooms published
    shutil.copyfile(f1_ok, f2_missing)
    out_both = m19_dir / "out_both"
    rc_both = _cad2ies.main([str(f1_ok), str(f2_missing), "--out", str(out_both), "--height", "3.0,3.0"])
    assert rc_both == 0
    mf_both = _json.loads((out_both / "run_manifest.json").read_text(encoding="utf-8"))
    assert mf_both["status"] == "OK" and not mf_both["failed_inputs"] and "1F_multi.gem" in mf_both["published_files"], mf_both
    assert len(model_from_ies(str(out_both / "1F_multi.gem")).rooms) == 12
    print(f"OK T5: positive 30 deg wing ({f1_area:.1f} m2/floor, 4 solid) + #11 stale & #19 multi-input guards verified")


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
    assert str(ws["E2"].value) == "=D2*10.7639", f"Expected unrounded area_ft2 formula (#12): {ws['E2'].value}"
    assert str(ws["N2"].value) == '=IF(L2="","",L2*E2)', f"Expected unrounded allowance_w formula (#12): {ws['N2'].value}"
    assert ws["E2"].number_format == "0.0" and ws["N2"].number_format == "0"
    assert str(ws["L2"].value).startswith("=IF("), f"Expected LPD lookup formula: {ws['L2'].value}"
    assert str(ws["D4"].value) == '=IF(COUNT(D2:D3)=0,"",SUM(D2:D3))', f"Expected COUNT-guarded TOTAL SUM (#12): {ws['D4'].value}"
    assert str(ws["N4"].value) == '=IF(COUNT(N2:N3)=0,"",SUM(N2:N3))', f"Expected COUNT-guarded allowance TOTAL (#12): {ws['N4'].value}"
    assert str(ws["O4"].value) == '=IF(COUNT(O2:O3)=0,"",SUM(O2:O3))', f"Expected COUNT-guarded installed TOTAL (#12): {ws['O4'].value}"
    assert str(ws["W4"].value) == '=IF(COUNT(W2:W3)=0,"",SUM(W2:W3))', f"Expected COUNT-guarded voz TOTAL (#12): {ws['W4'].value}"
    assert str(ws["X4"].value) == '=IF(COUNT(X2:X3)=0,"",SUM(X2:X3))', f"Expected COUNT-guarded voz_ls TOTAL (#12): {ws['X4'].value}"
    assert "COUNT(O2:O3)" in str(ws["P4"].value), f"Expected partial coverage note in P4 (#12): {ws['P4'].value}"
    # Unmatched row 3 should have warning fill
    assert ws["A3"].fill.fgColor.rgb.endswith("FCE4D6"), f"Expected warn fill on row 3, got {ws['A3'].fill.fgColor.rgb}"
    # Boundary check (#12): 10 m2 * 10.7639 * 1.0 = 107.639 W -> installed 108 W -> NO in CSV, unrounded formula in Excel;
    # and high-precision area 10.004 m2 * 10.7639 = 107.682 W vs 107.65 W -> YES in CSV & raw 10.004 preserved in D2!
    b_rooms = d / "b_rooms.csv"
    b_rooms.write_text(
        "name,room_id,area_m2,space_type,installed_w\n"
        "Office,A,10,X,108\n"
        "Office2,B,10,X,107\n"
        "Office3,C,10.004,X,107.65\n",
        encoding="utf-8-sig",
    )
    b_lpd = d / "b_lpd.csv"
    b_lpd.write_text("space_type,lpd_w_per_ft2\nX,1\n", encoding="utf-8-sig")
    room_params.generate_params(b_rooms, d / "b_params.csv", lpd_csv=b_lpd)
    b_rows = {r["room_id"]: r for r in csv.DictReader((d / "b_params.csv").open(encoding="utf-8-sig")) if r["room_id"]}
    assert b_rows["A"]["lighting_ok"] == "NO" and b_rows["B"]["lighting_ok"] == "YES" and b_rows["C"]["lighting_ok"] == "YES"
    b_ws = openpyxl.load_workbook(d / "b_params.xlsx", data_only=False)["Rooms"]
    assert abs(float(b_ws["D4"].value) - 10.004) < 1e-9, f"Expected full precision 10.004 in Excel D4 (#12): {b_ws['D4'].value}"
    print(f"OK T9: xlsx sheets={wb.sheetnames}, unrounded precision (#12) & highlight verified")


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

    # Regression #13: duplicate room names across floors must NOT cross-match when ID misses (order-invariant!)
    dup_csv = d / "dup_names.csv"
    for order in (
        ["F1,A,会议室,Conference/meeting,Z1", "F2,B,会议室,Conference/meeting,Z2"],
        ["F2,B,会议室,Conference/meeting,Z2", "F1,A,会议室,Conference/meeting,Z1"],
    ):
        dup_csv.write_text("floor,room_id,name,space_type,zone_id\n" + "\n".join(order) + "\n", encoding="utf-8-sig")
        b_miss = FakeBody("VE-999", "会议室", [])
        b_hit = FakeBody("A", "会议室", [])
        proj2 = FakeProject(FakeModel([b_miss, b_hit]))
        fake_iesve2 = types.SimpleNamespace(
            VEBody_type=types.SimpleNamespace(room="room"),
            VEProject=types.SimpleNamespace(get_current_project=lambda: proj2),
            RoomGroups=FakeRoomGroups,
            VECdbDatabase=FakeCdb,
        )
        s_dup = iap.apply_params(params_csv=str(dup_csv), dry_run=True, template_map={}, iesve_mod=fake_iesve2)
        assert s_dup["matched_rooms"] == 1 and s_dup["ambiguous_rooms"] == 1, f"Expected 1 ID hit + 1 ambiguous skip (#13): {s_dup}"

    # Regression #13 follow-up: reverse duplicate in VE model (CSV has 1 row VE-1/会议室, VE has VE-1 & VE-2 both named 会议室)
    rev_csv = d / "rev_dup.csv"
    rev_csv.write_text("floor,room_id,name,space_type,zone_id\nF1,VE-1,会议室,Conference/meeting,Z1\n", encoding="utf-8-sig")
    calls["group_assigns"].clear()
    proj3 = FakeProject(FakeModel([FakeBody("VE-1", "会议室", []), FakeBody("VE-2", "会议室", [])]))
    fake_iesve3 = types.SimpleNamespace(
        VEBody_type=types.SimpleNamespace(room="room"),
        VEProject=types.SimpleNamespace(get_current_project=lambda: proj3),
        RoomGroups=FakeRoomGroups,
        VECdbDatabase=FakeCdb,
    )
    s_rev = iap.apply_params(params_csv=str(rev_csv), dry_run=False, template_map={}, iesve_mod=fake_iesve3)
    assert s_rev["matched_rooms"] == 1 and s_rev["ambiguous_rooms"] == 1, f"VE-2 must not borrow VE-1's CSV row (#13): {s_rev}"
    assert calls["group_assigns"] == [(101, "g_Z1", ["VE-1"])], f"Z1 must only contain VE-1 (#13): {calls['group_assigns']}"
    # Also when neither VE room matches by ID but both share a name matching a single CSV row -> both ambiguous (0 matched)
    proj4 = FakeProject(FakeModel([FakeBody("VE-2", "会议室", []), FakeBody("VE-3", "会议室", [])]))
    fake_iesve4 = types.SimpleNamespace(
        VEBody_type=types.SimpleNamespace(room="room"),
        VEProject=types.SimpleNamespace(get_current_project=lambda: proj4),
        RoomGroups=FakeRoomGroups,
        VECdbDatabase=FakeCdb,
    )
    s_rev2 = iap.apply_params(params_csv=str(rev_csv), dry_run=True, template_map={}, iesve_mod=fake_iesve4)
    assert s_rev2["matched_rooms"] == 0 and s_rev2["ambiguous_rooms"] == 2, f"Duplicate VE names must not match (#13): {s_rev2}"

    # Regression #13 cross-revision guard: old CSV with shifted RM000001..2 must NOT assign Z1 to 仓库 / Z2 to 会议室!
    old_csv = d / "old_rev.csv"
    old_csv.write_text(
        "floor,room_id,name,space_type,zone_id\n"
        "F1,RM000001,会议室,Conference/meeting,Z1\n"
        "F1,RM000002,办公室,Office - enclosed,Z2\n",
        encoding="utf-8-sig",
    )
    calls["group_assigns"].clear()
    calls["const_assigns"].clear()
    proj5 = FakeProject(FakeModel([
        FakeBody("RM000001", "仓库", [FakeSurf("external wall", 180.0), FakeSurf("external roof", 180.0)]),
        FakeBody("RM000002", "会议室", [FakeSurf("external wall", 180.0), FakeSurf("external roof", 180.0)]),
        FakeBody("RM000003", "办公室", [FakeSurf("external wall", 180.0), FakeSurf("external roof", 180.0)]),
    ]))
    fake_iesve5 = types.SimpleNamespace(
        VEBody_type=types.SimpleNamespace(room="room"),
        VEProject=types.SimpleNamespace(get_current_project=lambda: proj5),
        RoomGroups=FakeRoomGroups,
        VECdbDatabase=FakeCdb,
    )
    s_old = iap.apply_params(
        params_csv=str(old_csv), dry_run=False, template_map={},
        wall_constructions={"*": "WALL_ALL"}, iesve_mod=fake_iesve5,
    )
    assert s_old["matched_rooms"] == 0 and s_old["ambiguous_rooms"] == 3 and not calls["group_assigns"], (
        f"Cross-revision shifted RM IDs must not write any groups (#13): {s_old}, assigns={calls['group_assigns']}"
    )
    assert s_old["facade_surfaces"] == 0 and not calls["const_assigns"], (
        f"Cross-revision conflict must not write facade constructions (#13): {s_old}, consts={calls['const_assigns']}"
    )
    # Same-revision duplicate names with matching RM IDs bind walls cleanly and NEVER assign wall to external roof!
    same_rev_csv = d / "same_rev.csv"
    same_rev_csv.write_text(
        "floor,room_id,name,space_type,zone_id\n"
        "F1,RM000001,会议室,Conference/meeting,Z1\n"
        "F1,RM000002,会议室,Conference/meeting,Z2\n",
        encoding="utf-8-sig",
    )
    calls["const_assigns"].clear()
    proj6 = FakeProject(FakeModel([
        FakeBody("RM000001", "会议室", [FakeSurf("external wall", 180.0), FakeSurf("external roof", 180.0), FakeSurf("ground floor", 180.0)]),
        FakeBody("RM000002", "会议室", [FakeSurf("external wall", 0.0), FakeSurf("internal wall", 0.0)]),
    ]))
    fake_iesve6 = types.SimpleNamespace(
        VEBody_type=types.SimpleNamespace(room="room"),
        VEProject=types.SimpleNamespace(get_current_project=lambda: proj6),
        RoomGroups=FakeRoomGroups,
        VECdbDatabase=FakeCdb,
    )
    s_same = iap.apply_params(
        params_csv=str(same_rev_csv), dry_run=False, template_map={},
        wall_constructions={"*": "WALL_ALL"}, iesve_mod=fake_iesve6,
    )
    assert s_same["matched_rooms"] == 2 and s_same["ambiguous_rooms"] == 0, f"Same-rev matching IDs must bind (#13): {s_same}"
    assert s_same["facade_surfaces"] == 2 and len(calls["const_assigns"]) == 2, (
        f"Expected wall applied only to 2 external walls (skipping roof/floor/internal wall) (#13): {s_same}, {calls['const_assigns']}"
    )
    print(f"OK T12: auto iesve_mapping.csv + mock iesve + duplicate/cross-rev guards (#13) verified")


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

    # Regression #18: continuous unit conversion (no 5000 threshold jump) & READ_FAILED != explicit 0!
    assert iel._peak_kw_from_series([4999], unit="kW") == 4999.0
    assert iel._peak_kw_from_series([5000], unit="kW") == 5000.0
    assert iel._peak_kw_from_series([5001], unit="kW") == 5001.0
    assert abs(iel._peak_kw_from_series([5001], unit="W") - 5.001) < 1e-9

    class FailZeroReader:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_room_results(self, rid, *args):
            if rid == "A": raise KeyError("no series")
            if rid == "B": return [0, 0]
            return [10, 0] if rid == "C" else [0, 10]

    proj_18 = types.SimpleNamespace(
        models=[types.SimpleNamespace(get_bodies=lambda selectedOnly=False: [
            FakeBody(k, f"Office {k}", 100.0) for k in "ABCD"
        ])]
    )
    ve_18 = types.SimpleNamespace(
        VEBody_type=types.SimpleNamespace(room="room"),
        VEProject=types.SimpleNamespace(get_current_project=lambda: proj_18),
        ResultsReader=types.SimpleNamespace(open=lambda p: FailZeroReader()),
    )
    res18 = iel.export_loads(str(d / "loads18.aps"), out_dir=str(d), iesve_mod=ve_18)
    assert res18["valid_rooms"] == 3 and len(res18["read_failed_rooms"]) == 1, res18
    rows18 = {r["room_id"]: r for r in csv.DictReader(Path(res18["out_csv"]).open(encoding="utf-8-sig"))}
    assert rows18["A"]["cooling_kw"] == "" and "READ_FAILED" in rows18["A"]["flags"] and "ZERO_COOLING" not in rows18["A"]["flags"], rows18["A"]
    assert float(rows18["B"]["cooling_kw"]) == 0.0 and "ZERO_COOLING" in rows18["B"]["flags"] and "READ_FAILED" not in rows18["B"]["flags"], rows18["B"]

    # Regression #18 follow-up: when ALL rooms fail read, totals must be None (not 0.0); when all explicit 0, totals must be 0.0!
    proj_all_fail = types.SimpleNamespace(models=[types.SimpleNamespace(get_bodies=lambda selectedOnly=False: [FakeBody("A", "Office A", 100.0)])])
    ve_all_fail = types.SimpleNamespace(
        VEBody_type=types.SimpleNamespace(room="room"),
        VEProject=types.SimpleNamespace(get_current_project=lambda: proj_all_fail),
        ResultsReader=types.SimpleNamespace(open=lambda p: FailZeroReader()),
    )
    res_af = iel.export_loads(str(d / "loads18_allfail.aps"), out_dir=str(d), iesve_mod=ve_all_fail)
    assert res_af["valid_cool_rooms"] == 0 and res_af["total_cooling_kw"] is None and res_af["total_heating_kw"] is None, res_af
    proj_all_zero = types.SimpleNamespace(models=[types.SimpleNamespace(get_bodies=lambda selectedOnly=False: [FakeBody("B", "Office B", 100.0)])])
    ve_all_zero = types.SimpleNamespace(
        VEBody_type=types.SimpleNamespace(room="room"),
        VEProject=types.SimpleNamespace(get_current_project=lambda: proj_all_zero),
        ResultsReader=types.SimpleNamespace(open=lambda p: FailZeroReader()),
    )
    res_az = iel.export_loads(str(d / "loads18_allzero.aps"), out_dir=str(d), iesve_mod=ve_all_zero)
    assert res_az["valid_cool_rooms"] == 1 and res_az["total_cooling_kw"] == 0.0 and res_az["total_heating_kw"] == 0.0, res_az
    print(f"OK T13: 3D HTML + checklist + mock iesve_export_loads & #18 read-fail/unit guards verified")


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
    # Unconfirmed drop of a similar file returns NEEDS_CONFIRMATION with 0 carry-over (#14)
    r2_unconf = project_hub.ingest_revision(ws, rev_b, custom_keywords_csv=custom_kw)
    assert r2_unconf["status"] == "NEEDS_CONFIRMATION" and r2_unconf["suggested_project"] == "上海A楼"
    assert r2_unconf["carried_over_rooms"] == 0, f"Unconfirmed drop must not carry over (#14): {r2_unconf}"

    # Confirmed drop archives into 上海A楼, diffs, and safely carries over edits
    r2 = project_hub.ingest_revision(ws, rev_b, confirm_match=True, custom_keywords_csv=custom_kw)
    assert r2["matched_existing"] and r2["project"] == "上海A楼", f"Should match 上海A楼: {r2}"
    assert r2["carried_over_rooms"] >= 2, f"Should carry over manual edits: {r2}"
    counts = r2["diff"]["counts"]
    assert counts.get("ADDED") == 1 and counts.get("REMOVED") == 1 and counts.get("AREA_CHANGED") == 1 and counts.get("UNCHANGED") == 2, counts
    assert Path(r2["diff"]["out_xlsx"]).exists() and Path(r2["diff"]["out_txt"]).exists()
    v2_rows = {r["name"]: r for r in csv.DictReader((Path(r2["version_dir"]) / "rooms.csv").open(encoding="utf-8-sig"))}
    assert v2_rows["会议室"]["people"] == "15", f"Expected carried-over people=15: {v2_rows['会议室']}"

    # Regression #14: same-floor duplicate room names preserve distinct per-ID people/installed_w regardless of row order!
    ws2 = d / "ws_dup"
    a1 = d / "A1.csv"
    a1.write_text(
        "floor,room_id,name,area_m2,people,installed_w\n"
        "F1,R1,会议室,20,4,100\n"
        "F1,R2,会议室,80,16,400\n",
        encoding="utf-8-sig",
    )
    project_hub.ingest_revision(ws2, a1, project_name="ProjA", custom_keywords_csv=custom_kw)
    a2_rev = d / "A2_rev.csv"
    a2_rev.write_text(
        "floor,room_id,name,area_m2\n"
        "F1,R2,会议室,80\n"
        "F1,R1,会议室,20\n",
        encoding="utf-8-sig",
    )
    r_dup = project_hub.ingest_revision(ws2, a2_rev, project_name="ProjA", custom_keywords_csv=custom_kw)
    dup_v2 = {r["room_id"]: r for r in csv.DictReader((Path(r_dup["version_dir"]) / "rooms.csv").open(encoding="utf-8-sig"))}
    assert float(dup_v2["R1"]["people"]) == 4.0 and float(dup_v2["R1"]["installed_w"]) == 100.0, f"R1 corrupted (#14): {dup_v2}"
    assert float(dup_v2["R2"]["people"]) == 16.0 and float(dup_v2["R2"]["installed_w"]) == 400.0, f"R2 corrupted (#14): {dup_v2}"
    # Unconfirmed different building with same generic room names gets 0 carry-over
    other_b = d / "OtherBuilding.csv"
    other_b.write_text("floor,room_id,name,area_m2\nF1,Q1,会议室,12\nF1,Q2,会议室,15\n", encoding="utf-8-sig")
    r_other = project_hub.ingest_revision(ws2, other_b, custom_keywords_csv=custom_kw)
    assert r_other["status"] == "NEEDS_CONFIRMATION" and r_other["carried_over_rooms"] == 0

    # Regression #14 follow-up: DXF export auto RM000001..N numbering shifts when inserting/deleting rooms!
    import cad2ies

    def _export_dxf_rev(tag: str, items: list[tuple[str, float, float, float, float]], edits: dict[str, tuple[int, int]] | None = None) -> Path:
        ddir = d / f"dxf_{tag}"
        ddir.mkdir(parents=True, exist_ok=True)
        doc = ezdxf.new("R2010")
        doc.header["$INSUNITS"] = 4
        doc.layers.add("IES_ROOMS")
        doc.layers.add("TEXT")
        msp = doc.modelspace()
        for nm, x, y, w, h in items:
            _add_rect(msp, x, y, w, h, "IES_ROOMS")
            _add_text(msp, nm, x + w / 2, y + h / 2)
        df = ddir / "floor.dxf"
        doc.saveas(df)
        out_r = ddir / "out"
        assert cad2ies.main([str(df), "--out", str(out_r), "--height", "3.6"]) == 0
        raw = out_r / "floor_rooms.csv"
        if edits:
            rr = list(csv.DictReader(raw.open(encoding="utf-8-sig")))
            for row in rr:
                if row["name"] in edits:
                    row["people"], row["installed_w"] = edits[row["name"]]
            with raw.open("w", encoding="utf-8-sig", newline="") as f:
                w = csv.DictWriter(f, fieldnames=list(rr[0].keys()))
                w.writeheader()
                w.writerows(rr)
        return raw

    base_items = [("会议室", 0, 0, 5000, 4000), ("办公室", 6000, 0, 6000, 4000)]
    # Subcase A: insert 仓库 ABOVE (shifts RM000001->仓库, RM000002->会议室, RM000003->办公室)
    ws_dxf_a = d / "ws_dxf_a"
    raw_a1 = _export_dxf_rev("a1", base_items, edits={"会议室": (4, 100), "办公室": (16, 400)})
    project_hub.ingest_revision(ws_dxf_a, raw_a1, project_name="DXF_A", custom_keywords_csv=custom_kw)
    raw_a2 = _export_dxf_rev("a2", base_items + [("仓库", 0, 6000, 3000, 3000)])
    ra2 = project_hub.ingest_revision(ws_dxf_a, raw_a2, project_name="DXF_A", custom_keywords_csv=custom_kw)
    a2_by_name = {r["name"]: r for r in csv.DictReader((Path(ra2["version_dir"]) / "rooms.csv").open(encoding="utf-8-sig"))}
    assert a2_by_name["仓库"].get("people", "") == "" and a2_by_name["仓库"].get("installed_w", "") == "", f"仓库 must not inherit (#14): {a2_by_name['仓库']}"
    assert a2_by_name["仓库"].get("space_type", "") == "", f"仓库 must not inherit Conference (#14): {a2_by_name['仓库']}"
    assert float(a2_by_name["会议室"]["people"]) == 4.0 and float(a2_by_name["会议室"]["installed_w"]) == 100.0
    assert float(a2_by_name["办公室"]["people"]) == 16.0 and float(a2_by_name["办公室"]["installed_w"]) == 400.0

    # Subcase B: delete first room (会议室) -> remaining RM000001 办公室 must keep 16/400 (not 4/100!)
    ws_dxf_b = d / "ws_dxf_b"
    project_hub.ingest_revision(ws_dxf_b, raw_a1, project_name="DXF_B", custom_keywords_csv=custom_kw)
    raw_b2 = _export_dxf_rev("b2", [("办公室", 6000, 0, 6000, 4000)])
    rb2 = project_hub.ingest_revision(ws_dxf_b, raw_b2, project_name="DXF_B", custom_keywords_csv=custom_kw)
    b2_rows = list(csv.DictReader((Path(rb2["version_dir"]) / "rooms.csv").open(encoding="utf-8-sig")))
    assert len(b2_rows) == 1 and b2_rows[0]["name"] == "办公室"
    assert float(b2_rows[0]["people"]) == 16.0 and float(b2_rows[0]["installed_w"]) == 400.0, f"Delete-first shifted (#14): {b2_rows}"

    # Subcase C: insert a SECOND same-name 会议室 above existing 会议室 (plus shift left origin!)
    ws_dxf_c = d / "ws_dxf_c"
    project_hub.ingest_revision(ws_dxf_c, raw_a1, project_name="DXF_C", custom_keywords_csv=custom_kw)
    raw_c2 = _export_dxf_rev("c2", base_items + [("会议室", -4000, 6000, 3000, 3000)])
    rc2 = project_hub.ingest_revision(ws_dxf_c, raw_c2, project_name="DXF_C", custom_keywords_csv=custom_kw)
    c2_rows = list(csv.DictReader((Path(rc2["version_dir"]) / "rooms.csv").open(encoding="utf-8-sig")))
    c2_confs = sorted([r for r in c2_rows if r["name"] == "会议室"], key=lambda r: float(r["cy_m"]))
    assert len(c2_confs) == 2
    assert float(c2_confs[0]["people"]) == 4.0 and float(c2_confs[0]["installed_w"]) == 100.0, f"Old 会议室 lost edits (#14): {c2_confs}"
    assert c2_confs[1].get("people", "") == "" and c2_confs[1].get("installed_w", "") == "", f"New 会议室 wrongly inherited (#14): {c2_confs}"

    # Regression #14 follow-up: manual literal people (12 or 0) typed into Excel Q column without editing R column!
    import openpyxl
    ws_xl = d / "ws_xlsx_ppl"
    xl_src = d / "xl_rooms.csv"
    xl_src.write_text(
        "floor,room_id,name,area_m2,cx_m,cy_m\n"
        "F1,RM000001,会议室,20,3,4\n"
        "F1,RM000002,储藏间,10,8,4\n"
        "F1,RM000003,办公室,30,14,4\n",
        encoding="utf-8-sig",
    )
    rx1 = project_hub.ingest_revision(ws_xl, xl_src, project_name="XL_P", custom_keywords_csv=custom_kw)
    p1_xlsx = Path(rx1["version_dir"]) / "params.xlsx"
    wb_x = openpyxl.load_workbook(p1_xlsx)
    sh_x = wb_x["Rooms"]
    sh_x["Q2"] = 12   # manual 12 without touching R2
    sh_x["O2"] = 300
    sh_x["Q3"] = 0    # manual 0 without touching R3
    # Q4 left as default formula '=IF(...)'
    wb_x.save(p1_xlsx)
    rx2 = project_hub.ingest_revision(ws_xl, xl_src, project_name="XL_P", custom_keywords_csv=custom_kw)
    xl_v2 = {r["name"]: r for r in csv.DictReader((Path(rx2["version_dir"]) / "rooms.csv").open(encoding="utf-8-sig"))}
    assert float(xl_v2["会议室"]["people"]) == 12.0 and float(xl_v2["会议室"]["installed_w"]) == 300.0, xl_v2["会议室"]
    assert float(xl_v2["储藏间"]["people"]) == 0.0, xl_v2["储藏间"]
    assert xl_v2["办公室"].get("people", "") == "", f"Untouched formula must stay blank (#14): {xl_v2['办公室']}"
    sh_x2 = openpyxl.load_workbook(Path(rx2["version_dir"]) / "params.xlsx", data_only=False)["Rooms"]
    assert float(sh_x2["Q2"].value) == 12.0 and float(sh_x2["Q3"].value) == 0.0 and str(sh_x2["Q4"].value).startswith("=IF(")

    # Regression #16: same filename (floor_rooms.csv) from two different buildings with 0 similarity must NOT merge!
    ws16 = d / "ws_16"
    f_jia = d / "甲楼" / "floor_rooms.csv"
    f_yi = d / "乙楼" / "floor_rooms.csv"
    f_jia.parent.mkdir(parents=True, exist_ok=True)
    f_yi.parent.mkdir(parents=True, exist_ok=True)
    f_jia.write_text("room_id,name,people,area_m2\nA,会议室,16,40\nB,办公室,8,30\n", encoding="utf-8-sig")
    f_yi.write_text("room_id,name,people,area_m2\nA,库房,,10\nB,门厅,,15\n", encoding="utf-8-sig")
    r_jia = project_hub.ingest_revision(ws16, f_jia, custom_keywords_csv=custom_kw)
    r_yi = project_hub.ingest_revision(ws16, f_yi, custom_keywords_csv=custom_kw)
    assert r_jia["status"] == "OK" and r_jia["project"] == "floor"
    assert r_yi["status"] == "NEEDS_CONFIRMATION" and r_yi["carried_over_rooms"] == 0, f"Must not merge same-filename other building (#16): {r_yi}"
    import json as _json
    meta_floor = _json.loads((ws16 / "floor" / "project.json").read_text(encoding="utf-8"))
    assert len(meta_floor["versions"]) == 1, f"甲楼 must stay at v01 (#16): {meta_floor}"

    # Regression #17: two same-name rooms swapping areas (20<->40) must report AREA_CHANGED=2 (+20, -20), NOT UNCHANGED=2!
    d17_old = d / "d17_old.csv"
    d17_new = d / "d17_new.csv"
    d17_old.write_text("floor,room_id,name,area_m2,cx_m,cy_m\nF1,A,会议室,20,5,5\nF1,B,会议室,40,20,5\n", encoding="utf-8-sig")
    d17_new.write_text("floor,room_id,name,area_m2,cx_m,cy_m\nF1,A,会议室,40,5,5\nF1,B,会议室,20,20,5\n", encoding="utf-8-sig")
    diff17 = project_hub.diff_revisions(d17_old, d17_new)
    assert diff17["counts"] == {"AREA_CHANGED": 2}, f"Swapped rooms must be AREA_CHANGED=2 (#17): {diff17}"
    by_id17 = {r["old_room_id"]: r for r in diff17["rows"]}
    assert by_id17["A"]["new_room_id"] == "A" and by_id17["A"]["delta_m2"] == 20.0, by_id17
    assert by_id17["B"]["new_room_id"] == "B" and by_id17["B"]["delta_m2"] == -20.0, by_id17
    print(f"OK T15: confirm guard + diff={counts} + #14/#16/#17 guards verified")


def test_16_baseline_vs_proposed_compare():
    print("\n=== TEST 16: iesve_export_loads.py Baseline vs Proposed + missing/zero guard (#15) ===")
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
    assert res["status"] == "OK" and abs(res["savings_kwh"] - 45000.0) < 0.1 and abs(res["savings_pct"] - 22.5) < 0.1, res
    wb = openpyxl.load_workbook(out_xlsx, data_only=False)
    ws = wb["EndUse_Comparison"]
    assert str(ws["D2"].value) == "=B2-C2"
    assert len(ws._charts) == 1, "Expected embedded BarChart in EndUse_Comparison"

    # Regression #15: missing Lighting row must NOT be treated as 0 kWh (20% fake savings)!
    ba = d / "a.csv"
    ba.write_text("category,kwh\nCooling,80\nLighting,20\n", encoding="utf-8-sig")
    # Case 1: missing Lighting in proposed -> INCOMPLETE, savings_pct=None
    pb_miss = d / "b_miss.csv"
    pb_miss.write_text("category,kwh\nCooling,80\n", encoding="utf-8-sig")
    r_miss = iel.compare_results(ba, pb_miss, d / "rep_miss.xlsx")
    assert r_miss["status"] == "INCOMPLETE" and r_miss["savings_pct"] is None and r_miss["missing_in_proposed"] == ["Lighting"], r_miss
    # Case 2: explicit Lighting=0 -> OK, savings_pct=20.0
    pb_zero = d / "b_zero.csv"
    pb_zero.write_text("category,kwh\nCooling,80\nLighting,0\n", encoding="utf-8-sig")
    r_zero = iel.compare_results(ba, pb_zero, d / "rep_zero.xlsx")
    assert r_zero["status"] == "OK" and abs(r_zero["savings_pct"] - 20.0) < 0.01, r_zero
    # Case 3: explicit Lighting=20 -> OK, savings_pct=0.0
    pb_same = d / "b_same.csv"
    pb_same.write_text("category,kwh\nCooling,80\nLighting,20\n", encoding="utf-8-sig")
    r_same = iel.compare_results(ba, pb_same, d / "rep_same.xlsx")
    assert r_same["status"] == "OK" and abs(r_same["savings_pct"]) < 0.01, r_same
    # Case 4: missing in baseline -> INCOMPLETE
    r_bmiss = iel.compare_results(pb_miss, ba, d / "rep_bmiss.xlsx")
    assert r_bmiss["status"] == "INCOMPLETE" and r_bmiss["missing_in_baseline"] == ["Lighting"], r_bmiss

    # Regression #15 follow-up: APS reading path must distinguish read failure / partial failure from explicit 0!
    from contextlib import nullcontext
    from types import SimpleNamespace as S

    def _make_aps_ve(rooms_list, bldg_fn, room_fn):
        class Reader:
            def __init__(self, path): self.path = path
            def get_results(self, key, *args): return bldg_fn(self.path, key)
            def get_room_results(self, rid, key, *args): return room_fn(self.path, rid, key)
        model = S(get_bodies=lambda **kw: rooms_list)
        return S(
            VEProject=S(get_current_project=lambda: S(models=[model])),
            ResultsReader=S(open=lambda path: nullcontext(Reader(path))),
        )

    # APS Case A: proposed Lighting raises KeyError (and room fallback fails) -> INCOMPLETE, not fake 20%!
    def _bldg_fail_prop_light(path, key):
        if key == "Room units cooling load": return [80]
        if key == "Lighting gain":
            if path.endswith("b.aps"): raise KeyError(key)
            return [20]
        return [0]
    ve_fail = _make_aps_ve([S(id="A")], _bldg_fail_prop_light, lambda p, r, k: (_ for _ in ()).throw(KeyError("unavail")))
    r_aps_fail = iel.compare_results(d / "a.aps", d / "b.aps", d / "rep_aps_fail.xlsx", iesve_mod=ve_fail)
    assert r_aps_fail["status"] == "INCOMPLETE" and r_aps_fail["savings_pct"] is None and "Lighting" in r_aps_fail["missing_in_proposed"], r_aps_fail

    # APS Case B: proposed Lighting explicitly returns [0] -> OK, 20.0% savings!
    def _bldg_zero_prop_light(path, key):
        if key == "Room units cooling load": return [80]
        if key == "Lighting gain": return [0] if path.endswith("b.aps") else [20]
        return [0]
    ve_zero = _make_aps_ve([S(id="A")], _bldg_zero_prop_light, lambda p, r, k: (_ for _ in ()).throw(KeyError("unavail")))
    r_aps_zero = iel.compare_results(d / "a.aps", d / "b.aps", d / "rep_aps_zero.xlsx", iesve_mod=ve_zero)
    assert r_aps_zero["status"] == "OK" and abs(r_aps_zero["savings_pct"] - 20.0) < 0.01 and not r_aps_zero["missing_in_proposed"], r_aps_zero

    # APS Case C: both sides fail Equipment -> explicitly flagged in missing_in_both, INCOMPLETE!
    def _bldg_both_fail_eq(path, key):
        if key == "Equipment gain": raise KeyError(key)
        if key == "Room units cooling load": return [80]
        return [0]
    ve_both = _make_aps_ve([S(id="A")], _bldg_both_fail_eq, lambda p, r, k: (_ for _ in ()).throw(KeyError("unavail")))
    r_aps_both = iel.compare_results(d / "a.aps", d / "b.aps", d / "rep_aps_both.xlsx", iesve_mod=ve_both)
    assert r_aps_both["status"] == "INCOMPLETE" and "Equipment" in r_aps_both["missing_in_both"], r_aps_both

    # APS Case D: partial room failure (room A ok, room B fails on Lighting in proposed) -> INCOMPLETE + partial_in_proposed!
    def _room_partial(path, rid, key):
        if path.endswith("b.aps") and rid == "B":
            raise KeyError("room B failed")
        return [10]
    ve_part = _make_aps_ve(
        [S(id="A"), S(id="B")],
        lambda p, k: [0] if k != "Lighting gain" else (_ for _ in ()).throw(KeyError("no bldg")),
        _room_partial,
    )
    r_aps_part = iel.compare_results(d / "a.aps", d / "b.aps", d / "rep_aps_part.xlsx", iesve_mod=ve_part)
    assert r_aps_part["status"] == "INCOMPLETE" and "Lighting" in r_aps_part["partial_in_proposed"], r_aps_part

    # Regression #15 follow-up CSV edge cases: unrounded values (10.04 vs 9.96), 0 vs 80 baseline, and empty tables!
    ca_r, cb_r = d / "ca_round.csv", d / "cb_round.csv"
    ca_r.write_text("category,kwh\nCooling,10.04\n", encoding="utf-8-sig")
    cb_r.write_text("category,kwh\nCooling,9.96\n", encoding="utf-8-sig")
    res_rnd = iel.compare_results(ca_r, cb_r, d / "rep_round.xlsx")
    assert res_rnd["status"] == "OK" and abs(res_rnd["savings_pct"] - 0.8) < 0.05, res_rnd
    ws_rnd = openpyxl.load_workbook(d / "rep_round.xlsx", data_only=False)["EndUse_Comparison"]
    assert abs(float(ws_rnd["B2"].value) - 10.04) < 1e-9 and abs(float(ws_rnd["C2"].value) - 9.96) < 1e-9, (ws_rnd["B2"].value, ws_rnd["C2"].value)

    ca_z, cb_z = d / "ca_zero.csv", d / "cb_zero.csv"
    ca_z.write_text("category,kwh\nCooling,0\n", encoding="utf-8-sig")
    cb_z.write_text("category,kwh\nCooling,80\n", encoding="utf-8-sig")
    res_z0 = iel.compare_results(ca_z, cb_z, d / "rep_z0.xlsx")
    assert res_z0["status"] == "ZERO_BASELINE" and res_z0["savings_pct"] is None and res_z0["savings_kwh"] == -80.0, res_z0
    ws_z0 = openpyxl.load_workbook(d / "rep_z0.xlsx", data_only=False)["EndUse_Comparison"]
    assert '"N/A"' in str(ws_z0["E2"].value) and '"N/A"' in str(ws_z0["E3"].value), (ws_z0["E2"].value, ws_z0["E3"].value)

    ca_e, cb_e = d / "ca_empty.csv", d / "cb_empty.csv"
    ca_e.write_text("category,kwh\n", encoding="utf-8-sig")
    cb_e.write_text("category,kwh\n", encoding="utf-8-sig")
    res_emp = iel.compare_results(ca_e, cb_e, d / "rep_empty.xlsx")
    assert res_emp["status"] == "EMPTY" and res_emp["savings_pct"] is None, res_emp
    ws_emp = openpyxl.load_workbook(d / "rep_empty.xlsx", data_only=False)["EndUse_Comparison"]
    assert not str(ws_emp["B2"].value or "").startswith("=SUM("), f"Empty table must not create self-ref SUM (#15): {ws_emp['B2'].value}"

    print(f"OK T16: Baseline 200k -> Proposed 155k (22.5%), BarChart & CSV/APS/edge guards (#15) verified")


def test_17_desensitized_error_log():
    print("\n=== TEST 17: error_log.py auto-desensitized crash & daily summary ===")
    sys.path.insert(0, str(HERE))
    import error_log

    d = OUT / "t17"
    rdir = d / "reports"
    d.mkdir(parents=True, exist_ok=True)

    # Case 1: successful run must NOT create any error report
    rc_ok = error_log.run_with_logging("cad2ies", lambda: 0, argv=["secret.dxf"], report_dir=rdir)
    assert rc_ok == 0 and not (rdir / "LATEST_ERROR.txt").exists(), "Success must not emit error report!"

    # Case 2: crash with sensitive client path, spaces in dir name, raw CSV cell content, and project name (#20)!
    secret_args = [
        r"C:\Users\alice\示例项目A 客户云杉\虚构项目北楼\1F_机密平面.dxf",
        "--height", "3.6",
        "--wwr", "S:0.4",
        "--project", "迪索某保密项目A",
        "--out", r"C:\Users\alice\示例项目A 客户云杉\输出",
    ]
    def _boom():
        raise ValueError("could not convert string to float: '虚构杏花楼七层机房'")

    rc_err = error_log.run_with_logging("cad2ies", _boom, argv=secret_args, report_dir=rdir)
    assert rc_err == 1
    latest = rdir / "LATEST_ERROR.txt"
    assert latest.exists()
    txt = latest.read_text(encoding="utf-8")
    for forbidden in ("alice", "示例项目A", "客户云杉", "虚构项目北楼", "1F_机密平面", "迪索某保密项目A", "虚构杏花楼"):
        assert forbidden not in txt, f"Sensitive text leaked into error report (#20): {forbidden!r}\n{txt}"
    assert "--height 3.6" in txt and "--wwr S:0.4" in txt, f"Safe flags should be kept:\n{txt}"
    assert "<INPUT_1.dxf>" in txt and "ErrorType: ValueError" in txt and "Python=" in txt, txt
    assert "Frames:" in txt and len(txt.splitlines()) <= 30, f"Report should be structured & compact:\n{txt}"

    # Case 2b: Real subprocess repro from #20 (iesve_export_loads.py --compare with bad cell & spaced missing path)
    base_csv = d / "base.csv"
    prop_csv = d / "prop.csv"
    base_csv.write_text("category,kwh\nCooling,100\n", encoding="utf-8")
    prop_csv.write_text("category,kwh\nCooling,虚构杏花楼七层机房\n", encoding="utf-8")
    spaced_missing = d / "示例项目A 客户云杉" / "虚构项目北楼" / "能耗表.csv"
    sub_env = dict(os.environ, CAD2IES_ERROR_DIR=str(rdir))
    for target_f in (prop_csv, spaced_missing):
        proc = subprocess.run(
            [sys.executable, str(HERE / "iesve_export_loads.py"), "--compare", str(base_csv), str(target_f), "--out", str(d / "out.xlsx")],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=sub_env,
        )
        assert proc.returncode == 1
        sub_txt = latest.read_text(encoding="utf-8")
        combined_check = sub_txt + "\n" + proc.stdout
        for marker in ("虚构杏花楼", "客户云杉", "虚构项目北楼", "示例项目A", "能耗表"):
            assert marker not in combined_check, f"Marker {marker!r} leaked in report/stdout (#20)!\n{combined_check}"
        assert "ErrorType:" in sub_txt and "Frames:" in sub_txt

    # Case 3: non-zero exit (e.g. overlap exit code 2) also logs without mutating exit code
    rc_nz = error_log.run_with_logging("cad2ies", lambda: 2, argv=[r"D:\Work\客户B.dxf"], report_dir=rdir)
    assert rc_nz == 2
    txt2 = latest.read_text(encoding="utf-8")
    assert "ExitCode: 2" in txt2 and "客户B" not in txt2

    # Case 4: daily summary bundles all reports into one compact file with zero leakage
    sum_path, cnt = error_log.bundle_daily_summary(report_dir=rdir)
    assert cnt == 4 and sum_path.exists()
    sum_txt = sum_path.read_text(encoding="utf-8")
    for marker in ("虚构杏花楼", "客户云杉", "虚构项目北楼", "客户B", "迪索某保密项目A"):
        assert marker not in sum_txt, f"Marker {marker!r} leaked into daily summary (#20)!"
    print(f"OK T17: allowlist-only error reports ({len(txt.splitlines())} lines) + daily summary ({cnt} items, #20) verified")


def test_18_review_labels():
    print("\n=== TEST 18: #21 uncovered / multi-label / multi-box room-name audit & IES_REVIEW layer ===")
    import json
    sys.path.insert(0, str(HERE))
    import cad2ies
    from shapely.geometry import Point, Polygon

    d = OUT / "t18"
    d.mkdir(parents=True, exist_ok=True)

    # 18a: Direct unit check of _audit_room_labels — holes, edge tolerance, UNCOVERED, MULTI_BOX, MULTI_LABEL
    ring_poly = Polygon([(0, 0), (10, 0), (10, 10), (0, 10)], holes=[[(3, 3), (7, 3), (7, 7), (3, 7)]])
    adj_poly = Polygon([(10, 0), (16, 0), (16, 10), (10, 10)])
    rooms = [
        cad2ies.RoomPoly("F1", 1, 0.0, "走道", ["走道"], ring_poly, ring_poly.area),
        cad2ies.RoomPoly("F1", 1, 0.0, "办公区", ["办公区"], adj_poly, adj_poly.area),
    ]
    labels_by_fl = {
        1: [
            ("走道", Point(1.0, 1.0)),         # inside ring_poly
            ("走道", Point(8.5, 8.5)),         # duplicate identical label in same ring_poly -> NOT MULTI_LABEL!
            ("楼梯间", Point(5.0, 5.0)),       # inside hole -> MUST be UNCOVERED (not swallowed by ring_poly!)
            ("门厅", Point(25.0, 5.0)),        # outside all rooms -> UNCOVERED
            ("办公区", Point(13.0, 5.0)),      # inside adj_poly
            ("茶水间", Point(14.0, 8.0)),      # second distinct label in adj_poly -> MULTI_LABEL!
            ("贴边标签", Point(16.02, 5.0)),   # 2 cm outside exterior edge -> covered within 5 cm tolerance!
            ("骑墙标签", Point(10.0, 5.0)),    # on shared boundary between ring_poly & adj_poly -> MULTI_BOX!
        ]
    }
    rev = cad2ies._audit_room_labels(rooms, labels_by_fl, edge_tol_m=0.05)
    by_st = {}
    for item in rev:
        by_st.setdefault(item["status"], []).append(item)
    uncov_labels = {it["label"] for it in by_st.get("UNCOVERED", [])}
    assert uncov_labels == {"楼梯间", "门厅"}, f"Expected hole + outside UNCOVERED (#21), got {by_st}"
    assert any(it["label"] == "骑墙标签" for it in by_st.get("MULTI_BOX", [])), f"Expected MULTI_BOX (#21), got {by_st}"
    ml_items = by_st.get("MULTI_LABEL", [])
    assert len(ml_items) == 1 and "办公区" in ml_items[0]["label"] and "茶水间" in ml_items[0]["label"], f"Expected 1 MULTI_LABEL (#21), got {ml_items}"

    # 18b: End-to-end Mode B -> IES_REVIEW layer written in _edit_rooms.dxf -> re-import ignores IES_REVIEW!
    dxf_b = d / "miss_corridor.dxf"
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    doc.layers.add("WALL")
    doc.layers.add("TEXT")
    msp = doc.modelspace()
    # Closed office (0..5m x 0..4m) + open corridor label at (8m, 2m) with no enclosing box
    _add_rect(msp, 0, 0, 5000, 4000, "WALL")
    _add_text(msp, "办公室", 2500, 2000, "TEXT")
    _add_text(msp, "走道", 8000, 2000, "TEXT")
    doc.saveas(dxf_b)

    out_b = d / "res_b"
    assert cad2ies.main([str(dxf_b), "--mode", "walls", "--height", "3.6", "--out", str(out_b)]) == 0
    mf_b = json.loads((out_b / "run_manifest.json").read_text(encoding="utf-8"))
    assert mf_b["review_labels_count"] == 1 and mf_b.get("review_labels_csv"), mf_b
    rev_rows = list(csv.DictReader((out_b / mf_b["review_labels_csv"]).open(encoding="utf-8-sig")))
    assert len(rev_rows) == 1 and rev_rows[0]["status"] == "UNCOVERED" and rev_rows[0]["label"] == "走道", rev_rows

    # Verify toggleable IES_REVIEW layer exists in _edit_rooms.dxf
    edit_dxf = out_b / "miss_corridor_edit_rooms.dxf"
    edoc = ezdxf.readfile(edit_dxf)
    rev_ents = [e for e in edoc.modelspace() if e.dxf.layer == "IES_REVIEW"]
    assert rev_ents, "Expected toggleable IES_REVIEW markers in _edit_rooms.dxf (#21)"

    # Simulate user adding the missing 走道 box in IES_ROOMS WITHOUT deleting IES_REVIEW -> re-import has 0 review items!
    edoc.modelspace().add_lwpolyline([(5.0, 0.0), (10.0, 0.0), (10.0, 4.0), (5.0, 4.0)], close=True, dxfattribs={"layer": "IES_ROOMS"})
    edoc.saveas(edit_dxf)
    out_fixed = d / "res_fixed"
    assert cad2ies.main([str(edit_dxf), "--mode", "rooms", "--height", "3.6", "--out", str(out_fixed)]) == 0
    mf_f = json.loads((out_fixed / "run_manifest.json").read_text(encoding="utf-8"))
    assert mf_f["review_labels_count"] == 0, f"Expected 0 review items after covering 走道 (and ignoring IES_REVIEW) (#21): {mf_f}"
    fixed_rooms = list(csv.DictReader((out_fixed / "miss_corridor_edit_rooms_rooms.csv").open(encoding="utf-8-sig")))
    assert {r["name"] for r in fixed_rooms} == {"办公室", "走道"}, f"IES_REVIEW text must not leak into room names (#21): {fixed_rooms}"

    # 18c: Multi-floor single DXF (#21 follow-up): layered IES_F1/IES_F2 text, prefixed common-layer text,
    # and same-floor duplicate label alarm!
    dxf_mf = d / "two_layered.dxf"
    doc_mf = ezdxf.new("R2010")
    doc_mf.header["$INSUNITS"] = 6
    m_mf = doc_mf.modelspace()
    for layer, name in [("IES_F1", "会议室"), ("IES_F2", "办公室")]:
        doc_mf.layers.add(layer)
        m_mf.add_lwpolyline([(0, 0), (6, 0), (6, 5), (0, 5)], close=True, dxfattribs={"layer": layer})
        m_mf.add_text(name, height=0.3, dxfattribs={"layer": layer}).set_placement((3, 2))
    doc_mf.saveas(dxf_mf)
    out_mf = d / "res_mf"
    assert cad2ies.main([str(dxf_mf), "--out", str(out_mf), "--height", "3.6,3.6"]) == 0
    mf_res = json.loads((out_mf / "run_manifest.json").read_text(encoding="utf-8"))
    assert mf_res["review_labels_count"] == 0, f"Layered IES_F1/IES_F2 labels must not cross-floor alarm (#21): {mf_res}"

    # Common-layer text with floor prefix ("1F 会议室", "2F 办公室") -> 0 alarms; adding extra F1 label -> 1 MULTI_LABEL
    dxf_pf = d / "two_prefixed.dxf"
    doc_pf = ezdxf.new("R2010")
    doc_pf.header["$INSUNITS"] = 6
    m_pf = doc_pf.modelspace()
    doc_pf.layers.add("TEXT")
    for layer, label in [("IES_F1", "1F 会议室"), ("IES_F2", "2F 办公室")]:
        doc_pf.layers.add(layer)
        m_pf.add_lwpolyline([(0, 0), (6, 0), (6, 5), (0, 5)], close=True, dxfattribs={"layer": layer})
        m_pf.add_text(label, height=0.3, dxfattribs={"layer": "TEXT"}).set_placement((3, 2))
    doc_pf.saveas(dxf_pf)
    out_pf = d / "res_pf"
    assert cad2ies.main([str(dxf_pf), "--out", str(out_pf), "--height", "3.6,3.6"]) == 0
    assert json.loads((out_pf / "run_manifest.json").read_text(encoding="utf-8"))["review_labels_count"] == 0

    m_pf.add_text("1F 茶水间", height=0.3, dxfattribs={"layer": "TEXT"}).set_placement((2, 3))
    doc_pf.saveas(dxf_pf)
    out_pf2 = d / "res_pf2"
    assert cad2ies.main([str(dxf_pf), "--out", str(out_pf2), "--height", "3.6,3.6"]) == 0
    mf_pf2 = json.loads((out_pf2 / "run_manifest.json").read_text(encoding="utf-8"))
    assert mf_pf2["review_labels_count"] == 1
    pf2_rows = list(csv.DictReader((out_pf2 / mf_pf2["review_labels_csv"]).open(encoding="utf-8-sig")))
    assert pf2_rows[0]["floor"] == "F1" and pf2_rows[0]["status"] == "MULTI_LABEL", pf2_rows

    print(f"OK T18: #21 UNCOVERED/MULTI_BOX/MULTI_LABEL + layered/prefixed multi-floor + IES_REVIEW verified")


def test_19_edit_dxf_roundtrip_consistency():
    print("\n=== TEST 19: #23 _edit_rooms.dxf round-trip adjacency/area consistency & rename-only zero drift ===")
    sys.path.insert(0, str(HERE))
    import cad2ies

    d = OUT / "t19"
    d.mkdir(parents=True, exist_ok=True)
    # Two adjacent rooms with non-zero CAD origin offset (1500mm, 800mm) separated by 200mm interior wall
    dxf = d / "two_adj.dxf"
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    doc.layers.add("WALL")
    doc.layers.add("TEXT")
    msp = doc.modelspace()
    _add_rect(msp, 1500, 800, 5000, 4000, "WALL")
    _add_rect(msp, 6700, 800, 5000, 4000, "WALL")
    _add_text(msp, "办公室A", 4000, 2800, "TEXT")
    _add_text(msp, "会议室B", 9200, 2800, "TEXT")
    doc.saveas(dxf)

    out1 = d / "run1"
    assert cad2ies.main([str(dxf), "--mode", "walls", "--height", "3.6", "--out", str(out1)]) == 0
    csv1 = out1 / "two_adj_rooms.csv"
    rows1 = list(csv.DictReader(csv1.open(encoding="utf-8-sig")))
    assert len(rows1) == 2
    assert all(float(r["shared_wall_m2"]) > 10.0 and r["adjacent_room_ids"].strip() for r in rows1), f"Run1 expected paired wall: {rows1}"

    # Unmodified round-trip of _edit_rooms.dxf must match area, ext wall, shared wall, height, adjacencies,
    # AND preserve exact cx_m/cy_m origin offset + RM IDs so project_hub.diff_revisions sees 100% UNCHANGED (#23/#24)!
    import project_hub
    edit_dxf = out1 / "two_adj_edit_rooms.dxf"
    out2 = d / "run2"
    assert cad2ies.main([str(edit_dxf), "--out", str(out2)]) == 0
    csv2 = out2 / "two_adj_edit_rooms_rooms.csv"
    rows2 = list(csv.DictReader(csv2.open(encoding="utf-8-sig")))
    assert len(rows2) == 2
    for r1, r2 in zip(rows1, rows2):
        assert r1["room_id"] == r2["room_id"], f"Room ID drifted on round-trip (#24): {r1} vs {r2}"
        assert r1["name"] == r2["name"]
        assert abs(float(r1["cx_m"]) - float(r2["cx_m"])) < 0.005, f"cx_m drifted (#24): {r1} vs {r2}"
        assert abs(float(r1["cy_m"]) - float(r2["cy_m"])) < 0.005, f"cy_m drifted (#24): {r1} vs {r2}"
        assert abs(float(r1["area_m2"]) - float(r2["area_m2"])) < 0.02, (r1, r2)
        assert abs(float(r1["height_m"]) - float(r2["height_m"])) < 0.01, (r1, r2)
        assert abs(float(r1["exterior_wall_m2"]) - float(r2["exterior_wall_m2"])) < 0.05, (r1, r2)
        assert abs(float(r1["shared_wall_m2"]) - float(r2["shared_wall_m2"])) < 0.05, (r1, r2)
        assert r1["adjacent_room_ids"] == r2["adjacent_room_ids"], (r1, r2)
    diff_rt = project_hub.diff_revisions(csv1, csv2)
    assert diff_rt["counts"] == {"UNCHANGED": 2}, f"Round-trip diff must be 100% UNCHANGED (#24): {diff_rt}"

    # Rename-only test: changing a room label must produce ZERO geometry/ID drift on all rooms!
    edoc = ezdxf.readfile(edit_dxf)
    for e in edoc.modelspace():
        if e.dxftype() == "TEXT" and e.dxf.text == "会议室B":
            e.dxf.text = "大会议室B"
    rename_dxf = d / "two_adj_renamed_edit_rooms.dxf"
    edoc.saveas(rename_dxf)
    out3 = d / "run3"
    assert cad2ies.main([str(rename_dxf), "--out", str(out3)]) == 0
    rows3 = list(csv.DictReader((out3 / "two_adj_renamed_edit_rooms_rooms.csv").open(encoding="utf-8-sig")))
    assert [r["name"] for r in rows3] == ["办公室A", "大会议室B"]
    assert [r["room_id"] for r in rows3] == [r["room_id"] for r in rows1], f"Rename changed RM IDs (#24): {rows3}"
    for r1, r3 in zip(rows1, rows3):
        assert abs(float(r1["area_m2"]) - float(r3["area_m2"])) < 0.02, (r1, r3)
        assert abs(float(r1["exterior_wall_m2"]) - float(r3["exterior_wall_m2"])) < 0.05, (r1, r3)
        assert abs(float(r1["shared_wall_m2"]) - float(r3["shared_wall_m2"])) < 0.05, (r1, r3)

    # Copy-paste duplicate XDATA ID guard (#25): copying a frame UP (+6m) or DOWN (-6m),
    # including with the SAME room name, must keep original rooms' RM IDs intact and assign
    # a brand-new ID to the copy (never letting the copy steal RM000001!).
    before_ids = {r["name"]: r["room_id"] for r in rows1}
    before_pos_id = {(r["name"], r["cx_m"], r["cy_m"]): r["room_id"] for r in rows1}
    for tag, dy, copy_name in [("up", 6.0, "复制间"), ("down", -6.0, "复制间"), ("up_same_name", 6.0, "办公室A")]:
        edoc_cp = ezdxf.readfile(edit_dxf)
        first_frame = next(e for e in edoc_cp.modelspace() if e.dxf.layer == "IES_ROOMS" and e.dxftype() == "LWPOLYLINE")
        pts_shifted = [(x, y + dy) for x, y in first_frame.get_points("xy")]
        dup_frame = edoc_cp.modelspace().add_lwpolyline(pts_shifted, close=True, dxfattribs={"layer": "IES_ROOMS"})
        dup_frame.set_xdata("CAD2IES", list(first_frame.get_xdata("CAD2IES")))
        cy_lbl = (min(y for _, y in pts_shifted) + max(y for _, y in pts_shifted)) / 2.0
        cx_lbl = (min(x for x, _ in pts_shifted) + max(x for x, _ in pts_shifted)) / 2.0
        edoc_cp.modelspace().add_text(copy_name, height=0.25, dxfattribs={"layer": "03_ROOM_NAMES"}).set_placement((cx_lbl, cy_lbl))
        cp_dxf = d / f"two_adj_copied_{tag}_edit_rooms.dxf"
        edoc_cp.saveas(cp_dxf)
        out_cp = d / f"run_cp_{tag}"
        assert cad2ies.main([str(cp_dxf), "--out", str(out_cp)]) == 0
        rows_cp = list(csv.DictReader((out_cp / f"two_adj_copied_{tag}_edit_rooms_rooms.csv").open(encoding="utf-8-sig")))
        assert len(rows_cp) == 3 and len({r["room_id"] for r in rows_cp}) == 3, f"ID collision ({tag}, #25): {rows_cp}"
        # Verify by original position (works even when copy has the exact same room name!)
        after_pos_id = {(r["name"], r["cx_m"], r["cy_m"]): r["room_id"] for r in rows_cp}
        for key, orig_rid in before_pos_id.items():
            assert after_pos_id.get(key) == orig_rid, f"Original room {key} lost ID {orig_rid} on copy {tag} (#25): {rows_cp}"
        new_rooms = [r for r in rows_cp if (r["name"], r["cx_m"], r["cy_m"]) not in before_pos_id]
        assert len(new_rooms) == 1 and new_rooms[0]["room_id"] not in set(before_ids.values()), (
            f"Copied room stole an original RM ID ({tag}, #25): {new_rooms}"
        )

    # Human-added boundary test: a newly drawn room with an intentional 180mm gap must NOT be auto-shifted!
    edoc2 = ezdxf.readfile(edit_dxf)
    edoc2.modelspace().add_lwpolyline([(10.38, 0.0), (13.38, 0.0), (13.38, 4.0), (10.38, 4.0)], close=True, dxfattribs={"layer": "IES_ROOMS"})
    edoc2.modelspace().add_text("手画仓库", height=0.25, dxfattribs={"layer": "03_ROOM_NAMES"}).set_placement((11.8, 2.0))
    manual_dxf = d / "two_adj_manual_edit_rooms.dxf"
    edoc2.saveas(manual_dxf)
    out4 = d / "run4"
    assert cad2ies.main([str(manual_dxf), "--out", str(out4)]) == 0
    rows4 = {r["name"]: r for r in csv.DictReader((out4 / "two_adj_manual_edit_rooms_rooms.csv").open(encoding="utf-8-sig"))}
    # Human-drawn 3m x 4m = 12.0 m2 room must stay 12.0 m2 (NOT expanded to 12.36 m2 by secondary snap!)
    assert abs(float(rows4["手画仓库"]["area_m2"]) - 12.0) < 0.05, f"Human-drawn frame was unexpectedly snapped (#23): {rows4['手画仓库']}"
    # Meanwhile the two untouched auto rooms STILL keep their paired interior partition wall!
    assert float(rows4["办公室A"]["shared_wall_m2"]) > 10.0 and float(rows4["会议室B"]["shared_wall_m2"]) > 10.0, rows4
    print("OK T19: #23/#24 _edit_rooms.dxf round-trip parity, origin/ID preservation, copy-guard & manual-frame preservation verified")


def test_20_review_workbench():
    print("\n=== TEST 20: #22 Milestone 1 review_workbench.py (click-to-fill, bridge, confirm, re-export, undo) ===")
    import json
    import urllib.request
    sys.path.insert(0, str(HERE))
    import cad2ies
    import review_workbench as rw

    d = OUT / "t20"
    d.mkdir(parents=True, exist_ok=True)
    # Build a synthetic floor with 1 closed office + 1 corridor with a 1.6m doorway opening to outside
    dxf = d / "plan3f.dxf"
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    doc.layers.add("WALL")
    doc.layers.add("TEXT")
    msp = doc.modelspace()
    # Closed office (0..5m x 0..4m)
    _add_rect(msp, 0, 0, 5000, 4000, "WALL")
    _add_text(msp, "办公室", 2500, 2000, "TEXT")
    # Adjacent corridor (5.2..12m x 0..4m) with an open 1.6m doorway on the right wall (y: 1.2..2.8m)
    msp.add_lwpolyline([(5200, 0), (12000, 0), (12000, 1200)], dxfattribs={"layer": "WALL"})
    msp.add_lwpolyline([(12000, 2800), (12000, 4000), (5200, 4000), (5200, 0)], dxfattribs={"layer": "WALL"})
    _add_text(msp, "走道", 8500, 2000, "TEXT")
    doc.saveas(dxf)

    out_init = d / "init"
    assert cad2ies.main([str(dxf), "--mode", "walls", "--height", "3.6", "--out", str(out_init)]) == 0
    edit_dxf = out_init / "plan3f_edit_rooms.dxf"
    src_mtime_before = edit_dxf.stat().st_mtime_ns
    src_bytes_before = edit_dxf.read_bytes()

    wb_out = d / "wb_out"
    sess = rw.WorkbenchSession(edit_dxf, out_dir=wb_out)
    assert len(sess.rooms) == 1 and len(sess.review_items) == 1 and sess.review_items[0]["label"] == "走道", sess.review_items

    # 1. Click inside existing room -> INSIDE_EXISTING, no state change
    r_in = sess.propose_room(2.5, 2.0)
    assert r_in["status"] == "INSIDE_EXISTING" and len(sess.rooms) == 1

    # 2. Click inside 走道 -> auto-seals the 1.6m doorway and returns ~27 m2 candidate WITHOUT mutating rooms
    cand = sess.propose_room(8.5, 2.0)
    assert cand["status"] == "OK" and cand["suggested_name"] == "走道" and cand["area_m2"] > 20.0, cand
    assert cand["temp_seal_count"] >= 1 and not cand["overlaps"], cand
    assert len(sess.rooms) == 1, "Proposal/cancel must never mutate confirmed rooms!"

    # 3. Overlapping polygon must be rejected by confirm_candidate
    bad_ov = sess.confirm_candidate([(0, 0), (5, 0), (5, 4), (0, 4)], name="重叠框", run_export=False)
    assert bad_ov["status"] == "OVERLAP_CONFLICT" and len(sess.rooms) == 1

    # 4. Confirm candidate -> saves new DXF copy, re-exports GEM/CSV/Excel, review_items drops 1 -> 0!
    c_res = sess.confirm_candidate(cand["polygon"], holes=cand["holes"], name="走道", run_export=True)
    assert c_res["status"] == "OK" and c_res["export"]["exported"] and len(sess.rooms) == 2, c_res
    assert len(sess.review_items) == 0, f"走道 should now be covered: {sess.review_items}"
    exp_dir = Path(c_res["export"]["export_dir"])
    gem_files = list(exp_dir.glob("*.gem"))
    assert gem_files and len(model_from_ies(str(gem_files[0])).rooms) == 2
    # Source edit DXF must remain 100% untouched!
    assert edit_dxf.read_bytes() == src_bytes_before and edit_dxf.stat().st_mtime_ns == src_mtime_before

    # 5. Undo -> restores 1 room, brings 走道 back into review_items, and re-exports 1-room GEM!
    u_res = sess.undo(run_export=True)
    assert u_res["status"] == "OK" and len(sess.rooms) == 1 and len(sess.review_items) == 1, u_res
    assert sess.review_items[0]["label"] == "走道"

    # 6. Manual closing bridge line + HTTP local server smoke-check
    b_res = sess.add_bridge(12.0, 1.2, 12.0, 2.8)
    assert b_res["status"] == "OK"
    cand2 = sess.propose_room(8.5, 2.0, close_mm=150)
    assert cand2["status"] == "OK" and cand2["area_m2"] > 20.0, cand2

    srv = rw.create_server(sess, port=0)
    port = srv.server_address[1]
    import threading
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=5) as resp:
            st = json.loads(resp.read().decode("utf-8"))
        assert st["floor"] == "3F" and len(st["review_items"]) == 1 and len(st["extra_bridges"]) == 1
    finally:
        srv.shutdown()
        srv.server_close()

    print(f"OK T20: #22 review_workbench click-to-fill ({cand['area_m2']} m2), bridge, re-export, undo & local HTTP verified")


def test_21_workbench_non_overwriting_sessions():
    print("\n=== TEST 21: #26 non-overwriting sessions, concurrent rev_NNN, source-hash & failed-export guard ===")
    import threading
    sys.path.insert(0, str(HERE))
    import cad2ies
    import review_workbench as rw

    d = OUT / "t21"
    d.mkdir(parents=True, exist_ok=True)
    dxf = d / "floor3f.dxf"
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    doc.layers.add("WALL")
    doc.layers.add("TEXT")
    msp = doc.modelspace()
    _add_rect(msp, 0, 0, 5000, 4000, "WALL")
    _add_rect(msp, 5200, 0, 5000, 4000, "WALL")
    _add_text(msp, "办公室A", 2500, 2000, "TEXT")
    _add_text(msp, "会议室B", 7700, 2000, "TEXT")
    doc.saveas(dxf)

    out_init = d / "init"
    assert cad2ies.main([str(dxf), "--mode", "walls", "--height", "3.6", "--out", str(out_init)]) == 0
    edit_dxf = out_init / "floor3f_edit_rooms.dxf"
    wb_dir = d / "wb"

    # Session 1 opens source DXF -> deletes room 0 -> saves rev_001 (1 room)
    s1 = rw.WorkbenchSession(edit_dxf, out_dir=wb_dir)
    assert s1.session_mode == "fresh_from_source"
    r1 = s1.delete_room(0, run_export=True)
    assert r1["status"] == "OK" and r1["export"]["version"] == "rev_001"
    rev1_dxf = Path(r1["export"]["edit_dxf"])
    rev1_bytes = rev1_dxf.read_bytes()
    assert len(s1.rooms) == 1

    # Session 2 re-opens the SAME source DXF -> must detect new_branch_from_source and save rev_002 WITHOUT overwriting rev_001!
    s2 = rw.WorkbenchSession(edit_dxf, out_dir=wb_dir)
    assert s2.session_mode == "new_branch_from_source" and len(s2.existing_revisions) == 1
    assert len(s2.rooms) == 2
    r2 = s2.delete_room(1, run_export=True)
    assert r2["status"] == "OK" and r2["export"]["version"] == "rev_002"
    rev2_dxf = Path(r2["export"]["edit_dxf"])
    assert rev1_dxf.exists() and rev1_dxf.read_bytes() == rev1_bytes, "rev_001 was overwritten by Session 2 (#26)!"
    assert rev2_dxf.exists() and rev2_dxf != rev1_dxf

    # Session 3 continues from rev_001 -> must detect continue_revision and save rev_003 inside SAME wb_dir!
    s3 = rw.WorkbenchSession(rev1_dxf)
    assert s3.session_mode == "continue_revision" and s3.out_dir == wb_dir.resolve()
    assert len(s3.rooms) == 1

    # Concurrent sessions opening the same source DXF must claim distinct rev_NNN directories!
    sc_a = rw.WorkbenchSession(edit_dxf, out_dir=wb_dir)
    sc_b = rw.WorkbenchSession(edit_dxf, out_dir=wb_dir)
    res_conc = {}
    def _worker(tag, sess):
        res_conc[tag] = sess.set_boundary_verified(0, True, run_export=False)
    ta = threading.Thread(target=_worker, args=("a", sc_a))
    tb = threading.Thread(target=_worker, args=("b", sc_b))
    ta.start(); tb.start(); ta.join(); tb.join()
    va, vb = res_conc["a"]["export"]["version"], res_conc["b"]["export"]["version"]
    assert va != vb and Path(res_conc["a"]["export"]["edit_dxf"]).exists() and Path(res_conc["b"]["export"]["edit_dxf"]).exists(), (va, vb)

    # Replacing source DXF at the same path with new content must NOT reuse stale cached _sources copy!
    old_hash = s2.src_sha256
    edoc = ezdxf.readfile(edit_dxf)
    edoc.modelspace().add_text("新增备注室", height=0.25, dxfattribs={"layer": "03_ROOM_NAMES"}).set_placement((15.0, 2.0))
    edoc.saveas(edit_dxf)
    s_new = rw.WorkbenchSession(edit_dxf, out_dir=wb_dir)
    assert s_new.src_sha256 != old_hash and s_new.base_copy_dxf != s2.base_copy_dxf
    assert any(it["label"] == "新增备注室" for it in s_new.review_items)

    # Failed export must roll back in-memory mutation and keep prior published version intact!
    prev_saved = s_new.last_saved_dxf
    orig_main = cad2ies.main
    try:
        cad2ies.main = lambda argv=None: 2
        fail_res = s_new.delete_room(0, run_export=True)
        assert fail_res["status"] == "EXPORT_FAILED" and len(s_new.rooms) == 2 and s_new.last_saved_dxf == prev_saved
    finally:
        cad2ies.main = orig_main
    print(f"OK T21: #26 non-overwriting rev_001/rev_002, concurrent {va}/{vb}, source-hash & export-failure rollback verified")


def test_22_workbench_multi_candidate_and_boundary_review():
    print("\n=== TEST 22: #28 multi-candidate diff, local refinement, wall-guard & boundary_verified persistence ===")
    import zipfile
    sys.path.insert(0, str(HERE))
    import cad2ies
    import review_workbench as rw

    zip_path = HERE / "examples" / "shanghai-dajing" / "dajing-2f-6f.zip"
    assert zip_path.exists(), f"Missing sample zip: {zip_path}"
    d = OUT / "t22"
    d.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(d / "raw")
    dxf_3f = next(p for p in (d / "raw").rglob("*3F*.dxf") if "clean" in p.name.lower() or "底图" in str(p))
    out_init = d / "init_3f"
    assert cad2ies.main([str(dxf_3f), "--mode", "walls", "--height", "3.6", "--out", str(out_init)]) == 0
    edit_3f = next(out_init.glob("*_edit_rooms.dxf"))

    sess = rw.WorkbenchSession(edit_3f, out_dir=d / "wb_3f")
    assert sess.floor_label == "3F" and len(sess.rooms) == 27

    # 1. Auto multi-candidate at 3F 走道 (15.20, 20.96) must return BOTH 600mm (~169 m2) and 1000mm (~79.5 m2) with divergence warning!
    prop = sess.propose_room(15.20, 20.96)
    assert prop["status"] == "OK" and prop["candidate_count"] >= 2 and prop["has_divergence"], prop
    radii_found = {c["close_mm_used"]: c for c in prop["candidates"]}
    assert 600 in radii_found and 1000 in radii_found, radii_found.keys()
    c600, c1000 = radii_found[600], radii_found[1000]
    assert c600["area_m2"] > 150.0 and len(c600["covered_labels"]) >= 2, c600
    assert 70.0 < c1000["area_m2"] < 90.0 and c1000["covered_labels"] == ["走道"], c1000
    assert prop["common_polygons"] and c600["unique_polygons"], "Expected shared core + unique diff polygons (#28)"
    assert any("差异" in w or "分叉" in w for w in c1000["warnings"]), c1000["warnings"]

    # 2. Confirm half-corridor WITHOUT boundary_verified=True -> label covered (7->6), BUT stays in boundary_review_items & batch_eligible=False!
    conf = sess.confirm_candidate(
        c1000["polygon"],
        holes=c1000["holes"],
        name="走道",
        run_export=True,
        boundary_verified=False,
        review_reasons=c1000["warnings"],
    )
    assert conf["status"] == "OK" and not conf["boundary_verified"] and not conf["batch_eligible"], conf
    st = sess.get_state()
    assert len(st["review_items"]) == 6 and all(it["floor"] == "3F" for it in st["review_items"])
    assert len(st["boundary_review_items"]) == 1 and st["boundary_review_items"][0]["label"] == "走道"
    assert not st["boundary_review_items"][0]["batch_eligible"]
    assert st["exported_total_area_m2"] is not None and st["exported_total_area_m2"] > st["edit_total_area_m2"]

    # 3. Re-open saved rev_001 -> boundary_verified=False MUST persist; then mark verified -> human verified persists
    #    while objective_risks (divergence / zero-adjacency) STAY attached so half-corridor is NOT auto-batch-eligible (#28)!
    rev1_dxf = Path(conf["export"]["edit_dxf"])
    sess_reopen = rw.WorkbenchSession(rev1_dxf)
    st_re = sess_reopen.get_state()
    assert len(st_re["boundary_review_items"]) == 1 and st_re["boundary_review_items"][0]["label"] == "走道"
    corr_idx = st_re["boundary_review_items"][0]["room_index"]
    vres = sess_reopen.set_boundary_verified(corr_idx, True, run_export=False)
    assert vres["status"] == "OK" and vres["boundary_verified"] and not vres["batch_eligible"] and vres["objective_risks"], vres
    rev2_dxf = Path(vres["export"]["edit_dxf"])
    sess_reopen2 = rw.WorkbenchSession(rev2_dxf)
    bvi2 = sess_reopen2.get_state()["boundary_review_items"]
    assert len(bvi2) == 1 and bvi2[0]["status"] == "VERIFIED_WITH_RISKS" and bvi2[0]["boundary_verified"] and not bvi2[0]["batch_eligible"], bvi2

    # 4. If corridor contour is altered externally, BV:<sig> mismatches -> automatically resets to unverified!
    edoc = ezdxf.readfile(rev2_dxf)
    for e in edoc.modelspace():
        if e.dxf.layer == "IES_ROOMS" and e.has_xdata("CAD2IES"):
            vals = [v for c, v in e.get_xdata("CAD2IES") if c == 1000]
            if any(v.startswith("BV:") for v in vals) and not any(v.startswith("AUTO:") for v in vals):
                pts = list(e.get_points("xy"))
                pts[0] = (pts[0][0] + 0.35, pts[0][1])
                e.set_points(pts)
                break
    tampered = d / "tampered_3f_edit_rooms.dxf"
    edoc.saveas(tampered)
    sess_tamp = rw.WorkbenchSession(tampered, out_dir=d / "wb_tamp")
    assert len(sess_tamp.get_state()["boundary_review_items"]) == 1, "Edited contour must reset boundary_verified (#28)!"

    # 5. Wall-crossing guard on append_segment: trying to merge across a real wall into an existing room MUST fail!
    bad_append = sess.append_segment(c1000["polygon"], c1000["holes"], 12.0, 20.0)
    assert bad_append["status"] != "OK", f"append_segment should never merge into/across existing rooms: {bad_append}"

    # 6. Undo on original session restores 27 rooms, 7 uncovered, 0 boundary_review_items & original CSV parity!
    u = sess.undo(run_export=True)
    assert u["status"] == "OK" and len(sess.rooms) == 27 and len(sess.review_items) == 7
    assert len(sess.get_state()["boundary_review_items"]) == 0
    print(f"OK T22: #28 multi-candidate ({c1000['area_m2']} vs {c600['area_m2']} m2), boundary_verified persistence & tamper reset verified")


def test_23_multifloor_cross_floor_batch_sync():
    print("\n=== TEST 23: #22 M2 cross-floor batch sync (2-3F vs 4-6F grouping, 0 mis-sync, batch undo, shifted alignment) ===")
    import json
    import threading
    import urllib.request
    import zipfile
    from shapely.affinity import translate
    sys.path.insert(0, str(HERE))
    import cad2ies
    import project_hub
    import review_workbench as rw

    zip_path = HERE / "examples" / "shanghai-dajing" / "dajing-2f-6f.zip"
    assert zip_path.exists(), f"Missing sample zip: {zip_path}"
    d = OUT / "t23"
    d.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(d / "raw")

    edit_dxfs = []
    ref_dxfs = {}
    src_bytes_map = {}
    init_csv_map = {}
    for fl in ("2F", "3F", "4F", "5F", "6F"):
        raw_dxf = next(p for p in (d / "raw").rglob(f"*{fl}*.dxf") if "clean" in p.name.lower() or "底图" in str(p))
        out_f = d / f"init_{fl}"
        assert cad2ies.main([str(raw_dxf), "--mode", "walls", "--height", "3.6", "--out", str(out_f)]) == 0
        ed = next(out_f.glob("*_edit_rooms.dxf"))
        edit_dxfs.append(ed)
        src_bytes_map[fl] = ed.read_bytes()
        init_csv_map[fl] = next(out_f.glob("*_rooms.csv"))
        ref_dxfs[fl] = next(p for p in (d / "raw").rglob(f"*{fl}_edit_rooms.dxf") if "修改后" in str(p))

    mwb = rw.MultiFloorWorkbench(edit_dxfs, out_dir=d / "wb_multi")
    assert mwb.floor_order == ["2F", "3F", "4F", "5F", "6F"]

    def _aligned_ref_poly(fl, name_sub):
        s = mwb.sessions[fl]
        rs = rw.WorkbenchSession(ref_dxfs[fl], out_dir=d / f"_ref_tmp_{fl}")
        rm = next(r for r in rs.rooms if name_sub in r.name)
        sl, rl = {}, {}
        for t, p in s.labels: sl.setdefault(t, []).append(p)
        for t, p in rs.labels: rl.setdefault(t, []).append(p)
        dxs = sorted(sl[t][0].x - rl[t][0].x for t in sl if len(sl[t]) == 1 and len(rl.get(t, [])) == 1)
        dys = sorted(sl[t][0].y - rl[t][0].y for t in sl if len(sl[t]) == 1 and len(rl.get(t, [])) == 1)
        return translate(rm.polygon, xoff=dxs[len(dxs) // 2], yoff=dys[len(dys) // 2])

    # 1. Unverified room MUST be blocked from cross-floor batch sync (#28 + #22 M2)!
    p_3f_corr = _aligned_ref_poly("3F", "走道")
    c_unv = mwb.sessions["3F"].confirm_candidate(
        list(p_3f_corr.exterior.coords)[:-1],
        holes=[list(r.coords)[:-1] for r in p_3f_corr.interiors],
        name="走道",
        run_export=False,
        boundary_verified=False,
    )
    assert c_unv["status"] == "OK"
    idx_3f_corr = len(mwb.sessions["3F"].rooms) - 1
    blocked = mwb.preview_cross_floor_sync("3F", idx_3f_corr)
    assert blocked["status"] == "NOT_BATCH_ELIGIBLE", blocked

    # 2. Mark 3F corridor boundary verified -> preview MUST match ONLY 2F, skipping 4F/5F/6F (0 mis-sync)!
    assert mwb.sessions["3F"].set_boundary_verified(idx_3f_corr, True, run_export=False)["status"] == "OK"
    prev_3f = mwb.preview_cross_floor_sync("3F", idx_3f_corr)
    assert prev_3f["status"] == "OK", prev_3f
    assert prev_3f["eligible_floors"] == ["2F"], f"3F corridor (156.7m2) must match ONLY 2F: {prev_3f['eligible_floors']}"
    assert prev_3f["skipped_floors"] == ["4F", "5F", "6F"], prev_3f["skipped_floors"]

    # 3. 4F corridor (144.7m2) MUST match ONLY 5F & 6F, skipping 2F & 3F!
    p_4f_corr = _aligned_ref_poly("4F", "走道")
    assert mwb.sessions["4F"].confirm_candidate(
        list(p_4f_corr.exterior.coords)[:-1],
        holes=[list(r.coords)[:-1] for r in p_4f_corr.interiors],
        name="走道",
        run_export=False,
        boundary_verified=True,
    )["status"] == "OK"
    idx_4f_corr = len(mwb.sessions["4F"].rooms) - 1
    prev_4f = mwb.preview_cross_floor_sync("4F", idx_4f_corr)
    assert prev_4f["eligible_floors"] == ["5F", "6F"], f"4F corridor (144.7m2) must match ONLY 5F/6F: {prev_4f}"
    assert prev_4f["skipped_floors"] == ["2F", "3F"], prev_4f["skipped_floors"]

    # 4. Single-floor special rooms (2F 住校生自习室 & 4F 宿管) MUST skip ALL other floors (0 mis-sync)!
    p_2f_study = _aligned_ref_poly("2F", "住校生自习室")
    assert mwb.sessions["2F"].confirm_candidate(
        list(p_2f_study.exterior.coords)[:-1], name="住校生自习室", run_export=False, boundary_verified=True
    )["status"] == "OK"
    prev_2f_sp = mwb.preview_cross_floor_sync("2F", len(mwb.sessions["2F"].rooms) - 1)
    assert prev_2f_sp["eligible_floors"] == [], f"2F 住校生自习室 must not match other floors: {prev_2f_sp}"

    p_4f_mgr = _aligned_ref_poly("4F", "宿管")
    assert mwb.sessions["4F"].confirm_candidate(
        list(p_4f_mgr.exterior.coords)[:-1], name="宿管", run_export=False, boundary_verified=True
    )["status"] == "OK"
    prev_4f_sp = mwb.preview_cross_floor_sync("4F", len(mwb.sessions["4F"].rooms) - 1)
    assert prev_4f_sp["eligible_floors"] == [], f"4F 宿管 must not match other floors: {prev_4f_sp}"

    # 5. Batch apply 4F corridor to 5F & 6F (with full export) -> verify 5F/6F updated, 2F/3F untouched, RM IDs preserved!
    v2_before, v3_before = mwb.sessions["2F"].version, mwb.sessions["3F"].version
    b_res = mwb.apply_cross_floor_sync("4F", idx_4f_corr, ["5F", "6F"], run_export=True)
    assert b_res["status"] == "OK" and b_res["applied_floors"] == ["5F", "6F"], b_res
    assert mwb.sessions["2F"].version == v2_before and mwb.sessions["3F"].version == v3_before
    for fl in ("5F", "6F"):
        assert len(mwb.sessions[fl].rooms) == 28 and len(mwb.sessions[fl].review_items) == 6
        exp_csv = next(Path(mwb.sessions[fl].last_export["export_dir"]).glob("*_rooms.csv"))
        diff = project_hub.diff_revisions(init_csv_map[fl], exp_csv)
        assert diff["counts"].get("UNCHANGED") == 27 and diff["counts"].get("ADDED") == 1, f"{fl} diff drifted: {diff}"

    # 6. One-click Batch Undo -> restores BOTH 5F & 6F cleanly to 27 rooms, 7 review items & 100% UNCHANGED!
    u_res = mwb.undo_batch(run_export=True)
    assert u_res["status"] == "OK" and u_res["restored_floors"] == ["5F", "6F"], u_res
    for fl in ("5F", "6F"):
        assert len(mwb.sessions[fl].rooms) == 27 and len(mwb.sessions[fl].review_items) == 7
        exp_csv = next(Path(mwb.sessions[fl].last_export["export_dir"]).glob("*_rooms.csv"))
        diff = project_hub.diff_revisions(init_csv_map[fl], exp_csv)
        assert diff["counts"] == {"UNCHANGED": 27}, f"{fl} undo did not restore parity: {diff}"

    # 6b. #29 regression: interleaved single-floor edit after batch sync MUST reject undo_batch (never undo user's edit!)
    b_res2 = mwb.apply_cross_floor_sync("4F", idx_4f_corr, ["5F", "6F"], run_export=True)
    assert b_res2["status"] == "OK" and len(mwb.sessions["5F"].rooms) == 28 and len(mwb.sessions["6F"].rooms) == 28
    bath_idx = next(i for i, r in enumerate(mwb.sessions["5F"].rooms) if "卫生间" in r.name)
    assert mwb.sessions["5F"].delete_room(bath_idx, run_export=True)["status"] == "OK"
    assert len(mwb.sessions["5F"].rooms) == 27
    v5_before, v6_before, bh_before = mwb.sessions["5F"].version, mwb.sessions["6F"].version, len(mwb.batch_history)
    bad_u1 = mwb.undo_batch(run_export=True)
    assert bad_u1["status"] == "BATCH_UNDO_CONFLICT" and any(c["floor"] == "5F" for c in bad_u1["conflict_floors"]), bad_u1
    assert len(mwb.sessions["5F"].rooms) == 27 and len(mwb.sessions["6F"].rooms) == 28
    assert mwb.sessions["5F"].version == v5_before and mwb.sessions["6F"].version == v6_before and len(mwb.batch_history) == bh_before

    # 6c. #29 regression: individual floor undo -> still rejected; AND re-edit to SAME history depth -> STILL rejected by op_id!
    assert mwb.sessions["5F"].undo(run_export=False)["status"] == "OK"  # undoes bathroom delete -> back to batch op
    assert mwb.sessions["5F"].undo(run_export=False)["status"] == "OK"  # individually undoes batch op on 5F!
    bad_u2 = mwb.undo_batch(run_export=False)
    assert bad_u2["status"] == "BATCH_UNDO_CONFLICT" and any(c["floor"] == "5F" for c in bad_u2["conflict_floors"]), bad_u2
    # Now do a different single-floor op on 5F so history depth matches post-batch depth, but op_id differs!
    assert mwb.sessions["5F"].delete_room(0, run_export=False)["status"] == "OK"
    bad_u3 = mwb.undo_batch(run_export=False)
    assert bad_u3["status"] == "BATCH_UNDO_CONFLICT" and any(c["floor"] == "5F" for c in bad_u3["conflict_floors"]), bad_u3

    # 6d. #29 regression: second floor export failure during undo_batch MUST roll back first floor & keep batch_history!
    assert mwb.sessions["5F"].undo(run_export=False)["status"] == "OK"
    assert mwb.sessions["6F"].undo(run_export=False)["status"] == "OK"
    mwb.batch_history.clear()
    b_res3 = mwb.apply_cross_floor_sync("4F", idx_4f_corr, ["5F", "6F"], run_export=True)
    assert b_res3["status"] == "OK"
    calls = {"n": 0}
    orig_main = cad2ies.main
    def _fail_second(argv=None):
        calls["n"] += 1
        if calls["n"] == 2:
            return 2
        return orig_main(argv)
    try:
        cad2ies.main = _fail_second
        fail_bu = mwb.undo_batch(run_export=True)
        assert fail_bu["status"] == "BATCH_UNDO_FAILED" and fail_bu["failed_floor"] == "6F", fail_bu
        assert len(mwb.sessions["5F"].rooms) == 28 and len(mwb.sessions["6F"].rooms) == 28
        assert len(mwb.batch_history) == 1
    finally:
        cad2ies.main = orig_main
    # Clean final undo_batch now succeeds cleanly!
    assert mwb.undo_batch(run_export=True)["status"] == "OK"
    assert len(mwb.sessions["5F"].rooms) == 27 and len(mwb.sessions["6F"].rooms) == 27 and len(mwb.batch_history) == 0

    # 6e. #30 regression: mid-flight PermissionError on 2nd target floor (6F) during BOTH batch apply & batch undo!
    orig_alloc6 = mwb.sessions["6F"]._allocate_revision_dir
    def _deny_alloc():
        raise PermissionError("simulated read-only 6F dir")
    try:
        mwb.sessions["6F"]._allocate_revision_dir = _deny_alloc
        f_apply = mwb.apply_cross_floor_sync("4F", idx_4f_corr, ["5F", "6F"], run_export=True)
        assert f_apply["status"] == "BATCH_FAILED" and f_apply["failed_floor"] == "6F", f_apply
        assert len(mwb.sessions["5F"].rooms) == 27 and len(mwb.sessions["6F"].rooms) == 27 and len(mwb.batch_history) == 0
        # 5F latest published CSV must STILL have 27 rooms (rolled back cleanly)!
        csv5_after_fail = next(Path(mwb.sessions["5F"].last_export["export_dir"]).glob("*_rooms.csv"))
        assert len(list(csv.DictReader(csv5_after_fail.open(encoding="utf-8-sig")))) == 27
    finally:
        mwb.sessions["6F"]._allocate_revision_dir = orig_alloc6

    # Restoring write permission -> exact same batch sync immediately succeeds!
    r_retry = mwb.apply_cross_floor_sync("4F", idx_4f_corr, ["5F", "6F"], run_export=True)
    assert r_retry["status"] == "OK" and len(mwb.sessions["5F"].rooms) == 28 and len(mwb.sessions["6F"].rooms) == 28 and len(mwb.batch_history) == 1

    # Now PermissionError on 6F during undo_batch -> BOTH 5F & 6F stay at 28 rooms & batch_history == 1!
    try:
        mwb.sessions["6F"]._allocate_revision_dir = _deny_alloc
        f_undo = mwb.undo_batch(run_export=True)
        assert f_undo["status"] == "BATCH_UNDO_FAILED" and f_undo["failed_floor"] == "6F", f_undo
        assert len(mwb.sessions["5F"].rooms) == 28 and len(mwb.sessions["6F"].rooms) == 28 and len(mwb.batch_history) == 1
        csv5_still_28 = next(Path(mwb.sessions["5F"].last_export["export_dir"]).glob("*_rooms.csv"))
        assert len(list(csv.DictReader(csv5_still_28.open(encoding="utf-8-sig")))) == 28
    finally:
        mwb.sessions["6F"]._allocate_revision_dir = orig_alloc6

    # Restoring write permission -> exact same undo_batch immediately succeeds!
    u_retry = mwb.undo_batch(run_export=True)
    assert u_retry["status"] == "OK" and len(mwb.sessions["5F"].rooms) == 27 and len(mwb.sessions["6F"].rooms) == 27 and len(mwb.batch_history) == 0

    # All original source DXFs must remain byte-identical!
    for fl, ed in zip(("2F", "3F", "4F", "5F", "6F"), edit_dxfs):
        assert ed.read_bytes() == src_bytes_map[fl], f"Source DXF mutated on {fl}!"

    # 7. Synthetic shifted-coordinate alignment check (2F shifted by +10m, -5m) + HTTP multi-floor API check
    ds = d / "shifted"
    ds.mkdir(parents=True, exist_ok=True)
    sh_dxfs = []
    for fl, dx, dy in [("1F", 0.0, 0.0), ("2F", 10.0, -5.0)]:
        raw = ds / f"{fl}.dxf"
        doc = ezdxf.new("R2010")
        doc.header["$INSUNITS"] = 4
        doc.layers.add("WALL"); doc.layers.add("TEXT")
        msp = doc.modelspace()
        _add_rect(msp, int(dx * 1000), int(dy * 1000), 5000, 4000, "WALL")
        msp.add_lwpolyline([(int((dx + 5.2) * 1000), int(dy * 1000)), (int((dx + 10) * 1000), int(dy * 1000)),
                            (int((dx + 10) * 1000), int((dy + 1.2) * 1000))], dxfattribs={"layer": "WALL"})
        msp.add_lwpolyline([(int((dx + 10) * 1000), int((dy + 2.8) * 1000)), (int((dx + 10) * 1000), int((dy + 4) * 1000)),
                            (int((dx + 5.2) * 1000), int((dy + 4) * 1000)), (int((dx + 5.2) * 1000), int(dy * 1000))], dxfattribs={"layer": "WALL"})
        _add_text(msp, "办公室", int((dx + 2.5) * 1000), int((dy + 2.0) * 1000), "TEXT")
        _add_text(msp, "走道", int((dx + 7.5) * 1000), int((dy + 2.0) * 1000), "TEXT")
        doc.saveas(raw)
        out_s = ds / f"init_{fl}"
        assert cad2ies.main([str(raw), "--mode", "walls", "--height", "3.6", "--out", str(out_s)]) == 0
        sh_dxfs.append(next(out_s.glob("*_edit_rooms.dxf")))

    m_sh = rw.MultiFloorWorkbench(sh_dxfs, out_dir=ds / "wb")
    c_sh = m_sh.sessions["1F"].propose_room(7.5, 2.0)
    assert c_sh["status"] == "OK"
    assert m_sh.sessions["1F"].confirm_candidate(c_sh["polygon"], holes=c_sh["holes"], name="走道", run_export=False, boundary_verified=True)["status"] == "OK"
    p_sh = m_sh.preview_cross_floor_sync("1F", len(m_sh.sessions["1F"].rooms) - 1)
    assert p_sh["eligible_floors"] == ["2F"], f"Shifted 2F should align & match: {p_sh}"
    assert m_sh.apply_cross_floor_sync("1F", len(m_sh.sessions["1F"].rooms) - 1, ["2F"], run_export=False)["status"] == "OK"
    assert len(m_sh.sessions["2F"].rooms) == 2 and len(m_sh.sessions["2F"].review_items) == 0

    srv = rw.create_server(m_sh, port=0)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=5) as resp:
            st = json.loads(resp.read().decode("utf-8"))
        assert st["multi_floor"] is True and len(st["floors"]) == 2 and st["can_undo_batch"] is True
    finally:
        srv.shutdown()
        srv.server_close()

    print("OK T23: #22 M2 cross-floor sync (2-3F vs 4-6F 0 mis-sync, special rooms skipped, #29 safe batch undo, shifted alignment) verified")


def test_24_half_corridor_guard_and_no_candidate_diagnostics():
    print("\n=== TEST 24: #28 half-corridor objective-risk guard & #22 20-point NO_CANDIDATE diagnostics ===")
    import zipfile
    from shapely.geometry import Polygon
    sys.path.insert(0, str(HERE))
    import cad2ies
    import review_workbench as rw

    zip_path = HERE / "examples" / "shanghai-dajing" / "dajing-2f-6f.zip"
    d = OUT / "t24"
    d.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(d / "raw")

    edit_dxfs = []
    for fl in ("2F", "3F", "4F", "5F", "6F"):
        raw = next(p for p in (d / "raw").rglob(f"*{fl}*.dxf") if "clean" in p.name.lower() or "底图" in str(p))
        out_f = d / f"init_{fl}"
        assert cad2ies.main([str(raw), "--mode", "walls", "--height", "3.6", "--out", str(out_f)]) == 0
        edit_dxfs.append(next(out_f.glob("*_edit_rooms.dxf")))

    mwb = rw.MultiFloorWorkbench(edit_dxfs, out_dir=d / "wb")

    # 1. #28 comment regression: confirming 3F 79.52 m2 half-corridor and clicking "已核对" WITHOUT fixing geometry
    #    MUST NOT auto-recommend 2F/4F/5F/6F (default_checked=False on all targets, source_has_risks=True)!
    s3 = mwb.sessions["3F"]
    prop = s3.propose_room(15.20, 20.96)
    c1000 = next(c for c in prop["candidates"] if c["close_mm_used"] == 1000)
    conf = s3.confirm_candidate(
        c1000["polygon"], holes=c1000["holes"], name="走道",
        run_export=True, boundary_verified=False, review_reasons=c1000["warnings"],
    )
    assert conf["status"] == "OK" and not conf["boundary_verified"]
    idx = len(s3.rooms) - 1
    assert mwb.preview_cross_floor_sync("3F", idx)["status"] == "NOT_BATCH_ELIGIBLE"
    # Now user marks "已核对" without fixing the truncated contour -> preview opens with warnings, 0 auto-recommended!
    vres_half = s3.set_boundary_verified(idx, True, run_export=False)
    assert vres_half["status"] == "OK"
    prev_half = mwb.preview_cross_floor_sync("3F", idx)
    assert prev_half["status"] == "OK" and prev_half["source_has_risks"] is True, prev_half
    assert prev_half["eligible_floors"] == [], f"Half-corridor with objective risks must not auto-recommend floors (#28): {prev_half}"
    assert all(not t["default_checked"] for t in prev_half["targets"]), prev_half["targets"]

    # 1b. #31 regression: standalone copied DXF (NO workbench_state.json), corrupt JSON, AND full dir reopen!
    rev_half_dxf = Path(vres_half["export"]["edit_dxf"])
    other_dxfs = [p for p in edit_dxfs if not p.name.upper().startswith("3F")]

    # Case A: Reopen from complete revision directory -> still 0 default-checked floors
    mwb_full = rw.MultiFloorWorkbench(other_dxfs + [rev_half_dxf], out_dir=d / "wb_reopen_full")
    idx_full = next(i for i, r in enumerate(mwb_full.sessions["3F"].rooms) if r.name == "走道")
    p_full = mwb_full.preview_cross_floor_sync("3F", idx_full)
    assert p_full["status"] == "OK" and p_full["source_has_risks"] and p_full["eligible_floors"] == [], p_full

    # Case B: Copy ONLY the DXF to an empty folder (no workbench_state.json!) -> MUST STILL keep risks & 0 default-checked!
    solo_dir = d / "solo_copy"
    solo_dir.mkdir(parents=True, exist_ok=True)
    solo_dxf = solo_dir / rev_half_dxf.name
    shutil.copy2(rev_half_dxf, solo_dxf)
    mwb_solo = rw.MultiFloorWorkbench(other_dxfs + [solo_dxf], out_dir=d / "wb_reopen_solo")
    assert mwb_solo.sessions["3F"].sidecar_state_status == "MISSING"
    idx_solo = next(i for i, r in enumerate(mwb_solo.sessions["3F"].rooms) if r.name == "走道")
    p_solo = mwb_solo.preview_cross_floor_sync("3F", idx_solo)
    assert p_solo["status"] == "OK" and p_solo["source_has_risks"] and p_solo["eligible_floors"] == [], p_solo
    assert all(not t["default_checked"] for t in p_solo["targets"]), p_solo["targets"]

    # Case C: Corrupt workbench_state.json -> MUST detect CORRUPT & keep 0 default-checked!
    corrupt_dir = d / "corrupt_copy"
    corrupt_dir.mkdir(parents=True, exist_ok=True)
    corrupt_dxf = corrupt_dir / rev_half_dxf.name
    shutil.copy2(rev_half_dxf, corrupt_dxf)
    (corrupt_dir / "workbench_state.json").write_text("{broken json", encoding="utf-8")
    mwb_corrupt = rw.MultiFloorWorkbench(other_dxfs + [corrupt_dxf], out_dir=d / "wb_reopen_corrupt")
    assert mwb_corrupt.sessions["3F"].sidecar_state_status == "CORRUPT"
    idx_cor = next(i for i, r in enumerate(mwb_corrupt.sessions["3F"].rooms) if r.name == "走道")
    p_cor = mwb_corrupt.preview_cross_floor_sync("3F", idx_cor)
    assert p_cor["status"] == "OK" and p_cor["source_has_risks"] and p_cor["eligible_floors"] == [], p_cor

    # Case D: Valid low-risk complete 3F corridor packaged via export_handoff_bundle -> unique *.workbench_state.json
    #         per floor, zero collision, and 3F 156.73 m2 STILL cleanly auto-recommends ONLY 2F!
    assert s3.undo(run_export=False)["status"] == "OK" and s3.undo(run_export=False)["status"] == "OK"
    from shapely.affinity import translate
    ref3_dxf = next(p for p in (d / "raw").rglob("*3F_edit_rooms.dxf") if "修改后" in str(p))
    rs3 = rw.WorkbenchSession(ref3_dxf, out_dir=d / "_ref3")
    rm_corr = next(r for r in rs3.rooms if "走道" in r.name)
    sl, rl = {}, {}
    for t, p in s3.labels: sl.setdefault(t, []).append(p)
    for t, p in rs3.labels: rl.setdefault(t, []).append(p)
    dxs = sorted(sl[t][0].x - rl[t][0].x for t in sl if len(sl[t]) == 1 and len(rl.get(t, [])) == 1)
    dys = sorted(sl[t][0].y - rl[t][0].y for t in sl if len(sl[t]) == 1 and len(rl.get(t, [])) == 1)
    p3_clean = translate(rm_corr.polygon, xoff=dxs[len(dxs) // 2], yoff=dys[len(dys) // 2])
    assert s3.confirm_candidate(
        list(p3_clean.exterior.coords)[:-1],
        holes=[list(r.coords)[:-1] for r in p3_clean.interiors],
        name="走道", run_export=False, boundary_verified=True,
    )["status"] == "OK"
    bundle = mwb.export_handoff_bundle(d / "handoff_pkg")
    assert bundle["status"] == "OK" and len(bundle["files"]) == 5
    mwb_pkg = rw.MultiFloorWorkbench([Path(f["dxf"]) for f in bundle["files"]], out_dir=d / "wb_from_pkg")
    assert mwb_pkg.sessions["3F"].sidecar_state_status == "OK"
    idx_pkg = next(i for i, r in enumerate(mwb_pkg.sessions["3F"].rooms) if r.name == "走道")
    p_pkg = mwb_pkg.preview_cross_floor_sync("3F", idx_pkg)
    assert p_pkg["status"] == "OK" and not p_pkg["source_has_risks"] and p_pkg["eligible_floors"] == ["2F"], p_pkg
    assert s3.undo(run_export=False)["status"] == "OK"

    # 2. #22 comment regression: verify exact NO_CANDIDATE diagnostics across ALL 20 markers on 2F-6F!
    counts = {"ON_WALL_OR_LINE": 0, "SWALLOWED_BY_CLOSING": 0, "FILTERED_TOO_SMALL": 0}
    for fl in ("2F", "3F", "4F", "5F", "6F"):
        sess = mwb.sessions[fl]
        for it in sess.review_items:
            lbl = it["label"]
            if lbl in ("弱电", "西楼梯间"):
                r = sess.propose_room(it["x_m"], it["y_m"])
                assert r["status"] == "NO_CANDIDATE" and r["reason_code"] == "ON_WALL_OR_LINE" and not r["can_try_bridge"], (fl, lbl, r)
                counts["ON_WALL_OR_LINE"] += 1
            elif lbl == "东楼梯间":
                r = sess.propose_room(it["x_m"], it["y_m"])
                assert r["status"] == "NO_CANDIDATE" and r["reason_code"] == "SWALLOWED_BY_CLOSING" and not r["can_try_bridge"], (fl, lbl, r)
                counts["SWALLOWED_BY_CLOSING"] += 1
            elif lbl == "无障碍兼担架梯":
                r = sess.propose_room(it["x_m"], it["y_m"])
                assert r["status"] == "NO_CANDIDATE" and r["reason_code"] == "FILTERED_TOO_SMALL" and not r["can_try_bridge"] and r["small_area_m2"] < 0.8, (fl, lbl, r)
                counts["FILTERED_TOO_SMALL"] += 1
    assert counts == {"ON_WALL_OR_LINE": 10, "SWALLOWED_BY_CLOSING": 5, "FILTERED_TOO_SMALL": 5}, counts

    # 3. 3F 弱电 disjoint nearby pockets: preview-only, never auto-snaps/mutates rooms or removes original marker!
    r_weak_a = s3.propose_room(20.922, 22.508)
    r_weak_b = s3.propose_room(20.844, 22.636)
    assert r_weak_a["status"] == "OK" and r_weak_b["status"] == "OK"
    pa, pb = Polygon(r_weak_a["polygon"]), Polygon(r_weak_b["polygon"])
    assert pa.intersection(pb).area < 1e-4, "3F 弱电 nearby pockets should remain distinct previews"
    assert len(s3.rooms) == 27 and any(it["label"] == "弱电" for it in s3.review_items)

    print(f"OK T24: #28 half-corridor objective-risk guard + #22 20-point NO_CANDIDATE diagnostics ({counts}) verified")


def test_25_id_parity_small_room_and_handoff_bundle():
    print("\n=== TEST 25: #32 RM ID parity, #33 unified min-area & label isolation, #34 collision-free handoff ===")
    import json
    import zipfile
    from shapely.affinity import translate
    sys.path.insert(0, str(HERE))
    import cad2ies
    import review_workbench as rw

    zip_path = HERE / "examples" / "shanghai-dajing" / "dajing-2f-6f.zip"
    d = OUT / "t25"
    d.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(d / "raw")

    edit_by_fl = {}
    for fl in ("2F", "3F", "4F", "5F", "6F"):
        raw = next(p for p in (d / "raw").rglob(f"*{fl}*.dxf") if "clean" in p.name.lower() or "底图" in str(p))
        out_f = d / f"init_{fl}"
        assert cad2ies.main([str(raw), "--mode", "walls", "--height", "3.6", "--out", str(out_f)]) == 0
        edit_by_fl[fl] = next(out_f.glob("*_edit_rooms.dxf"))

    # --- 1. #32: Reopen added corridor -> 28 strictly unique RM IDs + exact CSV/state metric parity ---
    s3 = rw.WorkbenchSession(edit_by_fl["3F"], out_dir=d / "wb32")
    prop = s3.propose_room(15.20, 20.96)
    c1000 = next(c for c in prop["candidates"] if c["close_mm_used"] == 1000)
    c_res = s3.confirm_candidate(
        c1000["polygon"], holes=c1000["holes"], name="走道",
        run_export=True, boundary_verified=False, review_reasons=c1000["warnings"],
    )
    assert c_res["status"] == "OK"
    corr_idx = next(i for i, r in enumerate(s3.rooms) if r.name == "走道")
    v_res = s3.set_boundary_verified(corr_idx, True, run_export=False)
    rev2_dxf = Path(v_res["export"]["edit_dxf"])

    # Reopen rev_002 with valid workbench_state.json -> MUST have 28 unique room_ids (no RM000015 collision!)
    s3_re = rw.WorkbenchSession(rev2_dxf)
    assert s3_re.sidecar_state_status == "OK" and len(s3_re.rooms) == 28
    rids = [r.room_id for r in s3_re.rooms]
    assert len(set(rids)) == 28, f"Duplicate room_ids on reopen (#32): {rids}"
    re_corr_idx = next(i for i, r in enumerate(s3_re.rooms) if r.name == "走道")
    assert s3_re.rooms[re_corr_idx].room_id == "RM000028", s3_re.rooms[re_corr_idx]

    # Exact #32 sequence: set_boundary_verified(run_export=False) -> undo(run_export=True) -> verify 1-to-1 CSV parity!
    assert s3_re.set_boundary_verified(re_corr_idx, True, run_export=False)["status"] == "OK"
    u32 = s3_re.undo(run_export=True)
    assert u32["status"] == "OK"
    exp_csv = next(Path(u32["export"]["export_dir"]).glob("*_rooms.csv"))
    csv_by_id = {row["room_id"]: row for row in csv.DictReader(exp_csv.open(encoding="utf-8-sig"))}
    assert len(csv_by_id) == 28
    for r in s3_re.rooms:
        row = csv_by_id[r.room_id]
        assert abs(float(row["area_m2"]) - float(r.exported_area_m2)) < 0.02, (r.name, r.room_id, row["area_m2"], r.exported_area_m2)
        adj_n = len([x for x in re.split(r"[;,\s]+", row["adjacent_room_ids"].strip()) if x])
        assert adj_n == r.exported_adjacent_count, (r.name, r.room_id, adj_n, r.exported_adjacent_count)
    corr_r = next(r for r in s3_re.rooms if r.name == "走道")
    assert corr_r.room_id == "RM000028" and abs(corr_r.exported_area_m2 - 79.52) < 0.2 and corr_r.exported_adjacent_count == 0
    # Verify persisted JSON matches too!
    st_json = json.loads((Path(u32["export"]["revision_dir"]) / "workbench_state.json").read_text(encoding="utf-8"))
    j_corr = next(r for r in st_json["rooms"] if r["name"] == "走道")
    assert j_corr["room_id"] == "RM000028" and abs(j_corr["exported_area_m2"] - 79.52) < 0.2 and j_corr["exported_adjacent_count"] == 0

    # --- 2. #33: Unified min_area_m2 (1.0 m2 default rejects 0.93 m2 cleanly) & no label bleed onto RM000017 ---
    s3_def = rw.WorkbenchSession(edit_by_fl["3F"], out_dir=d / "wb33_def")
    rm17_before = next(r for r in s3_def.rooms if r.room_id == "RM000017")
    assert rm17_before.name == "Room_17" and abs(rm17_before.polygon.area - 6.73) < 0.2

    # Default min_area=1.0: propose_room(29.267, 18.712) returns FILTERED_TOO_SMALL (0.93 m2 < 1.0 m2)
    p_small_def = s3_def.propose_room(29.267, 18.712)
    assert p_small_def["status"] == "NO_CANDIDATE" and p_small_def["reason_code"] == "FILTERED_TOO_SMALL", p_small_def
    assert abs(p_small_def["small_area_m2"] - 0.93) < 0.05 and p_small_def["min_area_m2"] == 1.0

    # With explicit min_area_m2=0.8: propose succeeds (0.93 m2)
    s3_low = rw.WorkbenchSession(edit_by_fl["3F"], out_dir=d / "wb33_low", min_area_m2=0.8)
    p_small_ok = s3_low.propose_room(29.267, 18.712)
    assert p_small_ok["status"] == "OK" and abs(p_small_ok["area_m2"] - 0.93) < 0.05, p_small_ok

    # Try confirming that 0.93 m2 polygon in default (1.0 m2) session -> MUST reject BEFORE mutating labels/rooms!
    lbl_cnt_before = len(s3_def.labels)
    rej = s3_def.confirm_candidate(p_small_ok["polygon"], holes=p_small_ok["holes"], name="小间复核", run_export=True)
    assert rej["status"] == "TOO_SMALL" and len(s3_def.rooms) == 27 and len(s3_def.labels) == lbl_cnt_before, rej

    # Confirming in min_area_m2=0.8 session -> workbench, reopened DXF, AND CSV all have 28 rooms, RM000017 stays Room_17!
    acc = s3_low.confirm_candidate(p_small_ok["polygon"], holes=p_small_ok["holes"], name="小间复核", run_export=True, boundary_verified=True)
    assert acc["status"] == "OK" and len(s3_low.rooms) == 28, acc
    csv33 = next(Path(acc["export"]["export_dir"]).glob("*_rooms.csv"))
    rows33 = {row["room_id"]: row for row in csv.DictReader(csv33.open(encoding="utf-8-sig"))}
    assert len(rows33) == 28
    assert rows33["RM000017"]["name"] == "Room_17" and abs(float(rows33["RM000017"]["area_m2"]) - 6.73) < 0.2, rows33["RM000017"]
    small_rows = [r for r in rows33.values() if r["name"] == "小间复核"]
    assert len(small_rows) == 1 and abs(float(small_rows[0]["area_m2"]) - 0.93) < 0.05, small_rows

    # Even if that 28-room DXF is exported via CLI with default --min-area 1.0, filtered small box's label MUST NOT bleed onto RM000017!
    out_cli_1 = d / "cli_min1"
    assert cad2ies.main([str(acc["export"]["edit_dxf"]), "--mode", "rooms", "--min-area", "1.0", "--out", str(out_cli_1)]) == 0
    rows_cli1 = {row["room_id"]: row for row in csv.DictReader(next(out_cli_1.glob("*_rooms.csv")).open(encoding="utf-8-sig"))}
    assert len(rows_cli1) == 27 and rows_cli1["RM000017"]["name"] == "Room_17", rows_cli1["RM000017"]

    # --- 3. #34: Same-basename DXFs in different dirs + repeated handoff export to same dest dir ---
    same_root = d / "same_names"
    (same_root / "5F").mkdir(parents=True, exist_ok=True)
    (same_root / "6F").mkdir(parents=True, exist_ok=True)
    p5_same = same_root / "5F" / "plan_edit_rooms.dxf"
    p6_same = same_root / "6F" / "plan_edit_rooms.dxf"
    shutil.copy2(edit_by_fl["5F"], p5_same)
    shutil.copy2(edit_by_fl["6F"], p6_same)
    mwb_same = rw.MultiFloorWorkbench([p5_same, p6_same], out_dir=d / "wb_same")
    assert mwb_same.floor_order == ["5F", "6F"], mwb_same.floor_order
    b_same = mwb_same.export_handoff_bundle(d / "same_pkg")
    assert b_same["status"] == "OK" and b_same["floor_count"] == 2
    dxf_paths = [Path(f["dxf"]) for f in b_same["files"]]
    state_paths = [Path(f["state"]) for f in b_same["files"]]
    assert len({p.name for p in dxf_paths}) == 2 and len({p.name for p in state_paths}) == 2
    assert all(p.exists() for p in dxf_paths + state_paths)
    assert dxf_paths[0].read_bytes() != dxf_paths[1].read_bytes(), "Same-basename DXFs overwrote each other (#34)!"
    reopened_same = rw.MultiFloorWorkbench(rw._resolve_input_dxfs([b_same["dest_dir"]]), out_dir=d / "wb_same_re")
    assert reopened_same.floor_order == ["5F", "6F"]
    assert all(s.sidecar_state_status == "OK" for s in reopened_same.sessions.values())

    # Repeated 5-floor handoff into same target path -> allocates fresh dir (never mixes old rev_002 + new rev_003!)
    mwb5 = rw.MultiFloorWorkbench([edit_by_fl[fl] for fl in ("2F", "3F", "4F", "5F", "6F")], out_dir=d / "wb34_5f")
    c_p = mwb5.sessions["3F"].propose_room(15.20, 20.96)
    c1k = next(c for c in c_p["candidates"] if c["close_mm_used"] == 1000)
    assert mwb5.sessions["3F"].confirm_candidate(c1k["polygon"], holes=c1k["holes"], name="走道", run_export=False, boundary_verified=True)["status"] == "OK"
    pkg1 = mwb5.export_handoff_bundle(d / "pkg_5f")
    assert pkg1["status"] == "OK" and not pkg1["created_new_dir"]
    # Change 3F corridor from verified -> unverified (new rev) and export again to SAME path!
    c3_idx = next(i for i, r in enumerate(mwb5.sessions["3F"].rooms) if r.name == "走道")
    assert mwb5.sessions["3F"].set_boundary_verified(c3_idx, False, run_export=False)["status"] == "OK"
    rej_nonempty = mwb5.export_handoff_bundle(d / "pkg_5f", allow_new_dir=False)
    assert rej_nonempty["status"] == "DEST_NOT_EMPTY"
    pkg2 = mwb5.export_handoff_bundle(d / "pkg_5f", allow_new_dir=True)
    assert pkg2["status"] == "OK" and pkg2["created_new_dir"] and Path(pkg2["dest_dir"]) != Path(pkg1["dest_dir"])

    # Reopen BOTH directories via directory entrypoint: BOTH must have EXACTLY 5 floors with accurate verified states!
    re1 = rw.MultiFloorWorkbench(rw._resolve_input_dxfs([pkg1["dest_dir"]]), out_dir=d / "wb34_re1")
    re2 = rw.MultiFloorWorkbench(rw._resolve_input_dxfs([pkg2["dest_dir"]]), out_dir=d / "wb34_re2")
    assert re1.floor_order == ["2F", "3F", "4F", "5F", "6F"] and re2.floor_order == ["2F", "3F", "4F", "5F", "6F"]
    assert next(r for r in re1.sessions["3F"].rooms if r.name == "走道").is_boundary_verified is True
    assert next(r for r in re2.sessions["3F"].rooms if r.name == "走道").is_boundary_verified is False

    # --- 4. #36: Strict manifest validation (missing 6F, missing 3F rev_002 + stale rev_001, corrupt manifest, plain dir) ---
    miss6_dir = d / "miss6_pkg"
    shutil.copytree(pkg2["dest_dir"], miss6_dir)
    for f6 in list(miss6_dir.glob("6F*")):
        f6.unlink()
    try:
        rw._resolve_input_dxfs([str(miss6_dir)])
        raise AssertionError("Missing 6F in manifest must raise FileNotFoundError (#36)!")
    except FileNotFoundError:
        pass
    inc_dxfs = rw._resolve_input_dxfs([str(miss6_dir)], allow_incomplete_manifest=True)
    assert len(inc_dxfs) == 4

    stale3_dir = d / "stale3_pkg"
    shutil.copytree(pkg2["dest_dir"], stale3_dir)
    for f3 in list(stale3_dir.glob("3F*")):
        f3.unlink()
    for old3 in Path(pkg1["dest_dir"]).glob("3F*"):
        shutil.copy2(old3, stale3_dir / old3.name)
    try:
        rw._resolve_input_dxfs([str(stale3_dir)])
        raise AssertionError("Missing rev_002 + stale rev_001 must NOT silently load old 3F (#36)!")
    except FileNotFoundError:
        pass

    corrupt_mf_dir = d / "corrupt_mf_pkg"
    shutil.copytree(pkg2["dest_dir"], corrupt_mf_dir)
    (corrupt_mf_dir / "handoff_manifest.json").write_text("{corrupt", encoding="utf-8")
    try:
        rw._resolve_input_dxfs([str(corrupt_mf_dir)])
        raise AssertionError("Corrupt manifest must raise ValueError (#36)!")
    except ValueError:
        pass

    plain_dir = d / "plain_no_mf"
    plain_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(edit_by_fl["2F"], plain_dir / edit_by_fl["2F"].name)
    shutil.copy2(edit_by_fl["3F"], plain_dir / edit_by_fl["3F"].name)
    assert len(rw._resolve_input_dxfs([str(plain_dir)])) == 2

    # --- 5. #35: 0.8 m2 handoff -> default reopen inherits 0.8 m2 (keeps 28 rooms); explicit 1.0 isolates filtered label! ---
    mwb35 = rw.MultiFloorWorkbench([edit_by_fl["2F"], edit_by_fl["3F"]], out_dir=d / "wb35", min_area_m2=0.8)
    p35 = mwb35.sessions["3F"].propose_room(29.267, 18.712)
    assert p35["status"] == "OK" and abs(p35["area_m2"] - 0.93) < 0.05
    assert mwb35.sessions["3F"].confirm_candidate(p35["polygon"], holes=p35["holes"], name="小间复核", run_export=True, boundary_verified=True)["status"] == "OK"
    pkg35 = mwb35.export_handoff_bundle(d / "pkg35_08")
    assert pkg35["status"] == "OK"

    # Default reopen (no min_area_m2 specified) MUST inherit 0.8 -> 28 rooms preserved through verify + undo + export!
    re35_def = rw.MultiFloorWorkbench(rw._resolve_input_dxfs([pkg35["dest_dir"]]), out_dir=d / "wb35_re_def")
    s35 = re35_def.sessions["3F"]
    assert abs(s35.min_area_m2 - 0.8) < 1e-6 and len(s35.rooms) == 28
    assert s35.set_boundary_verified(0, True, run_export=False)["status"] == "OK"
    u35 = s35.undo(run_export=True)
    assert u35["status"] == "OK"
    rows35 = {r["room_id"]: r for r in csv.DictReader(next(Path(u35["export"]["export_dir"]).glob("*_rooms.csv")).open(encoding="utf-8-sig"))}
    assert len(rows35) == 28 and rows35["RM000017"]["name"] == "Room_17" and any(r["name"] == "小间复核" for r in rows35.values())

    # Explicit min_area_m2=1.0 filters 0.93 m2 box -> after verify + undo + export, RM000017 MUST STILL be Room_17!
    re35_1 = rw.MultiFloorWorkbench(rw._resolve_input_dxfs([pkg35["dest_dir"]]), out_dir=d / "wb35_re_1", min_area_m2=1.0)
    s35_1 = re35_1.sessions["3F"]
    assert len(s35_1.rooms) == 27
    assert s35_1.set_boundary_verified(0, True, run_export=False)["status"] == "OK"
    u35_1 = s35_1.undo(run_export=True)
    assert u35_1["status"] == "OK"
    rows35_1 = {r["room_id"]: r for r in csv.DictReader(next(Path(u35_1["export"]["export_dir"]).glob("*_rooms.csv")).open(encoding="utf-8-sig"))}
    assert len(rows35_1) == 27 and rows35_1["RM000017"]["name"] == "Room_17", rows35_1["RM000017"]

    # --- 6. #37: Consecutive room additions keep 走道=RM000028 (same session, reopen+add, undo+re-add)! ---
    s37 = rw.WorkbenchSession(edit_by_fl["3F"], out_dir=d / "wb37")
    c_corr = next(c for c in s37.propose_room(15.20, 20.96)["candidates"] if c["close_mm_used"] == 1000)
    r37_1 = s37.confirm_candidate(c_corr["polygon"], holes=c_corr["holes"], name="走道", run_export=True, boundary_verified=True)
    assert r37_1["status"] == "OK"
    corr_id_1 = next(r.room_id for r in s37.rooms if r.name == "走道")
    assert corr_id_1 == "RM000028"
    dxf_after_1 = Path(r37_1["export"]["edit_dxf"])

    # Same session: add 弱电 (1.67 m2) -> 走道 MUST stay RM000028, 弱电 gets RM000029!
    p_weak = s37.propose_room(20.922, 22.508)
    assert p_weak["status"] == "OK"
    r37_2 = s37.confirm_candidate(p_weak["polygon"], holes=p_weak["holes"], name="弱电", run_export=True, boundary_verified=True)
    assert r37_2["status"] == "OK"
    rows37 = {r["room_id"]: r for r in csv.DictReader(next(Path(r37_2["export"]["export_dir"]).glob("*_rooms.csv")).open(encoding="utf-8-sig"))}
    assert len(rows37) == 29 and rows37["RM000028"]["name"] == "走道" and rows37["RM000029"]["name"] == "弱电", (rows37.get("RM000028"), rows37.get("RM000029"))

    # Undo 弱电 + re-add 弱电 -> 走道 STILL RM000028, 弱电 RM000029!
    assert s37.undo(run_export=True)["status"] == "OK"
    r37_3 = s37.confirm_candidate(p_weak["polygon"], holes=p_weak["holes"], name="弱电", run_export=True, boundary_verified=True)
    assert r37_3["status"] == "OK"
    rows37_3 = {r["room_id"]: r for r in csv.DictReader(next(Path(r37_3["export"]["export_dir"]).glob("*_rooms.csv")).open(encoding="utf-8-sig"))}
    assert rows37_3["RM000028"]["name"] == "走道" and rows37_3["RM000029"]["name"] == "弱电"

    # Reopen after 1st room, then add 弱电 -> 走道 STILL RM000028, 弱电 RM000029!
    s37_re = rw.WorkbenchSession(dxf_after_1)
    r37_re = s37_re.confirm_candidate(p_weak["polygon"], holes=p_weak["holes"], name="弱电", run_export=True, boundary_verified=True)
    assert r37_re["status"] == "OK"
    rows37_re = {r["room_id"]: r for r in csv.DictReader(next(Path(r37_re["export"]["export_dir"]).glob("*_rooms.csv")).open(encoding="utf-8-sig"))}
    assert rows37_re["RM000028"]["name"] == "走道" and rows37_re["RM000029"]["name"] == "弱电"

    # --- 7. #35 follow-up: Standalone cad2ies.main inherits CAD2IES_MIN_AREA_M2 per DXF + explicit override + mixed floors ---
    dxf35_3f = next(Path(f["dxf"]) for f in pkg35["files"] if f["floor"] == "3F")
    # Default CLI (no --min-area) -> inherits 0.8 -> 28 rooms in CSV & gbXML, manifest records source=dxf_metadata!
    out35_def = d / "cli35_inherit"
    assert cad2ies.main([str(dxf35_3f), "--out", str(out35_def)]) == 0
    rows35_def = {r["room_id"]: r for r in csv.DictReader(next(out35_def.glob("*_rooms.csv")).open(encoding="utf-8-sig"))}
    assert len(rows35_def) == 28 and rows35_def["RM000028"]["name"] == "小间复核", len(rows35_def)
    xml35_def = next(out35_def.glob("*.xml")).read_text(encoding="utf-8")
    assert xml35_def.count("<Space ") == 28
    mf35_def = json.loads((out35_def / "run_manifest.json").read_text(encoding="utf-8"))
    assert mf35_def["floor_thresholds"][0]["min_area_m2"] == 0.8 and mf35_def["floor_thresholds"][0]["source"] == "dxf_metadata", mf35_def["floor_thresholds"]

    # Explicit CLI --min-area 1.0 overrides -> 27 rooms, filtered_small_count=1, RM000017 stays Room_17!
    out35_ov = d / "cli35_override"
    assert cad2ies.main([str(dxf35_3f), "--min-area", "1.0", "--out", str(out35_ov)]) == 0
    rows35_ov = {r["room_id"]: r for r in csv.DictReader(next(out35_ov.glob("*_rooms.csv")).open(encoding="utf-8-sig"))}
    assert len(rows35_ov) == 27 and rows35_ov["RM000017"]["name"] == "Room_17"
    mf35_ov = json.loads((out35_ov / "run_manifest.json").read_text(encoding="utf-8"))
    assert mf35_ov["floor_thresholds"][0]["min_area_m2"] == 1.0 and mf35_ov["floor_thresholds"][0]["source"] == "cli" and mf35_ov["floor_thresholds"][0]["filtered_small_count"] == 1

    # Mixed-floor standalone CLI: 2F (default 1.0) + 3F (0.8 metadata) -> each floor inherits its own threshold!
    out35_mix = d / "cli35_mixed"
    assert cad2ies.main([str(edit_by_fl["2F"]), str(dxf35_3f), "--out", str(out35_mix)]) == 0
    mf35_mix = json.loads((out35_mix / "run_manifest.json").read_text(encoding="utf-8"))
    assert mf35_mix["floor_thresholds"][0]["min_area_m2"] == 1.0 and mf35_mix["floor_thresholds"][1]["min_area_m2"] == 0.8, mf35_mix["floor_thresholds"]
    rows35_mix = list(csv.DictReader(next(out35_mix.glob("*_rooms.csv")).open(encoding="utf-8-sig")))
    assert any(r["name"] == "小间复核" for r in rows35_mix)

    # --- 8. #36 follow-up: Two independent rev_001 bundles (A=verified BV, B=unverified BU) cross-paired ---
    mwb_a = rw.MultiFloorWorkbench([edit_by_fl["2F"], edit_by_fl["3F"]], out_dir=d / "wb36_a")
    mwb_b = rw.MultiFloorWorkbench([edit_by_fl["2F"], edit_by_fl["3F"]], out_dir=d / "wb36_b")
    for mwb_x, is_ver in ((mwb_a, True), (mwb_b, False)):
        s_x = mwb_x.sessions["3F"]
        cx = next(c for c in s_x.propose_room(15.20, 20.96)["candidates"] if c["close_mm_used"] == 1000)
        assert s_x.confirm_candidate(cx["polygon"], holes=cx["holes"], name="走道", run_export=True, boundary_verified=is_ver, review_reasons=cx["warnings"])["status"] == "OK"
    pkg_a = mwb_a.export_handoff_bundle(d / "pkg36_a")
    pkg_b = mwb_b.export_handoff_bundle(d / "pkg36_b")
    assert pkg_a["status"] == "OK" and pkg_b["status"] == "OK"
    dxf_a3 = next(Path(f["dxf"]) for f in pkg_a["files"] if f["floor"] == "3F")
    dxf_b3 = next(Path(f["dxf"]) for f in pkg_b["files"] if f["floor"] == "3F")
    assert dxf_a3.name == dxf_b3.name and dxf_a3.read_bytes() != dxf_b3.read_bytes()

    # Cross-pair (modern bundle with SHA-256 digests): swapping B's 3F DXF into A's bundle MUST be rejected!
    mix_modern = d / "pkg36_mix_modern"
    shutil.copytree(pkg_a["dest_dir"], mix_modern)
    shutil.copy2(dxf_b3, mix_modern / dxf_a3.name)
    try:
        rw._resolve_input_dxfs([str(mix_modern)])
        raise AssertionError("Same-name rev_001 DXF swap must be rejected by SHA-256 digest check (#36)!")
    except FileNotFoundError as exc:
        assert "摘要" in str(exc) or "MISMATCH" in str(exc), str(exc)

    # Cross-pair (legacy bundle without SHA-256 digests): BV/BU vs sidecar conflict MUST keep unverified & warn!
    mix_legacy = d / "pkg36_mix_legacy"
    shutil.copytree(mix_modern, mix_legacy)
    mf_leg_p = mix_legacy / "handoff_manifest.json"
    mf_leg = json.loads(mf_leg_p.read_text(encoding="utf-8"))
    for fl_e in mf_leg["floors"]:
        fl_e.pop("dxf_sha256", None)
        fl_e.pop("state_sha256", None)
    mf_leg_p.write_text(json.dumps(mf_leg, ensure_ascii=False, indent=2), encoding="utf-8")
    st_leg_p = (mix_legacy / dxf_a3.name).with_suffix(".workbench_state.json")
    st_leg = json.loads(st_leg_p.read_text(encoding="utf-8"))
    st_leg.pop("edit_dxf_sha256", None)
    st_leg_p.write_text(json.dumps(st_leg, ensure_ascii=False, indent=2), encoding="utf-8")
    leg_dxfs = rw._resolve_input_dxfs([str(mix_legacy)])
    mwb_leg = rw.MultiFloorWorkbench(leg_dxfs, out_dir=d / "wb36_leg")
    s3_leg = mwb_leg.sessions["3F"]
    corr_leg = next(r for r in s3_leg.rooms if r.name == "走道")
    assert s3_leg.sidecar_state_status == "MISMATCH", s3_leg.sidecar_state_status
    assert corr_leg.is_boundary_verified is False, "Legacy BV/BU conflict must stay unverified (#36)!"
    assert any("冲突" in rk for rk in corr_leg.objective_risks), corr_leg.objective_risks

    # --- 9. #37 follow-up: Standalone DXF without sidecar (MISSING) preserves manual RM000028/RM000029! ---
    solo37_dir = d / "solo37_only"
    solo37_dir.mkdir(parents=True, exist_ok=True)
    dxf37_rev2 = Path(r37_2["export"]["edit_dxf"])
    solo37_dxf = solo37_dir / dxf37_rev2.name
    shutil.copy2(dxf37_rev2, solo37_dxf)

    # Direct cad2ies.main on standalone DXF
    out37_cli = d / "cli37_solo"
    assert cad2ies.main([str(solo37_dxf), "--out", str(out37_cli)]) == 0
    rows37_cli = {r["room_id"]: r for r in csv.DictReader(next(out37_cli.glob("*_rooms.csv")).open(encoding="utf-8-sig"))}
    assert rows37_cli["RM000028"]["name"] == "走道" and rows37_cli["RM000029"]["name"] == "弱电"

    # WorkbenchSession on standalone DXF -> sidecar MISSING (keeps #31 warning) AND IDs stay RM000028 / RM000029!
    s37_solo = rw.WorkbenchSession(solo37_dxf, out_dir=d / "wb37_solo")
    assert s37_solo.sidecar_state_status == "MISSING"
    solo_corr = next(r for r in s37_solo.rooms if r.name == "走道")
    solo_weak = next(r for r in s37_solo.rooms if r.name == "弱电")
    assert solo_corr.room_id == "RM000028" and solo_weak.room_id == "RM000029", (solo_corr.room_id, solo_weak.room_id)
    assert any("workbench_state.json" in rk for rk in solo_corr.objective_risks), solo_corr.objective_risks

    # Verify corridor + undo + re-export on standalone DXF -> CSV STILL has 走道=RM000028, 弱电=RM000029!
    sc_idx = next(i for i, r in enumerate(s37_solo.rooms) if r.name == "走道")
    assert s37_solo.set_boundary_verified(sc_idx, True, run_export=False)["status"] == "OK"
    u37_solo = s37_solo.undo(run_export=True)
    assert u37_solo["status"] == "OK"
    rows37_solo = {r["room_id"]: r for r in csv.DictReader(next(Path(u37_solo["export"]["export_dir"]).glob("*_rooms.csv")).open(encoding="utf-8-sig"))}
    assert rows37_solo["RM000028"]["name"] == "走道" and rows37_solo["RM000029"]["name"] == "弱电", (rows37_solo.get("RM000028"), rows37_solo.get("RM000029"))

    print("OK T25: #32-#37 (+ follow-ups: standalone CLI min_area, rev_001 SHA-256/BV-BU conflict, standalone MAN ID) verified")


if __name__ == "__main__":
    if OUT.exists():
        shutil.rmtree(OUT)
    os.environ["CAD2IES_ERROR_DIR"] = str(OUT / "_error_reports")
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
    test_17_desensitized_error_log()
    test_18_review_labels()
    test_19_edit_dxf_roundtrip_consistency()
    test_20_review_workbench()
    test_21_workbench_non_overwriting_sessions()
    test_22_workbench_multi_candidate_and_boundary_review()
    test_23_multifloor_cross_floor_batch_sync()
    test_24_half_corridor_guard_and_no_candidate_diagnostics()
    test_25_id_parity_small_room_and_handoff_bundle()
    print("\nALL TESTS PASSED")
