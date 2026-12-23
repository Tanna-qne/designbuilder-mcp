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
    png = out / "office_cn_preview.png"
    for p in (gem, xml, csvfile, png):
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
    png = out / "two_floor_preview.png"
    for p in (gem, xml, png):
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
    png = out / "floorplan_preview.png"
    for p in (gem, xml, underlay, png):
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


if __name__ == "__main__":
    if OUT.exists():
        shutil.rmtree(OUT)
    test_1_mode_a_chinese_office()
    test_2_mode_a_two_floor()
    test_3_mode_b_real_dxf()
    print("\nALL TESTS PASSED")
