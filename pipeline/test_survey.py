"""Small synthetic entities for the measured-plan path. No external drawings."""
import unittest
import ezdxf
from shapely.geometry import LineString, Point, box
import flow  # configure the same internal module paths as the CLI
import survey


class Survey(unittest.TestCase):
    def plans(self):
        doc=ezdxf.new()
        doc.units=6
        model=doc.modelspace()
        for title,x,y in (("Ground floor",0,0),("First floor",35,0),("Mezzanine",35,24)):
            model.add_text(title,dxfattribs={"insert":(x,y-2)})
            model.add_text("match point",dxfattribs={"insert":(x+1,y)})
            model.add_circle((x,y),.15)
            model.add_line((x-.5,y),(x+.5,y))
            model.add_line((x,y-.5),(x,y+.5))
            model.add_lwpolyline([(x,y),(x+12,y),(x+12,y+8),(x,y+8)],
                                 close=True,dxfattribs={"layer":"company-cutline"})
        return doc

    def test_crosshair_and_gutters(self):
        doc=self.plans()
        groups=survey.separate(doc)
        self.assertEqual(set(groups),{"G","L1","M"})
        self.assertEqual(groups["M"]["center"].coords[0],(35,24))
        self.assertEqual(groups["G"]["extent"].area,96)
        doc.units=4
        with self.assertRaisesRegex(ValueError,"米制"):
            survey.separate(doc)

    def test_ambiguous_or_missing_label(self):
        doc=self.plans()
        doc.modelspace().add_text("First floor")
        with self.assertRaisesRegex(ValueError,"唯一"):
            survey.separate(doc)
        doc=self.plans()
        msp=doc.modelspace()
        msp.delete_entity(msp.query("CIRCLE")[0])
        with self.assertRaisesRegex(ValueError,"唯一"):
            survey.separate(doc)

    def test_entities_cross_gutter(self):
        with self.assertRaisesRegex(ValueError,"空白"):
            survey.groups([("cutline","a",LineString([(0,0),(4,3)])),
                           ("cutline","b",LineString([(1,2),(8,6)]))],2)

    def test_reveals_and_return(self):
        edges=[[(0,0),(2,0)],[(2,.2),(0,.2)],[(0,0),(0,2)],[(3,0),(5,0)]]
        group=[("windows",str(i),LineString(p)) for i,p in enumerate(edges)]
        result=list(survey.spans(dict(group=group)))
        self.assertEqual([r[1] for r in result],[["0","1"],["2"],["3"]])

    def test_roof_requires_evidence(self):
        sheet=dict(labels=[("flat roof",Point(5,1))],group=[])
        with self.assertRaisesRegex(ValueError,"平屋面"):
            survey.crop_roof(sheet,box(0,0,10,10))
        sheet["group"].append(("windows","a",LineString([(0,2),(6,2)])))
        self.assertAlmostEqual(survey.crop_roof(sheet,box(0,0,10,10)).area,80)
        sheet["labels"].append(("lift",Point(3,1)))
        with self.assertRaisesRegex(ValueError,"平屋面"):
            survey.crop_roof(sheet,box(0,0,10,10))

    def test_mezzanine_keeps_side_lines(self):
        # 5 cm between the measured edge and the facade. No radial widening.
        poly=box(2,1,9.95,4)
        _,fit=survey.mezzanine_cut(poly,box(0,0,10,10))
        self.assertAlmostEqual(fit.area,24)
        self.assertAlmostEqual(fit.symmetric_difference(poly).area,.15)
        self.assertEqual(fit.bounds,(2,1,10,4))
        with self.assertRaisesRegex(ValueError,"紧邻"):
            survey.mezzanine_cut(box(2,1,9,4),box(0,0,10,10))

    def test_internal_door_requires_two_connected_sides(self):
        from partitions import detect
        walls=[("cutline","left",[(5,0),(5,4)]),("cutline","right",[(5,5),(5,10)])]
        door=dict(type="door",ends=[(5,4),(5,5)])
        faces=detect("G",box(0,0,10,10),walls,[door])
        self.assertEqual(len(faces),2)
        self.assertEqual(len(set(door["cells"])),2)
        # Removing one wall allows circulation around the end.
        self.assertEqual(detect("G",box(0,0,10,10),walls[:1],[door]),[])
        self.assertFalse(door["cells"])

    def test_gap_supported_by_label(self):
        from partitions import sliding
        s=dict(group=[("cutline","A",LineString([(0,0),(5,0)])),
                      ("cutline","B",LineString([(8,0),(12,0)]))])
        self.assertEqual(list(sliding(s)),[])
        s["labels"]=[("sliding door",Point(5,.5))]
        door,=sliding(s)
        self.assertAlmostEqual(door[2].length,3)
        s["group"].append(("cutline","C",LineString([(5,0),(8,0)])))
        self.assertEqual(list(sliding(s)),[])

    def test_paired_doors_once_and_both_spaces(self):
        from partitions import check_openings
        from xml.etree import ElementTree as ET
        xml=('<r><Surface><AdjacentSpaceId spaceIdRef="A"/><AdjacentSpaceId spaceIdRef="B"/>'
             '<Opening id="door_back" openingType="NonSlidingDoor"/></Surface></r>')
        rows=[dict(type="slider",model_id="door",host="a",peer="b")]
        mapping={"a":"A","b":"B"}
        result,n=check_openings(ET.fromstring(xml),xml,rows,mapping,2)
        self.assertEqual(n,1)
        self.assertIn('openingType="SlidingDoor"',result)
        with self.assertRaisesRegex(ValueError,"面数"):
            check_openings(ET.fromstring(xml),xml,rows,mapping,1)
        with self.assertRaisesRegex(ValueError,"相邻"):
            check_openings(ET.fromstring(xml),xml,rows,dict(mapping,b="C"),2)


class RoomSubdivision(unittest.TestCase):
    def test_shared_edge_and_door(self):
        import survey_rooms
        plan=box(0,0,10,8)
        cells={"left":box(.2,.2,4.8,7.8),"right":box(5.2,.2,9.8,7.8)}
        d=dict(ends=[(5,3),(5,4)],width=1,cells=["right","left"])
        result=survey_rooms.divide(plan,cells,[d])
        left,right=result["left"],result["right"]
        self.assertAlmostEqual(left.area+right.area,plan.area)
        self.assertAlmostEqual(left.intersection(right).area,0)
        shared=left.boundary.intersection(right.boundary)
        self.assertTrue(shared.buffer(.01).covers(LineString(d["ends"])))

    def test_ambiguous_drawing_does_not_create_rooms(self):
        import survey_rooms
        with self.assertRaisesRegex(ValueError,"两个"):
            survey_rooms.refine("L1",[("cutline","a",[(0,0),(5,0)])],[],{1:box(0,0,5,4)})

    def test_mezzanine_kept_as_one_local_space(self):
        import survey_rooms
        p=box(1,2,5,6)
        result=survey_rooms.refine("M",[("cutline","a",[(1,2),(5,2)])],[],{1:p})
        self.assertEqual(set(result),{"M_C01"})
        self.assertTrue(result["M_C01"].equals(p))

    def test_reexport_requires_both_geometry_and_openings(self):
        import survey_readback
        from pathlib import Path
        from tempfile import TemporaryDirectory
        xml=('<Root><Zone><Body><Attributes><Attribute key="Title">Room1</Attribute></Attributes>'
             '<Vertices><Point3D>0;0;0</Point3D><Point3D>3;2;3</Point3D></Vertices>'
             '<Opening type="Door"><Polygon><Vertices><Point3D>0;0;0</Point3D>'
             '<Point3D>0;0;2</Point3D><Point3D>0;1;2</Point3D></Vertices></Polygon></Opening>'
             '</Body></Zone></Root>')
        with TemporaryDirectory() as folder:
            a,b=Path(folder)/"a.xml",Path(folder)/"b.xml"
            a.write_text(xml)
            b.write_text(xml.replace("Room1","G"))
            result=survey_readback.compare_xml(a,b)
            self.assertEqual(result["zone_names"],{"Room1":"G"})
            self.assertEqual(result["faces"],{"Door":1})
            b.write_text(xml.replace("0;1;2","0;1.1;2"))
            with self.assertRaisesRegex(ValueError,"偏差"):
                survey_readback.compare_xml(a,b)

            # In native exports a single default zone can use the block title.
            inherited=xml.replace("<Root>",'<Root><BuildingBlock><Attributes><Attribute key="Title">M</Attribute></Attributes>').replace("</Root>","</BuildingBlock></Root>")
            b.write_text(inherited.replace('<Attribute key="Title">Room1</Attribute>',""))
            self.assertEqual(survey_readback.compare_xml(a,b)["zone_names"],{"Room1":"M"})
