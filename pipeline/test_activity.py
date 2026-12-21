import unittest
from types import SimpleNamespace
import ezdxf
from shapely.geometry import box
import flow
from engine import calc
from survey_evidence import classify, fixtures
from survey_activity import preview, equipment


def templates():
    tpl = dict(Id="a", Name="synthetic", Source="test", OccupancyValue=".1",
               MinFreshAir="3", MinFreshAirPerArea=".2")
    for k in ("Equipment", "Computers", "Miscellaneous", "Catering"):
        tpl.update({k+"On": "0", k+"Value": "99", k+"AbsoluteValue": "0"})
    tpl.update(MiscellaneousOn="1", MiscellaneousValue="7")
    light = dict(Id="l", Name="synthetic", Source="test", FluorescentLightingOn="1",
                 TungstenLightingOn="0", FluorescentLightingValue="8")
    return SimpleNamespace(resolve_space=lambda k: tpl, lighting_for_space=lambda k: light)


class Activity(unittest.TestCase):
    def run_preview(self, **values):
        room = dict(area_m2=20, floor="G", area_source="test", labels=["office"])
        room.update(values)
        return preview("G/X", room, .8, templates(), calc)

    def test_si_units_ez_and_enabled_loads(self):
        r = self.run_preview()
        self.assertEqual(r["people"], 2)
        self.assertAlmostEqual(r["air"], 12.5)
        self.assertAlmostEqual(r["flow"], 45)
        self.assertAlmostEqual(r["lighting"], 160)
        self.assertEqual(r["equipment"], 140)

    def test_no_implicit_office(self):
        for labels in ([], ["travelling crane overhead"], ["lift"], ["office", "kitchen"]):
            self.assertNotIn("air", self.run_preview(labels=labels))

    def test_project_edit_has_precedence(self):
        r = self.run_preview(confirmed={"space_type": "Storage", "area_m2": 12}, review={"area_m2": 12})
        self.assertEqual(r["use"], "儲藏")
        self.assertAlmostEqual(r["lighting"], 96)
        self.assertNotIn("air", self.run_preview(space_type="Storage", use="辦公"))
        self.assertNotIn("air", self.run_preview(space_type="Custom lab"))

    def test_reject_stale_contour(self):
        with self.assertRaises(ValueError):
            self.run_preview(model_area_check=30, model_area_m2=31)

    def test_crossing_fixture_and_shift(self):
        doc = ezdxf.new()
        block = doc.blocks.new("Toilet_v2_BLK")
        block.add_line((0, 0), (1, 1))
        model = doc.modelspace()
        toilet = model.add_blockref("Toilet_v2_BLK", (10.5, .5))
        wc = model.add_blockref("Toilet_v2_BLK", (12.5, .5))
        s = {"L1": dict(extent=box(10, 0, 14, 2), shift=(-10, 0))}
        result = fixtures(doc, s, [("L1", "A", box(0, 0, 1, 2)), ("L1", "B", box(1, 0, 4, 2))])
        self.assertEqual(result["B"]["wc"], [wc.dxf.handle])
        for rec in result.values():
            self.assertEqual(rec["boundary"], [toilet.dxf.handle])
            self.assertNotIn("air", self.run_preview(symbols=rec))

    def test_stair_evidence(self):
        doc = ezdxf.new()
        for i in range(5):
            x = .25*i
            doc.modelspace().add_lwpolyline([(x, 0), (x+0.25, 0), (x+0.25, 1), (x, 1)],
                                          close=True, dxfattribs={"layer": "A-stairs"})
        p = box(-1, -1, 3, 3)
        f = fixtures(doc, {"G": dict(extent=p, shift=(0, 0))}, [("G", "R", p)])["R"]
        self.assertEqual(len(f["steps"]), 5)
        self.assertFalse(classify(dict(symbols=f))[1])
        self.assertEqual(classify(dict(symbols=f, labels=["fire escape"]))[:2], ("樓梯", True))

    def test_non_density_and_disabled_devices(self):
        tpl = templates().resolve_space("x")
        self.assertEqual(equipment(tpl), {"Miscellaneous": 7})
        tpl["MiscellaneousAbsoluteValue"] = "1"
        with self.assertRaises(ValueError):
            equipment(tpl)

    def test_missing_template(self):
        db = templates()
        db.lighting_for_space = lambda _: None
        r = preview("G/1", dict(floor="G", labels=["office"], area_m2=12, area_source="test"), 1, db, calc)
        self.assertEqual(r["status"], "待確認")
        self.assertNotIn("equipment", r)

    def test_area_join_requires_matching_reexport(self):
        import tempfile
        from pathlib import Path
        from survey_readback import survey_net_table
        with tempfile.TemporaryDirectory() as base:
            src, dest = Path(base)/"areas.csv", Path(base)/"zones.csv"
            project = {"rooms": {"G/R": dict(name="R", walls=[], model_area_m2=12.)}}
            matched = {"zone_names": {"R Core": "G"}}
            src.write_text("區名,輪廓 m²,內表面 m²,原生回讀 m²\nG,12,10,9\n", encoding="utf8")
            with self.assertRaises(ValueError):
                survey_net_table(project, matched, src, dest)
            self.assertFalse(dest.exists())
            src.write_text("區名,輪廓 m²,內表面 m²,原生回讀 m²\nG,12,10,10\n", encoding="utf8")
            survey_net_table(project, matched, src, dest)
            self.assertIn("G/R,R,10.0,G,12.0", dest.read_text(encoding="utf-8-sig"))
