import csv
import json
from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(1, str(HERE.parent/"results_review"))
import envelope
import examples
import prepare
import revisions
import timetable
from prep_io import save
from analysis_core import analyze


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.reader(stream))[1:]


class Prep(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root/"建筑样例"
        examples.write(self.folder, 2027)

    def replace(self, name, before, after):
        path = self.folder/name
        text = path.read_text(encoding="utf-8-sig")
        self.assertIn(before, text)
        path.write_text(text.replace(before, after), encoding="utf-8-sig")

    def test_all_and_interop(self):
        before = (self.folder/"hourly.csv").read_bytes()
        dest = prepare.run(self.folder)
        self.assertIn("合成练习", (dest/"report.html").read_text(encoding="utf-8"))
        rows = read(dest/"changes.csv")
        self.assertEqual([r[0] for r in rows], ["有变化","有变化","疑似删除","疑似新增","未见变化"])
        self.assertEqual(float(rows[0][8]), 25)
        self.assertIn("新风", rows[1][11])
        self.assertEqual(len(read(dest/"schedule.csv")),8760)
        result = analyze(dest/"results_ready")
        self.assertEqual(result["monthly"][0][1:3],[256,76])
        self.assertTrue(result["schedule"])
        self.assertNotEqual(dest,prepare.run(self.folder))
        self.assertEqual(before,(self.folder/"hourly.csv").read_bytes())

    def test_no_partial_output(self):
        self.replace("layers.csv","0.8,","0,")
        with self.assertRaisesRegex(ValueError,"导热"):
            prepare.run(self.folder)
        self.assertFalse(any(x.is_dir() for x in self.folder.iterdir()))

    def test_materials(self):
        rows, detail = envelope.calculate(self.folder/"layers.csv")
        self.assertAlmostEqual(rows[0][5],1.8)
        self.assertAlmostEqual(rows[0][6],1/1.8)
        self.assertEqual(rows[0][-1],"超过目标")
        self.assertAlmostEqual(rows[1][5],2.86)
        self.assertAlmostEqual(detail[-1][5],0.12)

    def test_target_boundary(self):
        save(self.root/"layers.csv", [*envelope.FIELDS, "target_u"],
             [["wall",1,"core","","",1.85,0.11,0.04,0.5]])
        self.assertEqual(envelope.calculate(self.root/"layers.csv")[0][0][-1], "未超过目标")

    def test_layer_checks(self):
        path = self.folder/"layers.csv"
        original = path.read_bytes()
        for old,new in [("0.11,0.04",",0.04"),(",,0.12","1,2,0.12"),
                        ("A,3,","A,1,"),("A,3,","A,5,"),("1.6,,,","1.6,,0.2,"),
                        ("60,0.04","-60,0.04")]:
            with self.subTest(new=new):
                path.write_bytes(original)
                self.replace("layers.csv",old,new)
                with self.assertRaises(ValueError):
                    envelope.calculate(path)

    def test_leap_and_overrides(self):
        dest = prepare.run(out=self.root, year=2028)
        hours = read(dest/"schedule.csv")
        self.assertEqual(len(hours),8784)
        self.assertEqual(hours[-1][0],"2028-12-31 23:00")
        self.assertEqual(hours[10][-1],"holiday")
        self.assertEqual(hours[24+7][1:6],["0","0.0","0.1","0.2","1.0"])
        self.assertEqual(hours[24+8][1],"1")
        self.assertEqual(hours[24+18][1],"0")
        self.assertEqual(hours[59*24][0],"2028-02-29 00:00")

    def test_bad_profile_or_calendar(self):
        for name, old, new in [("profiles.csv","7,8","6,8"),("profiles.csv","7,8","7,7"),
                               ("profiles.csv","7,8","7,7.5"),("profiles.csv","7,8","7,9"),
                               ("profiles.csv","18,24","18,23"),("profiles.csv","0.85","1.1"),
                               ("calendar.csv","-01-02","-01-01"),("calendar.csv","2027","2024"),
                               ("calendar.csv","holiday","winter")]:
            with self.subTest(change=new):
                path = self.folder/name
                original = path.read_bytes()
                self.replace(name,old,new)
                with self.assertRaises(ValueError):
                    timetable.build(self.folder,2027)
                path.write_bytes(original)

    def test_hourly_conflict(self):
        (self.folder/"hourly.csv").unlink()
        save(self.folder/"hourly.csv",["timestamp","base_kwh","occupied"],[["2027-01-01 10:00",2,1]])
        with self.assertRaisesRegex(ValueError,"不一致"):
            prepare.run(self.folder)

    def test_duplicate_names_and_floors(self):
        for stem in ("old","new"):
            save(self.root/(stem+".csv"),["floor","name","area_m2"],
                 [[1,"同名",5],[1,"同名",6],[2,"同名",4]])
        rows = read(prepare.run(self.root)/"changes.csv")
        self.assertEqual([r[0] for r in rows], ["待匹配"]*4+["未见变化"])

    def test_duplicate_key(self):
        self.replace("new.csv","102,","101,")
        with self.assertRaisesRegex(ValueError,"编号重复"):
            prepare.run(self.folder)

    def test_input_safety(self):
        self.replace("new.csv","办公室","=1+2<script>")
        out = prepare.run(self.folder)
        self.assertTrue(read(out/"changes.csv")[0][5].startswith("'="))
        self.assertNotIn("<script>",(out/"report.html").read_text(encoding="utf-8"))

    def room(self, x1, x2, name):
        return {"name":name, "area_m2":(x2-x1)*4,
                "polygon_m":[[x1,0],[x2,0],[x2,4],[x1,4]]}

    def geometry(self, old, new):
        for stem,rooms in [("old",old),("new",new)]:
            (self.root/(stem+".json")).write_text(json.dumps({"rooms":rooms}),encoding="utf-8")
        return read(prepare.run(self.root)/"changes.csv")

    def test_geometry_rename_and_shift(self):
        before = self.room(0,10,"Office")
        rows = self.geometry([before],[self.room(1,11,"Lab")])
        self.assertEqual(len(rows),1)
        self.assertIn("轮廓",rows[0][10])
        self.assertIn("名称",rows[0][10])
        self.assertEqual(float(rows[0][8]),0)

    def test_split_merge(self):
        one = [self.room(0,10,"Office")]
        two = [self.room(0,7,"Office"),self.room(7,10,"Lab")]
        for a,b in [(one,two),(two,one)]:
            self.assertEqual([r[0] for r in self.geometry(a,b)],["待匹配"]*3)

    def test_dxf_to_changes(self):
        import ezdxf
        for stem, width in (("old",5000),("new",6000)):
            doc = ezdxf.new()
            doc.units = 4
            model = doc.modelspace()
            model.add_lwpolyline([(0,0),(width,0),(width,4000),(0,4000)],close=True,
                                 dxfattribs={"layer":"A-WALL"})
            model.add_text("Office",dxfattribs={"layer":"A-TEXT","insert":(1500,2000)})
            doc.saveas(self.root/(stem+".dxf"))
        dest = prepare.run(self.root)
        rows = read(dest/"changes.csv")
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0][0],"有变化")
        self.assertAlmostEqual(float(rows[0][8]),4)
        self.assertTrue((dest/"new"/"plan.svg").is_file())
        self.assertNotIn('"source"',(dest/"old"/"rooms.json").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
