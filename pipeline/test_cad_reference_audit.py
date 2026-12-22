import json
import unittest

from cad_reference_audit import smoke


class AuditTests(unittest.TestCase):
    def test_wall_field_order_and_truncation(self):
        for r in [dict(id=7,start=[1,2],end=[1,2]),dict(start=[1,2],end=[1,2],id=7)]:
            s=json.dumps({"walls":[r]})
            for text,full in [(s,True),(s[:-2]+', {"id":8, "start":',False)]:
                audit=smoke(text)
                self.assertEqual(audit["json_valid"],full)
                self.assertEqual(audit["complete_segments"],1)
                self.assertEqual(audit["zero_length"],[7])
                self.assertEqual(audit["truncated_segment"],not full)

    def test_only_root_walls(self):
        fake=dict(id="ignored",start=[2,3],end=[2,3])
        good=dict(start=[0,1],note='escaped " and \\' + json.dumps(fake),end=[2,0],id=8)
        s=json.dumps(dict(note=json.dumps({"walls":[fake]}),metadata=fake,walls=[good]))
        for text in (s,s[:-2],s[:-2]+',{"start":[2',"\x60\x60\x60json\n"+s+"\n\x60\x60\x60"):
            audit=smoke(text)
            self.assertEqual(audit["complete_segments"],1)
            self.assertFalse(audit["zero_length"])