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