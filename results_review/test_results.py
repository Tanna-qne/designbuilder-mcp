from datetime import datetime, timedelta
from pathlib import Path
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analysis_core import analyze
from review_results import run
from report import X, C


class Review(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def put(self, filename, body):
        (self.folder/filename).write_text(body, encoding="utf-8-sig")

    def test_year_and_cached_results(self):
        book = run(out=self.folder)
        data = analyze(book.parent/"input")
        self.assertIn("8760", data["period"])
        self.assertEqual(sum(r[3] for r in data["rooms"]),600)
        self.assertEqual([r[1] for r in data["alerts"]], [4612,4613,5341])
        self.assertAlmostEqual(data["cases"][0][1],80643.541)
        self.assertAlmostEqual(sum(r[1] for r in data["monthly"]),80643.541)
        self.assertAlmostEqual(data["cases"][1][2],5218)
        self.assertLess(data["cases"][3][3],0)
        self.assertAlmostEqual(data["rooms"][2][6],380)
        self.assertIn("偏高",data["rooms"][2][-1])
        self.assertIn("冷负荷缺失",data["rooms"][-1][-1])
        self.assertIn("热负荷为零",data["rooms"][-1][-1])
        with ZipFile(book) as z:
            self.assertIsNone(z.testzip())
            for name in z.namelist():
                if name.endswith(".xml"):
                    ET.fromstring(z.read(name))
            sheet = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
            rate = sheet.find(f".//{X}c[@r='E11']")
            self.assertIn("D11",rate.findtext(X+"f"))
            self.assertAlmostEqual(float(rate.findtext(X+"v")),data["cases"][-1][3])
            for n,key,idx in [(1,"monthly",1),(2,"weather",2)]:
                chart = ET.fromstring(z.read(f"xl/drawings/charts/chart{n}.xml"))
                pts = chart.findall(f".//{C}numCache/{C}pt")
                self.assertEqual(len(pts),12)
                self.assertAlmostEqual(float(pts[-1].findtext(C+"v")),data[key][-1][idx])
        self.assertNotEqual(run(book.parent/"input"),book)
        self.assertTrue(book.exists())

    def test_zero_and_absent_schedule(self):
        self.put("hourly.csv","timestamp,base_kwh,X_kwh\n2024-01-01 00:00,0,2\n")
        data = analyze(self.folder)
        self.assertIsNone(data["monthly"][0][2])
        self.assertIsNone(data["cases"][1][3])
        self.assertIn("部分",data["period"])
        with ZipFile(run(self.folder)) as z:
            self.assertIn(b"n.a.",z.read("xl/worksheets/sheet1.xml"))
            self.assertIn(b"$C$8:$C$8",z.read("xl/drawings/charts/chart1.xml"))
            self.assertNotIn(b"$D$19",z.read("xl/drawings/charts/chart2.xml"))

    def test_reject_unusable_hourly(self):
        for row in ["00:00,1","02:00,1","01:10,2","01:00,NaN","01:00,-2","01:00,","01:00,inf"]:
            with self.subTest(row=row):
                self.put("hourly.csv","timestamp,base_kwh\n2025-04-01 00:00,2\n2025-04-01 "+row)
                with self.assertRaises(ValueError):
                    analyze(self.folder)

    def test_input_checks(self):
        for data in ["timestamp,base_kwh,base_kwh\n2025-01-01 00:00,2,2",
                     "timestamp,base_kwh,occupied\n2025-01-01 00:00,1,Y",
                     "timestamp,base_kwh\n\n2025-01-01 00:00,1",
                     "timestamp,base_kwh,X_kw\n2025-01-01 00:00,1,1"]:
            self.put("hourly.csv",data)
            with self.assertRaises(ValueError):
                analyze(self.folder)

    def test_custom_rule_and_peers(self):
        header = "room_id,name,space_type,area_m2,cooling_kw,heating_kw\n"
        lines = "A,one,O,10,1,1\nB,two,O,10,1,1\nC,three,O,10,0.2,1\n"
        self.put("rooms.csv",header+lines)
        self.assertIn("同类",analyze(self.folder)["rooms"][2][-1])
        self.put("limits.json",'{"cooling_w_m2": 95}')
        self.assertIn("偏高",analyze(self.folder)["rooms"][0][-1])
        for line in ["A,dup,O,1,1,1","D,zero,O,0,1,1"]:
            self.put("rooms.csv",header+lines+line)
            with self.assertRaises(ValueError):
                analyze(self.folder)
        self.put("limits.json",'{"unknown": 1}')
        with self.assertRaisesRegex(ValueError,"未知"):
            analyze(self.folder)

    def test_dangerous_label_is_text(self):
        self.put("rooms.csv","room_id,name,area_m2,cooling_kw,heating_kw\nA,=1+2,10,1,1\n")
        path = run(self.folder)
        self.assertIn("'=1+2",(path.parent/"房间负荷.csv").read_text(encoding="utf-8-sig"))
        with ZipFile(path) as z:
            sheet = ET.fromstring(z.read("xl/worksheets/sheet4.xml"))
            self.assertEqual(sheet.find(f".//{X}c[@r='C8']").get("t"),"inlineStr")

    def test_weather_leap_day(self):
        begin = datetime(2024,2,29)
        rows = [f"{begin+timedelta(hours=h):%Y-%m-%d %H:%M},{10 if h<24 else 30},80\n"
                for h in range(48)]
        header = "timestamp,dry_bulb_c,rh_pct\n"
        self.put("weather.csv",header+"".join(rows))
        weather = analyze(self.folder)["weather"]
        self.assertEqual(weather[0][-3:],[24,8,0])
        self.assertEqual(weather[1][-3:],[24,0,4])
        self.put("hourly.csv","timestamp,base_kwh\n2024-02-29 00:00,2\n")
        with self.assertRaisesRegex(ValueError,"时间范围"):
            analyze(self.folder)
        self.put("weather.csv",header+"".join(rows[:-1]))
        with self.assertRaisesRegex(ValueError,"不足"):
            analyze(self.folder)


if __name__ == "__main__":
    unittest.main()
