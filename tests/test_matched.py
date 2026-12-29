"""The bed picture bent to the laser. Synthetic pictures only."""
from io import BytesIO
import unittest

from laserbox.connect import matched

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None


class Beam:
    calibrated, thickness_range = True, (3.0, 3.0)

    def __init__(self):
        self.asked = set()

    def bed_to_photo(self, x, y, thickness):
        self.asked.add(thickness)
        return x - 5 * x / 490, y + 2            # up to 5 mm short on the right, 2 mm low


@unittest.skipIf(Image is None, "needs Pillow")
class MatchedTest(unittest.TestCase):
    def picture(self):
        photo = Image.new("RGB", (1960, 1160), "white")
        x, y = Beam().bed_to_photo(400, 100, 3)
        ImageDraw.Draw(photo).rectangle([x*4 - 3, y*4 - 3, x*4 + 3, y*4 + 3], fill="black")
        buf = BytesIO()
        photo.save(buf, "JPEG", quality=95)
        return buf.getvalue()

    def test_a_mark_moves_to_where_it_was_burned(self):
        beam = Beam()
        out = Image.open(BytesIO(matched.bend(self.picture(), beam, 6.0))).convert("L")
        self.assertEqual(out.size, (1960, 1160))
        # The edge of the picture is empty where the camera saw nothing, so look near the mark.
        left, top, right, bottom = out.crop((1500, 300, 1700, 500)).point(lambda v: 255 if v < 128 else 0).getbbox()
        self.assertAlmostEqual((1500 + (left + right - 1) / 2) / 4, 400, delta=.3)      # one pixel is 0.25 mm
        self.assertAlmostEqual((300 + (top + bottom - 1) / 2) / 4, 100, delta=.3)      # one pixel is 0.25 mm
        self.assertEqual(beam.asked, {3.0})      # another height uses the nearest measured one

    def test_nothing_changes_without_a_measurement(self):
        beam = Beam()
        beam.calibrated = False
        self.assertEqual(matched.bend(b"same bytes", beam, 3.0), b"same bytes")


if __name__ == "__main__":
    unittest.main()
