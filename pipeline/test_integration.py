"""Offline contract checks. Fixtures contain no solver output or client data."""
import csv
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import flow
from prep_io import save


def read(p):
    return json.loads(p.read_text(encoding="utf8"))


class Integration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "建模核對"
        self.src.mkdir()

    def put(self, file, data):
        (self.src/file).write_text(json.dumps(data), encoding="utf8")

    def model(self):
        floors, zones = [], []
        for level in ("F01", "F02"):
            room = dict(name=level+" Office", use="辦公", polygon=[[0,0],[4,0],[4,3],[0,3]])
            floors.append(dict(label=level, height=3, rooms=[room]))
            zones.append(dict(room, block=level, area=12))
        self.put("layout.json", dict(floors=floors))
        self.put("zones.json", zones)
        save(self.src/"office-readback.csv",
             "floor,elevation_m,height_m,zones,xml_windows,outline_m2,db_zone_m2".split(","),
             [["F01",0,3,1,0,12,10],["F02",3,3,1,0,12,10]])

    def mismatched(self):
        save(self.src/"rooms.csv", "room_id name area_m2 cooling_kw heating_kw".split(),
             [["R01","Office",30,1,1]])
        save(self.src/"cooling.csv", ["timestamp","R99"], [["2024-01-01 00:00",1]])

    def test_multilevel(self):
        self.model()
        data = read(flow.run(self.src)/"project.json")
        self.assertEqual(len(data["rooms"]), 2)
        self.assertEqual(len(data["area_audit"]), 2)
        self.assertEqual(data["status"], "待复核")

    def test_silent_skip(self):
        self.model()
        save(self.src/"hourly.csv",["timestamp","base_kwh"],[["2024-01-01 00:00",1]])
        dest = flow.run(self.src)
        self.assertTrue((dest/"manifest.csv").is_file())
        self.assertEqual(len(read(dest/"project.json")["rooms"]),2)
        self.assertIn("待复核",(dest/"dashboard.html").read_text(encoding="utf8"))

    def test_id_mismatch(self):
        self.mismatched()
        with self.assertRaisesRegex(ValueError,"R01.*R99|R99.*R01"):
            flow.run(self.src)

    def test_only_dxf(self):
        import ezdxf
        doc = ezdxf.new()
        doc.units = 4
        m = doc.modelspace()
        m.add_lwpolyline([(0,0),(6000,0),(6000,4000),(0,4000)],close=True,
                         dxfattribs={"layer":"A-WALL"})
        m.add_text("Office",dxfattribs={"layer":"A-TEXT","insert":(1000,2000)})
        doc.saveas(self.src/"plan.dxf")
        dest = flow.run(self.src)
        self.assertTrue((dest/"review/room_review.xlsx").exists())
        self.assertEqual(len(read(dest/"project.json")["rooms"]),1)

    def test_mixed_batch(self):
        self.mismatched()
        good = self.root/"good"
        good.mkdir()
        save(good/"hourly.csv",["timestamp","base_kwh"],[["2024-01-01 00:00",1]])
        folder,n = flow.batch(self.root)
        self.assertEqual(n,1)
        self.assertEqual(len(list(folder.glob("*/dashboard.html"))),1)
        self.assertIn("R99",(folder/"index.csv").read_text(encoding="utf-8-sig"))

    def test_explicit_annual_clock(self):
        save(self.src/"cooling.csv",["月","日","時(1–24,該小時結束)","R1 (W)","R2 [kW]"],
             [[2,29,24,2000,1],[3,1,1,1000,0]])
        with self.assertRaisesRegex(ValueError,"年份"):
            flow.run(self.src)
        (self.src/"year.txt").write_text("2023")
        with self.assertRaisesRegex(ValueError,"日期|年月"):
            flow.run(self.src)
        (self.src/"year.txt").write_text("2024")
        out=flow.run(self.src)
        self.assertIn("2024-02-29 23:00",(out/"dashboard.html").read_text(encoding="utf8"))
        self.assertIn("3.0",(out/"loads/peaks.csv").read_text(encoding="utf-8-sig"))

    def test_electricity_units(self):
        self.put("settings.json",{"columns":{"hourly.csv":{"Meter (J)":"base_kwh"}}})
        (self.src/"year.txt").write_text("2025")
        save(self.src/"hourly.csv",["月","日","時(1–24,該小時結束)","Meter (J)"],[[1,1,1,3600000]])
        data=read(flow.run(self.src)/"project.json")
        self.assertEqual(data["conversions"][0][3],"base_kwh")
        with (self.src/"hourly.csv").open("a",encoding="utf8") as f:
            f.write("1,1,1,3600\n")
        with self.assertRaises(ValueError):
            flow.run(self.src)

    def test_names_repeat_and_geometry_conflicts(self):
        self.model()
        src=self.src/"layout.json"
        layout=read(src)
        layout["floors"][0]["rooms"][0]["polygon"][1][0]=6
        self.put("layout.json",layout)
        with self.assertRaisesRegex(ValueError,"冲突"):
            flow.run(self.src)
        (self.src/"zones.json").unlink()
        (self.src/"office-readback.csv").unlink()
        for f in layout["floors"]:
            f["rooms"][0].update(name="会议室",room_id="R01")
        self.put("layout.json",layout)
        data=read(flow.run(self.src)/"project.json")
        self.assertEqual(set(data["rooms"]),{"F01/R01","F02/R01"})

    def test_zone_series_counted_once(self):
        save(self.src/"zones.csv",["room_id","zone_id","name","system"],
             [["A","Z","room 1","S"],["B","Z","room 2","S"]])
        save(self.src/"cooling.csv",["timestamp","Z"],[["2026-01-01 00:00",2]])
        with (flow.run(self.src)/"loads/peaks.csv").open(encoding="utf-8-sig") as f:
            self.assertEqual([float(r[3]) for r in list(csv.reader(f))[1:]],[2,2])

    def test_decisions_recalculate_and_expire(self):
        import openpyxl
        save(self.src/"lpd.csv",["space_type","keywords","lpd_w_per_ft2"],[["Test","meeting",1]])
        save(self.src/"oa.csv",["space_type","rp_cfm_per_person","ra_cfm_per_ft2","default_people_per_1000ft2"],
             [["Test",5,.06,10]])
        save(self.src/"rooms.csv",["room_id","name","area_m2","people","space_type"],
             [["R1","Meeting",30,3,"Test"],["R2","Meeting",50,5,"Test"]])
        save(self.src/"air.csv","case outdoor_c outdoor_rh indoor_c indoor_rh pressure_kpa room_id".split(),
             [["A",32,60,25,45,101.325,"R1"]])
        first=flow.run(self.src)
        book=openpyxl.load_workbook(first/"review/room_review.xlsx")
        book["人工确认"]["E2"]=10
        patch=self.root/"确认.xlsx"
        book.save(patch)
        book.close()
        def oa(path):
            return [r["review"]["voz_l_s"] for r in read(path/"project.json")["rooms"].values()]
        a=oa(first)
        second=flow.run(self.src,decisions=patch)
        b=oa(second)
        with (second/"model/fresh_air.csv").open(encoding="utf-8-sig") as f:
            self.assertAlmostEqual(float(list(csv.reader(f))[1][1]),b[0]*3.6)
        self.assertGreater(b[0],a[0])
        self.assertEqual(a[1],b[1])
        self.assertEqual(oa(first),a)
        (self.src/"rooms.csv").write_bytes((self.src/"rooms.csv").read_bytes().replace(b",30,",b",35,"))
        with self.assertRaisesRegex(ValueError,"原始数据"):
            flow.run(self.src,decisions=patch)

    def test_unrecognized_file_is_visible(self):
        self.model()
        self.put("opaque.json",{"other":[]})
        data=read(flow.run(self.src)/"project.json")
        self.assertEqual(data["files"]["opaque.json"][4],"未识别")
        self.assertEqual(data["status"],"待复核")

    def test_courtyard_candidates(self):
        self.put("rooms.json",{"rooms":[dict(name="A",polygon_m=[[0,0],[8,0],[8,8],[0,8]],
                  holes_m=[[[1,1],[2,1],[2,2],[1,2]]])]})
        data=read(flow.run(self.src)/"project.json")
        self.assertEqual(data["candidate_segments"],8)
        self.assertAlmostEqual(data["rooms"]["R001"]["model_area_m2"],63)

    def test_handles_do_not_guess(self):
        self.model()
        self.put("handles.json",{"120":{"zone":"R01","block":"F01"}})
        with self.assertRaisesRegex(ValueError,"R01"):
            flow.run(self.src)

    def test_approved_single_geometry(self):
        self.put("plan.json",{"rooms":[dict(name="A",polygon_m=[[0,0],[8,0],[8,8],[0,8]])]})
        self.put("settings.json",{"gbxml":True,"single_floor":{"height_m":3.3,"wwr":.25}})
        (self.src/"north.txt").write_text("0")
        output=flow.run(self.src)
        data=read(output/"project.json")
        self.assertTrue((output/"model/wwr.csv").exists())
        self.assertEqual(data["export"]["spaces"],1)
        self.assertAlmostEqual(data["facade_totals"][2],.25,places=4)

    def test_walls_not_deducted_twice(self):
        from unittest.mock import patch
        from xml.etree import ElementTree as ET
        import boundary
        xml=ET.fromstring('<Root><Zone><Body><Attributes><Attribute key="Title">A</Attribute>'
                           '</Attributes><Surfaces><Surface type="Floor" area="12"/></Surfaces>'
                           '</Body></Zone></Root>')
        def assembly(t):
            return {"NumberLayers":"1","Mat 1":"mat","Thick 1":t,"Thickness":t,
                    "Name":"wall","Id":"W","U-Value":"0.4"}
        structures={"WallConstr":assembly(.3),"InternalWallConstr":assembly(.2)}
        room=dict(polygon_m=[[0,0],[4,0],[4,3],[0,3]],floor="F01",
                  walls=[[0,0,4,0,3,0],[4,0,4,3,3,0]],net_m2=3.6*2.6)
        project=dict(project="Fixture",rooms={"A":room},native=True,hb_source="model.hbjson",
                     files={},area_audit=[])
        with patch.object(boundary,"assemblies",return_value=(xml,structures)), patch.object(boundary,"thermal"):
            boundary.run(Path("case.dsb.xml"),self.src,self.src,project)
        self.assertAlmostEqual(project["boundary"]["sums"][-1],0)
        self.assertAlmostEqual(project["boundary"]["sums"][3],.3*(4+3)-.3**2)

    def new_list(self, zoned=False):
        header="room_id name area_m2".split()
        rows=[["R01","Office",20],["R02","Meeting",30]]
        if zoned:
            header.append("zone_id")
            for row in rows:
                row.append("Z1")
        save(self.src/"new.csv",header,rows)
        return header,rows

    def test_new_missing_load(self):
        self.new_list()
        for file in ("cooling.csv","heating.csv"):
            with self.subTest(file=file):
                save(self.src/file,["timestamp","R01"],[["2025-01-01 00:00",16]])
                with self.assertRaisesRegex(ValueError,file+r".*缺.*R02"):
                    flow.run(self.src)
                (self.src/file).unlink()
        self.assertFalse(list(self.src.glob("review-*")))

    def test_new_conflicts_with_rooms(self):
        header,rows=self.new_list()
        rows[1][0]="R03"
        save(self.src/"rooms.csv",header,rows)
        with self.assertRaisesRegex(ValueError,"new.csv.*R02.*rooms.csv.*R03"):
            flow.run(self.src)

    def test_new_with_permuted_ids(self):
        header,rows=self.new_list()
        first=read(flow.run(self.src)/"project.json")
        self.assertEqual(set(first["rooms"]),{"R01","R02"})
        self.assertEqual(first["files"]["new.csv"][3],"model/zones.csv")
        save(self.src/"rooms.csv",header,rows[::-1])
        save(self.src/"cooling.csv",["timestamp","R02","R01"],[["2025-01-01 00:00",7,16]])
        dest=flow.run(self.src)
        data=read(dest/"project.json")
        self.assertIn("new.csv",data["rooms"]["R02"]["sources"])
        with (dest/"loads/peaks.csv").open(encoding="utf-8-sig") as stream:
            self.assertEqual(float(list(csv.reader(stream))[1][3]),23)

    def test_new_zone_and_extra(self):
        self.new_list(zoned=True)
        save(self.src/"heating.csv",["timestamp","Z1","Z9"],[["2025-01-01 00:00",10,7]])
        with self.assertRaisesRegex(ValueError,"heating.csv.*Z9"):
            flow.run(self.src)
        (self.src/"heating.csv").unlink()
        save(self.src/"heating.csv",["timestamp","Z1"],[["2025-01-01 00:00",10]])
        dest=flow.run(self.src)
        self.assertEqual(len(read(dest/"project.json")["rooms"]),2)
        with (dest/"loads/room_peaks.csv").open(encoding="utf-8-sig") as stream:
            self.assertEqual([r[1] for r in list(csv.reader(stream))[1:]],["Z1"])

    def test_new_revision_only(self):
        save(self.src/"old.csv",["name","area_m2"],[["Office",20]])
        save(self.src/"new.csv",["name","area_m2"],[["Meeting",30],["Lobby",11]])
        data=read(flow.run(self.src)/"project.json")
        self.assertEqual(data["files"]["new.csv"][3:5],["model/changes.csv","完成"])
        self.assertEqual(data["files"]["new.csv"][2],"版本比对")

    def test_new_bad_batch_cli(self):
        import subprocess
        self.new_list()
        save(self.src/"cooling.csv",["timestamp","R01"],[["2025-01-01 00:00",16]])
        ok=self.root/"valid"
        ok.mkdir()
        save(ok/"new.csv",["room_id","name","area_m2"],[["R05","Office",20]])
        result=subprocess.run([sys.executable,flow.__file__,self.root,"--batch","--out",self.root/"_out"],
                              capture_output=True)
        self.assertEqual(result.returncode,1)
        folder=next((self.root/"_out").glob("batch-*"))
        self.assertEqual(len(list(folder.glob("*/dashboard.html"))),1)
        self.assertIn("R02",(folder/"index.csv").read_text(encoding="utf-8-sig"))

    def test_system_assignment_is_order_independent(self):
        rows=[["R01","Office",20,"R02","S1"],["R02","Meeting",30,"Z2","S2"]]
        for kinds in (("cooling",),("heating",),("cooling","heating")):
            for order in (1,-1):
                for columns in (1,-1):
                    with self.subTest(kinds=kinds,order=order,columns=columns):
                        self.src=self.root/f"{kinds[0]}-{len(kinds)}-{order}-{columns}"
                        self.src.mkdir()
                        save(self.src/"new.csv","room_id name area_m2 zone_id system".split(),rows[::order])
                        expected={}
                        for i,kind in enumerate(kinds):
                            step=columns if not i else -columns
                            save(self.src/(kind+".csv"),["timestamp",*["R02","Z2"][::step]],
                                 [["2025-01-01 00:00",*[16,7][::step]]])
                            label={"cooling":"冷","heating":"热"}[kind]
                            expected.update({(label,"系统 S1"):16,(label,"系统 S2"):7,(label,"全部输入房间"):23})
                        with (flow.run(self.src)/"loads/peaks.csv").open(encoding="utf-8-sig") as stream:
                            result=list(csv.reader(stream))[1:]
                        self.assertEqual({(r[0],r[1]):float(r[3]) for r in result},expected)
                        self.assertEqual(len(result),len(expected))


    def test_ambiguous_system_ids(self):
        rows=[["R01","Office",20,"R02","S1"],["R02","Meeting",30,"R01","S2"]]
        save(self.src/"new.csv","room_id name area_m2 zone_id system".split(),rows)
        for name in ("cooling.csv","heating.csv"):
            save(self.src/name,["timestamp","R02","R01"],[["2025-01-01 00:00",16,7]])
            with self.assertRaisesRegex(ValueError,name+".*歧义"):
                flow.run(self.src)
            (self.src/name).unlink()
        self.assertFalse(list(self.src.glob("review-*")))

    def test_shared_zone_cannot_mix_systems(self):
        save(self.src/"new.csv","room_id name area_m2 zone_id system".split(),
             [["R01","Office",20,"Z","S1"],["R02","Meeting",30,"Z","S2"]])
        save(self.src/"cooling.csv",["timestamp","Z"],[["2025-01-01 00:00",16]])
        with self.assertRaisesRegex(ValueError,"跨空调系统"):
            flow.run(self.src)