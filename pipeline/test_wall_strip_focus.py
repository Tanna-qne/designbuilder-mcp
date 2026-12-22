import unittest
from PIL import Image, ImageDraw
from wall_strip_focus import focus_view


class FocusTests(unittest.TestCase):
    def test_input_only_orientation_and_reversal(self):
        im = Image.new('L',(110,110),255)
        ImageDraw.Draw(im).line((12,57,87,57),fill=9,width=3)
        ends = ((12,57),(87,57))
        normal = focus_view(im,ends)
        rotated = focus_view(im.transpose(Image.Transpose.TRANSPOSE),((57,12),(57,87)))
        self.assertEqual(normal.tobytes(),rotated.tobytes())
        self.assertEqual(normal.tobytes(),focus_view(im,ends[::-1]).tobytes())
        self.assertTrue(all(normal.getpixel((x,84))==(9,9,9) for x in range(28,308)))
        self.assertEqual(focus_view(im,((12,74),(87,74))).getpixel((144,84)),(255,255,255))

    def test_invalid_and_edge(self):
        im = Image.new('L',(50,50),255)
        for pts in [((0,0),(0,0)),((0,0),(1,1)),((0,1),(50,1))]:
            with self.assertRaises(ValueError):
                focus_view(im,pts)
        self.assertEqual(focus_view(im,((0,0),(49,0))).getpixel((100,0)),(255,255,255))