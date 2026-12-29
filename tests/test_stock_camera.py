"""The stock view is a desktop projection over synthetic camera data."""
from io import BytesIO
import math
import unittest
from unittest.mock import Mock

from laserbox.camera import CameraError
from laserbox.connect.cameras import CameraFeeds
from laserbox.connect.device import Offline, jpeg_size
from laserbox.grid_camera import GridCamera
from laserbox.stock_camera import StockPlane, SIZE

try:
    from PIL import Image
except ImportError:
    Image = None


def fixture():
    return {"type":"second", "focus":3,
            "points":[[{"x":200+40*i, "y":300+40*j} for i in range(50)] for j in range(30)]}


class StockCameraTests(unittest.TestCase):
    def setUp(self):
        self.grid = GridCamera.from_dict(fixture())

    def test_nominal_plane_and_outer_corners(self):
        plane = StockPlane(self.grid)
        for x,y in [(0,0),(490,290),(30,235.5),(489.99,5.1),(150,130)]:
            self.assertLess(math.dist(plane.sensor_pixel(x,y),(200+4*x,300+4*y)),1e-9)
        self.assertEqual(self.grid.grid_id,plane.grid_id)
        self.assertEqual(plane.nodes,self.grid.points)

    def test_projective_mapping_on_non_parallelogram(self):
        source=fixture()
        source["points"][1][1]["x"]=250
        plane=StockPlane(GridCamera.from_dict(source))
        # The intersection of diagonals is the projection of the square centre.
        # The trapezoid has widths of 40 and 50, so the fraction is 4/9.
        self.assertLess(math.dist(plane.sensor_pixel(5,5),(200+50*4/9,300+40*4/9)),1e-9)
        self.assertEqual(plane.sensor_pixel(10,10),(250,340))

    def test_height_adjustment_preserves_input(self):
        low, high=StockPlane(self.grid,0), StockPlane(self.grid,10)
        for idx in ((0,0),(49,0),(0,29),(49,29)):
            i,j=idx
            self.assertLess(math.dist(low.nodes[j][i],(1220,920)),math.dist(high.nodes[j][i],(1220,920)))
        self.assertEqual(self.grid.points[0][0],(200,300))
        self.assertEqual(StockPlane(self.grid,3).nodes,self.grid.points)

    def test_no_extrapolation_invalid_height_missing_focus_or_other_sensor(self):
        for value in (False, -1, "3", 22, None, math.nan, math.inf):
            with self.assertRaises(CameraError):
                StockPlane(self.grid, value)
        plane=StockPlane(self.grid)
        for x,y in [(-.1,0),(491,0),(0,290.01),(0,None)]:
            with self.assertRaises(CameraError):
                plane.sensor_pixel(x,y)
        with self.assertRaises(CameraError):
            StockPlane(GridCamera.from_dict(dict(fixture(),focus=None)))
        with self.assertRaises(CameraError):
            StockPlane(GridCamera.from_dict(fixture(),image_size=(3000,2000)))
        # Non-monotone grid after height expansion may not be extrapolated.
        edge=fixture()
        edge["points"][0][0]["x"]=0
        with self.assertRaises(CameraError):
            StockPlane(GridCamera.from_dict(edge),21)

    def test_feed_suffix_is_bounded_and_cache_cannot_bypass_idle_gate(self):
        for name,expected in [("snapshot.jpg",(None,False,False)), ("view/0/stream.mjpg",(0,True,False)),
                              ("view/30/snapshot.jpg",(30,False,False)), ("view/210/stream.mjpg",(210,True,False)),
                              ("balanced/50/snapshot.jpg",(50,False,True))]:
            self.assertEqual(CameraFeeds.parse(name),(*expected,False))
        self.assertEqual(CameraFeeds.parse("editor/30/snapshot.jpg"),(30,False,False,True))
        self.assertEqual(CameraFeeds.parse("editor-balanced/210/stream.mjpg"),(210,True,True,True))
        for name in ["view/00/snapshot.jpg","view/211/snapshot.jpg","view/3.0/stream.mjpg",
                     "../snapshot.jpg","view/50/unknown","view/1234/snapshot.jpg","snapshot.jpg/"]:
            with self.assertRaises(ValueError):
                CameraFeeds.parse(name)
        usb=Mock()
        usb.grid=self.grid
        usb.image.side_effect=Offline("Sleeping")
        helper=CameraFeeds(usb)
        with self.assertRaises(Offline):
            helper.frame(30)
        with self.assertRaises(Offline):
            helper.frame(None)
        self.assertEqual(usb.image.call_count,2)
        self.assertEqual(helper.snapshot(),{})
        helper.delivered(45, False, True)
        self.assertEqual(helper.snapshot()["dashboard_view_still"]["frames"],1)

    @unittest.skipUnless(Image, "Pillow is optional outside the Mac release")
    def test_render_geometry_color_and_metadata(self):
        source=Image.new("RGB", (2592,1944), (25,44,72))
        for xy in [(200,300),(240,300),(239,339),(2159,1459),(575,520)]:
            source.putpixel(xy,(255,1,99))
        plane=StockPlane(self.grid)
        image=plane.render(source)
        self.assertEqual(image.size, SIZE)
        for xy in [(0,0),(40,0),(39,39),(1959,1159),(375,220)]:
            self.assertEqual(image.getpixel(xy),(255,1,99))
        raw=BytesIO()
        source.save(raw,"JPEG",comment=b"fixture-comment")
        processed=plane.jpeg(raw.getvalue())
        self.assertEqual(jpeg_size(processed),SIZE)
        self.assertNotIn(b"fixture-comment",processed)
        with self.assertRaises(CameraError):
            plane.jpeg(raw.getvalue()[:1000])
        with self.assertRaises(CameraError):
            plane.render(Image.new("RGB",(20,20)))

    @unittest.skipUnless(Image, "Pillow optional")
    def test_editor_view_rotates_after_correcting_and_balancing(self):
        source=Image.new("RGB", (2592,1944), (20,20,20))
        source.paste((210,30,130), (200,300,500,500))
        raw=BytesIO()
        source.save(raw,"JPEG")
        plane=StockPlane(self.grid)
        original=Image.open(BytesIO(plane.jpeg(raw.getvalue())))
        self.assertGreater(original.getpixel((30,30))[0],190)
        self.assertLess(original.getpixel((1929,1129))[0],30)
        for gain in (None, Image.new("F",SIZE,1.0)):
            rotated=Image.open(BytesIO(plane.jpeg(raw.getvalue(),editor=True,correction=gain)))
            self.assertLess(rotated.getpixel((30,30))[0],30)
            self.assertGreater(rotated.getpixel((1929,1129))[0],190)
