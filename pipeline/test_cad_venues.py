"""International CAD regression cases without third-party source drawings."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import ezdxf
import flow
import cad_auto
import cad_rescue


class VenueTests(unittest.TestCase):
    def test_numbered_layers(self):
        for name in ("02Waende", "2Wände", "003Wall-Core"):
            self.assertEqual(cad_auto.role(name),"wall")
        for name in ("20WALLPAPER", "E-02Waende", "壁ハッチ", "02Waende-Schraffur"):
            self.assertFalse(cad_auto.role(name))
        self.assertEqual(cad_rescue.category("11Raster Ausstellung"),"annotation")
        self.assertEqual(cad_rescue.category("避難経路"),"annotation")

    def test_room_names(self):
        for text in ("第3会議室","事務室","회의실"):
            self.assertTrue(cad_rescue.ROOM.search(text))
        self.assertFalse(cad_rescue.ROOM.search("壁ハッチ"))

    def test_corrupt_insert_does_not_abort_batch(self):
        with TemporaryDirectory() as folder, patch.object(
            cad_rescue, "review", side_effect=ezdxf.DXFStructureError("missing block")
        ):
            info, note = cad_rescue.try_review(Path("bad.dxf"),Path(folder),"未找到可分辨的牆線圖層")
            self.assertIsNone(info)
            self.assertIn("DXFStructureError",note)
