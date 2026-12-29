from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from laserbox.camera import CameraError
from laserbox.connect.cameras import CameraFeeds
from laserbox.connect.device import Offline
from laserbox.connect.illumination import balance, field, gain, from_snapshot
from laserbox.stock_camera import SIZE

try:
    from PIL import Image, ImageStat
except ImportError:
    Image=None


class LightingTests(unittest.TestCase):
    def test_gains_bounded_and_shadow_ignored(self):
        for ref in range(256):
            self.assertTrue(.52 <= gain(ref,153) <= 1.85)
            if ref < 68 or ref > 243:
                self.assertEqual(gain(ref,153),1.0)
        self.assertEqual(gain(153,153),1.0)
        self.assertGreater(gain(120,153),1)
        self.assertLess(gain(190,153),1)
        with self.assertRaises(CameraError):
            gain(150,0)

    def test_no_image_or_missing_reference_fallback(self):
        device=Mock()
        with self.assertRaises(CameraError):
            from_snapshot(None,device.grid)
        with tempfile.TemporaryDirectory() as path:
            with self.assertRaises(CameraError):
                from_snapshot(Path(path),device.grid)
        feeds=CameraFeeds(device)
        feeds.plane=lambda _:device.grid
        with self.assertRaises(Offline):
            feeds.frame(30,True)
        device.image.assert_not_called()

    @unittest.skipUnless(Image, "Imaging library is optional outside the Mac release")
    def test_gradient_improves_and_black_and_white_stay_exact(self):
        plane=Image.new("RGB",(98,58))
        plane.putdata([(105+x,)*3 for y in range(58) for x in range(98)])
        raw=plane.resize(SIZE,Image.Resampling.BILINEAR)
        gains=field(raw)
        raw.putpixel((10,3),(0,0,0))
        raw.putpixel((11,4),(255,255,255))
        result=balance(raw,gains)
        # Extreme ends intentionally retain some variation at the gain clamps.
        self.assertLess(ImageStat.Stat(result).stddev[0], ImageStat.Stat(raw).stddev[0]*0.18)
        centre=result.crop((550,0,1400,SIZE[1]))
        self.assertLess(ImageStat.Stat(centre).stddev[0],1.0)
        for x in (5,100,500,980,1200,1600,1950):
            channel=raw.getpixel((x,0))[0]
            scale=gains.getpixel((x,0))
            expected=round(255*scale*channel/(255-channel+channel*scale))
            self.assertLessEqual(abs(result.getpixel((x,0))[0]-expected),1)
        self.assertEqual(result.getpixel((10,3)),(0,0,0))
        self.assertEqual(result.getpixel((11,4)),(255,255,255))
        self.assertNotEqual(raw.getpixel((0,0)),result.getpixel((0,0)))
        with self.assertRaises(CameraError):
            field(Image.new("L",SIZE,254))
        with self.assertRaises(CameraError):
            balance(raw,plane)

    @unittest.skipUnless(Image, "Pillow optional")
    def test_rejects_wrong_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for name,data in (("private/reference.sha256",b"1"*64),("reference/camera-white.zip",b"fixture")):
                path=root/name
                path.parent.mkdir()
                path.write_bytes(data)
                path.chmod(0o600)
            with self.assertRaises(CameraError):
                from_snapshot(root,Mock())
