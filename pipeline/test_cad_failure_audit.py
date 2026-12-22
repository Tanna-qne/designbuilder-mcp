import unittest
from cad_failure_audit import features, stage


class FailureTests(unittest.TestCase):
    def test_stage(self):
        self.assertEqual(stage("No walls detected. Check --wall"), "walls")
        self.assertEqual(stage("Room 129 split or lost during wall matching"), "boundary")
        self.assertEqual(stage("未生成草模。 混合圖層無法分離至少三個已命名的空間"), "mixed")
        self.assertEqual(stage("dwg failed"), "unknown")

    def test_zero_is_not_no_layers(self):
        self.assertFalse(features([])["zero"])
        self.assertFalse(features([])["few"])
        result = features([dict(layer="0", linework=4, role=""),
                           dict(layer="A-WALL", linework=1, role="wall"),
                           dict(layer="T", TEXT=12, role="label")])
        self.assertTrue(result["named_wall"])
        self.assertTrue(result["text"])
        self.assertTrue(result["dominant"])
        self.assertEqual(result["share"], .8)
        self.assertTrue(result["few"])

    def test_services_independent_of_walls(self):
        result = features([dict(layer="Light load wiring", linework=2, role="")])
        self.assertTrue(result["services"])
        self.assertFalse(result["named_wall"])
