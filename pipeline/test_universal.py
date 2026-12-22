"""Cross-project geometry and error bounds, without any native simulator."""
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest

import ezdxf
import flow


class Bounds(unittest.TestCase):
    def test_decimal_area_boundaries(self):
        from survey_readback import survey_net_table
        from test_activity import Activity
        with tempfile.TemporaryDirectory() as folder:
            f = Path(folder)/"a.csv"
            dst = f.with_name("joined.csv")
            for base in (12,20):
                for sign in (-1,1):
                    for diff in ("0.0009","0.001","0.0011"):
                        value = str(Decimal(base) + sign * Decimal(diff))
                        valid = diff=="0.0009"
                        for gross,net in ((value,"10"),(str(base),str(Decimal(10)+sign*Decimal(diff)))):
                            with self.subTest(base=base, gross=gross, net=net):
                                dst.unlink(missing_ok=True)
                                f.write_text(f"區名,輪廓 m²,內表面 m²,原生回讀 m²\nR,{gross},10,{net}\n",encoding="utf8")
                                p = {"rooms":{"A":dict(name="A",walls=[],model_area_m2=base)}}
                                try:
                                    survey_net_table(p,{"zone_names":{"A Core":"R"}},f,dst)
                                except ValueError:
                                    self.assertFalse(valid)
                                self.assertEqual(dst.exists(),valid)
                        with self.subTest(base=base,value=value):
                            try:
                                Activity().run_preview(model_area_check=value,model_area_m2=base)
                            except ValueError:
                                self.assertFalse(valid)
                            else:
                                self.assertTrue(valid)

class GenericDrawings(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.path=self.root/"custom.dxf"
        self.doc=ezdxf.new("R2010")
        self.doc.units=6
        self.m=self.doc.modelspace()

    def load(self,config=None):
        import cad_auto
        self.doc.saveas(self.path)
        p={"rooms":{},"issues":[]}
        cad_auto.load(self.path,self.root,p,config or {})
        return json.loads((self.root/"drawing"/"rooms.json").read_text("utf8"))["rooms"]

    def add_level(self,outline,text,names,closed=False,x=0):
        for layer in (outline,text):
            if layer not in self.doc.layers:
                self.doc.layers.add(layer)
        for i,name in enumerate(names):
            a=x+4*i
            ring=[(a,0),(a+4,0),(a+4,4),(a,4)]
            if closed:
                self.m.add_lwpolyline(ring,close=True,dxfattribs={"layer":outline})
            else:
                for start,end in zip(ring,ring[1:]+ring[:1]):
                    self.m.add_line(start,end,dxfattribs={"layer":outline})
            self.m.add_text(name,height=.15,dxfattribs={"layer":text}).set_placement((a+1,2))

    def test_infer_closed(self):
        self.add_level("Q-44","Q-46",["Office","Kitchen"],True)
        self.doc.layers.add("EMPTY-ROOMS")
        self.assertEqual({r["name"] for r in self.load()},{"Office","Kitchen"})

    def test_same_layer_text_and_polylines(self):
        self.add_level("0","0",["Office","Kitchen"],True)
        self.assertEqual({r["name"] for r in self.load()},{"Office","Kitchen"})

    def test_multiple_inferences_stop(self):
        self.add_level("Q-44","Q-46",["Office","Kitchen"],True)
        self.add_level("Q-49","Q-50",["Hall","Bedroom"],True,x=10)
        with self.assertRaisesRegex(ValueError,"layer_roles"):
            self.load()

    def test_same_origin_wall_floors(self):
        self.add_level("L01-WALL","L01-ROOM-NAME",["Office","Hall"])
        self.add_level("L02-WALL","L02-ROOM-NAME",["Bedroom","Bath"])
        found={(r["floor"],r["name"]) for r in self.load()}
        self.assertEqual(found,{("F01","Office"),("F01","Hall"),("F02","Bedroom"),("F02","Bath")})

    def test_role_and_floor_overrides(self):
        self.add_level("Q-A","Q-B",["Office","Hall"])
        self.add_level("Q-C","Q-D",["Bedroom","Bath"])
        result=self.load({"layer_roles":{"Q-A":"wall","Q-C":"wall","Q-B":"label","Q-D":"label"},
                          "layer_floors":{"Q-A":"F01","Q-B":"F01","Q-C":"F02","Q-D":"F02"}})
        self.assertEqual([r["floor"] for r in result],["F01","F01","F02","F02"])
        self.assertEqual(len({r["room_id"] for r in result}),4)

    def test_conflict(self):
        from cad_review import hint
        self.assertEqual(hint({"labels":["Office","WC"]})["use"],"")
        self.assertEqual(hint({"labels":["會議室"],"counts":{"wc":1}})["use"],"")
        self.assertEqual(hint({"labels":["Meeting 03"]})["use"],"會議")

    def test_unaligned(self):
        from cad_drop import build
        self.add_level("L01-ROOMS","L01-ROOM-NAME",["Office","Hall"],True)
        self.add_level("L02-ROOMS","L02-ROOM-NAME",["Bedroom","Bath"],True,x=40)
        self.doc.saveas(self.path)
        dest=build(self.path,self.root/"results")
        self.assertFalse((dest/"model"/"geometry.gem").exists())
        self.assertTrue((dest/"rooms.html").exists())
        for i in (1,2):
            ms=ezdxf.readfile(dest/"model"/f"rooms-{i:02}.dxf").modelspace()
            self.assertEqual(len(ms.query("TEXT")),2)
            self.assertEqual(len(ms.query("LWPOLYLINE")),2)


    def test_id_mapping_conflicts_and_3d(self):
        from cad_drop import build
        self.add_level("L01-WALL","L01-ROOM-NAME",["Office","Hall"])
        self.add_level("L02-WALL","L02-ROOM-NAME",["Bedroom","Bath"])
        self.m.add_text("WC",height=.15,dxfattribs={"layer":"L01-ROOM-NAME"}).set_placement((2,2))
        self.doc.saveas(self.path)
        dest=build(self.path,self.root/"results")
        project=json.loads((dest/"project.json").read_text("utf8"))
        rooms=list(project["rooms"].values())
        self.assertEqual(len(rooms),4)
        for key in ("hb_id","gbxml_id","plan_id"):
            self.assertEqual(len({r[key] for r in rooms}),4)
        conflict=[r for r in rooms if r["cad_hint"]["status"]=="衝突或多名"]
        self.assertEqual(len(conflict),1)
        self.assertFalse(conflict[0]["review"]["space_type"])
        self.assertEqual({r["level_m"] for r in rooms},{0,3})
        self.assertFalse(list((dest/"model"/"draft").glob("*.xml")))
        if "gem" in project["cad_delivery"]:
            self.assertEqual(len({r["gem_id"] for r in rooms}),4)

    def test_openings_with_nested_and_rotated_blocks(self):
        from cad_drop import build
        self.add_level("A-WALL","ROOM-NAME",["Office","Hall"])
        block=self.doc.blocks.new("Swing")
        block.add_arc((0,0),.9,0,90)
        self.m.add_blockref("Swing",(4,1),dxfattribs={"layer":"A-DOOR"})
        sash=self.doc.blocks.new("Sash")
        for y in (-.075,0,.075):
            sash.add_line((0,y),(1.6,y))
        self.m.add_blockref("Sash",(0,1),dxfattribs={"layer":"A-WIND","rotation":90})
        self.m.add_arc((2,2),.7,0,90,dxfattribs={"layer":"FURNITURE"})
        self.doc.saveas(self.path)
        dest=build(self.path,self.root/"results")
        obj=json.loads((dest/"project.json").read_text("utf8"))
        op=obj["cad_openings"]
        self.assertEqual(len(op),2)
        self.assertEqual(sum("peer" in r for r in op),1)
        self.assertEqual(sum(r["type"]=="window" and "model_id" in r for r in op),1)
        self.assertEqual(obj["export"]["openings"],2)
        zones=json.loads((dest/"model/draft/zones.json").read_text("utf8"))
        self.assertEqual(sum(z["windows"] for z in zones),1)
        self.assertEqual(sum(z["doors"] for z in zones),2)
        self.assertTrue((dest/"model"/"openings.csv").exists())

    def test_corner_arc_is_ambiguous(self):
        from cad_drop import build
        self.add_level("A-WALL","ROOM-NAME",["Office","Hall"])
        self.m.add_arc((0,0),.9,0,90,dxfattribs={"layer":"A-DOOR"})
        self.doc.saveas(self.path)
        dest=build(self.path,self.root/"results")
        obj=json.loads((dest/"project.json").read_text("utf8"))
        self.assertNotIn("model_id",obj["cad_openings"][0])
        self.assertEqual(obj["export"]["openings"],0)

    def test_layout_inside_single_insert(self):
        block=self.doc.blocks.new("Sheet")
        for x in (0,4,8):
            block.add_line((x,0),(x,4),dxfattribs={"layer":"MUROS"})
        for y in (0,4):
            block.add_line((0,y),(8,y),dxfattribs={"layer":"MUROS"})
        self.m.add_blockref("Sheet",(12,13))
        rooms=self.load()
        self.assertEqual(len(rooms),2)
        self.assertGreater(min(x for r in rooms for x,y in r["polygon_m"]),11)

    def test_mixed_layer_requires_recognisable_names(self):
        self.add_level("0","0",["Office","Kitchen","Bedroom"])
        self.assertEqual(len(self.load()),3)

    def test_dimension_aware_mixed_labels(self):
        from cad_text import parts
        from cad_review import hint
        for value,expected in [
                ("Bed Room \n12'-6\" x 10'","Bed Room"),
                ("主臥室 3.5 × 4 m","主臥室"),
                ("Kitchen\\P3500X3000","Kitchen"),
                ("Living\nRoom\n4x3 m","Living Room"),
                ("TOILET 4' X 7'","TOILET")]:
            self.assertEqual(parts(value),[expected])
        self.assertEqual(parts("12.5 m²"),["12.5 m2"])
        self.assertEqual(parts("OFFICE 02"),["OFFICE 02"])
        self.assertEqual(hint({"labels":["Bed Room\n3500x3200"]})["use"],"臥室")
        self.assertFalse(hint({"labels":["Kitchen\nOffice"]})["use"])

    def test_numbered_walls_and_unmarked_label_layer(self):
        from cad_auto import role
        self.assertEqual(role("1)Walls"),"wall")
        self.assertEqual(role("ARQ-PAREDES"),"wall")
        self.assertEqual(role("A_Fenster"),"bridge")
        self.assertEqual(role("WINDOW DIMENSION"),"")
        self.add_level("1.WALL","0",["Bedroom","Kitchen","Office"])
        rooms=self.load()
        self.assertEqual({r["name"] for r in rooms},{"Bedroom","Kitchen","Office"})

    def test_mixed_with_dimensions(self):
        self.add_level("0","0",["Bed Room 4x4 m","Kitchen 4x4 m","Living Room 4x4 m"])
        rooms=self.load()
        self.assertEqual({r["name"] for r in rooms},{"Bed Room","Kitchen","Living Room"})
        self.assertTrue(all("cad_raw_labels" in r for r in rooms))
