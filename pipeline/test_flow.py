import csv
from datetime import datetime
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parent))
import flow
from flow import facade, airloads
from prep_io import save


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.reader(f))[1:]


class Pipeline(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.src=self.root/"房间 1"
        self.src.mkdir()

    def test_synthetic_year(self):
        dest=flow.run(output=self.root)
        page=(dest/"dashboard.html").read_text(encoding="utf-8")
        self.assertIn("合成数据",page)
        self.assertNotIn("<script",page)
        self.assertNotIn('src="http',page)
        for link in re.findall('href="([^"]+)"',page):
            if not link.startswith("#"):
                self.assertTrue((dest/link).is_file())
        drawings=re.findall(r"<svg.*?</svg>",page,re.S)
        self.assertEqual(len(drawings),6)
        for drawing in drawings:
            ET.fromstring(drawing)
        self.assertEqual(drawings[0].count("<rect "),8760)
        self.assertEqual(len(rows(dest/"model/schedule.csv")),8760)
        self.assertEqual(len(rows(dest/"loads/cooling_duration_001.csv")),8760)
        self.assertEqual(len(rows(dest/"review/逐时异常.csv")),3)
        with zipfile.ZipFile(dest/"review/建筑能耗复核.xlsx") as book:
            self.assertIsNone(book.testzip())
        self.assertEqual(len({r[7] for r in rows(dest/"model/zones.csv")}),6)
        self.assertAlmostEqual(float(rows(dest/"model/wwr.csv")[-1][-1]),40/108.5)

    def test_psychrometric_reference(self):
        self.assertAlmostEqual(airloads.saturation(0),611.154,2)
        self.assertAlmostEqual(airloads.saturation(25),3169.216,1)
        v=airloads.state(25,50,101.325)
        for x,y in zip(v[3:],[9.881,50.322,13.864,0.858]):
            self.assertAlmostEqual(x,y,2)
        self.assertIsNone(airloads.state(15,0,101.325)[5])
        self.assertAlmostEqual(airloads.state(-6,100,90)[5],-6,6)
        for bad in ((10,101,101.325),(10,60,101325),(10,-1,100),(float("nan"),50,90)):
            with self.assertRaises(ValueError):
                airloads.state(*bad)

    def test_air_signs(self):
        inside=airloads.state(25,50,101.325)
        for t,rh,sign in [(35,55,1),(-3,40,-1)]:
            result=airloads.calculate(airloads.state(t,rh,101.325),inside,1000)
            self.assertGreater(result[4]*sign,0)
            self.assertAlmostEqual(result[2]+result[3],result[4])
        self.assertEqual(airloads.calculate(inside,inside,500)[4],0)

    def test_directions_and_rotation(self):
        for x,y,expected in [(1,0,"南"),(0,1,"东"),(-1,0,"北"),(0,-1,"西"),(1,1,"东南")]:
            self.assertEqual(facade.direction(x,y,0)[1],expected)
        self.assertEqual(facade.direction(0,1,90)[1],"北")
        with self.assertRaises(ValueError):
            facade.direction(0,0,0)

    def test_wwr_weighted(self):
        (self.src/"north.txt").write_text("0")
        save(self.src/"walls.csv",facade.FACES,[["x","r",0,0,5,0,2,1],["y","r",5,0,6,0,2,2]])
        out=flow.run(self.src)
        self.assertAlmostEqual(float(rows(out/"model/wwr.csv")[-1][-1]),0.25)

    def test_invalid_window_area(self):
        (self.src/"north.txt").write_text("0")
        for window in ("",11,-1):
            save(self.src/"walls.csv",facade.FACES,[["w","r",0,0,5,0,2,window]])
            with self.assertRaises(ValueError):
                flow.run(self.src)
            (self.src/"walls.csv").unlink()
        self.assertFalse(any(x.is_dir() for x in self.src.iterdir()))

    def test_zones_no_unconfirmed_merge(self):
        header="room_id name floor space_type system schedule adjacent exposure".split()
        records=[["A","一区","1","办公","1","8-19","B","南"],["B","二区","1","办公","1","8-19","A","南"]]
        for index,value in [(2,"2"),(3,"会议"),(4,"2"),(5,"8-16"),(6,""),(7,""),(7,"南|东")]:
            rs=[r.copy() for r in records]
            rs[1][index]=value
            save(self.src/"zones.csv",header,rs)
            z=rows(flow.run(self.src)/"model/zones.csv")
            self.assertNotEqual(z[0][7],z[1][7])
            (self.src/"zones.csv").unlink()

    def test_shared_walls_removed(self):
        import ezdxf
        doc=ezdxf.new()
        doc.units=4
        model=doc.modelspace()
        for x in (0,5000):
            model.add_lwpolyline([(x,0),(x+5000,0),(x+5000,4000),(x,4000)],
                                 close=True,dxfattribs={"layer":"A-WALL"})
            model.add_text("Office",dxfattribs={"layer":"A-TEXT","insert":(x+1500,2000)})
        doc.saveas(self.src/"plan.dxf")
        dest=flow.run(self.src)
        edges=rows(dest/"model/walls_candidate.csv")
        self.assertEqual(len(edges),6)
        self.assertTrue(all(e[-1]=="" for e in edges))
        self.assertFalse((dest/"model/wwr.csv").exists())
        self.assertEqual(rows(dest/"model/zones_candidate.csv")[0][-2],"R002")

    def test_two_stage(self):
        save(self.src/"zones.csv",["room_id","name"],[["A","南"]])
        before=flow.run(self.src)
        self.assertIn("暂无逐时结果",(before/"dashboard.html").read_text(encoding="utf-8"))
        save(self.src/"cooling.csv",["timestamp","A"],[["2027-03-01 15:00",2]])
        after=flow.run(self.src)
        self.assertTrue((after/"loads/peaks.csv").is_file())
        self.assertFalse((before/"loads").exists())

    def test_peaks_and_zero_heat(self):
        times=["2024-02-29 00:00","2024-02-29 01:00"]
        save(self.src/"cooling.csv",["timestamp","a","b"],[[times[0],10,1],[times[1],0,12]])
        save(self.src/"heating.csv",["timestamp","a","b"],[[times[0],0,0],[times[1],0,0]])
        dest=flow.run(self.src)
        cool,heat=rows(dest/"loads/peaks.csv")
        self.assertEqual(cool[4],times[1])
        self.assertEqual(float(cool[3]),12)
        self.assertAlmostEqual(float(cool[6]),12/22)
        self.assertEqual(heat[6],"")
        self.assertEqual([float(x[4]) for x in rows(dest/"loads/cooling_duration_001.csv")],[12,11])

    def test_old_prep_format(self):
        for stem in ("old","new"):
            save(self.src/(stem+".csv"),["name","area_m2"],[["办公室",20]])
        out=flow.run(self.src)
        self.assertEqual(rows(out/"model/changes.csv")[0][0],"未见变化")
        self.assertFalse((out/"model/zones.csv").exists())

    def test_bad_time_and_units(self):
        save(self.src/"hourly.csv",["timestamp","base_kwh"],[["2025-11-01 00:00",2]])
        for stamp,val in [("01:00",3),("00:00",-1),("00:00",""),("00:00","nan")]:
            save(self.src/"heating.csv",["timestamp","A"],[["2025-11-01 "+stamp,val]])
            with self.assertRaises(ValueError):
                flow.run(self.src)
            (self.src/"heating.csv").unlink()

    def test_batch_isolation(self):
        save(self.src/"hourly.csv",["timestamp","base_kwh"],[["2025-11-01 00:00",1]])
        bad=self.root/"坏文件"
        bad.mkdir()
        save(bad/"air.csv",airloads.INPUT,[["坏湿度",20,130,20,30,102,300]])
        batch,errors=flow.batch(self.root)
        self.assertEqual(errors,1)
        index=rows(batch/"index.csv")
        self.assertEqual(len(index),2)
        self.assertIn("第 2 行",str(index))
        self.assertEqual(len(list(batch.glob("*/dashboard.html"))),1)
        self.assertEqual(len(rows(flow.batch(self.root)[0]/"index.csv")),2)

    def test_untrusted_csv(self):
        save(self.src/"zones.csv",["room_id","name"],[["A","=foo<script>alert(1)</script>"]])
        dest=flow.run(self.src)
        self.assertNotIn("<script>",(dest/"dashboard.html").read_text(encoding="utf-8"))
        self.assertTrue(rows(dest/"model/zones.csv")[0][1].startswith("'="))


if __name__=="__main__":
    unittest.main()
