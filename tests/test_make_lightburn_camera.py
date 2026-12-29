"""LightBurn camera files. No LightBurn, no machine and no real address."""
import contextlib
from io import StringIO
import json
import math
from pathlib import Path
import sys
import tempfile
import os
import unittest
from unittest import mock

from laserbox.grid_camera import GridCamera
from laserbox.shop.align import BeamMap, Found, fit, plan_marks
from laserbox.stock_camera import SIZE

from laserbox.tools import make_lightburn_camera as tool

SECRET = bytes(range(24)).hex()  # synthetic camera feed ID
URL = f"http://127.0.0.1:20004/feed/{SECRET}/editor/30/snapshot.jpg"


def mapped(matrix, u, v):
    """A matrix stored column after column, applied to pixel u, v."""
    x, y, w = (matrix[i]*u + matrix[i+3]*v + matrix[i+6] for i in range(3))
    return x/w, y/w


def grid():
    return {"type": "second", "focus": 3,
            "points": [[{"x": 200+40*i, "y": 300+40*j} for i in range(50)] for j in range(30)]}


def beam(change, grid_id="a"*64):
    return fit([Found(m.name, (m.x, m.y), change(m.x, m.y), 3.0) for m in plan_marks()], grid_id)


class CameraFileTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def run_tool(self, *args, stdin=""):
        out, err = StringIO(), StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch("sys.stdin", StringIO(stdin)):
            code = tool.main([str(a) for a in args])
        return code, out.getvalue() + err.getvalue()

    def files(self):
        return [json.loads(p.read_text()) for p in sorted(self.dir.glob("*.lbcm"))]

    def test_bed_corners_and_storage_order(self):
        down = tool.camera("1-down", height=3)["ImageAlignments"][0]["ImageProjection"]
        up = tool.camera("2-up", height=3)["ImageAlignments"][0]["ImageProjection"]
        for u, v, x, y in ((-.5, -.5, 0, 0), (1959.5, -.5, 490, 0), (1959.5, 1159.5, 490, 290),
                           (939.5, 539.5, 235, 135)):
            self.assertLess(math.dist(mapped(down, u, v), (x, y)), 1e-9)
            self.assertLess(math.dist(mapped(up, u, v), (x, 290-y)), 1e-9)

    def test_marks_agree_with_the_projection(self):
        for name in tool.VARIANTS:
            for flat in (((1, 0, 0), (0, 1, 0)), ((1.01, .002, -.7), (-.001, .99, .8))):
                found = tool.camera(name, height=3, flat=flat)["ImageAlignments"][0]
                for n in "1234":
                    pixel, bed = (tuple(map(float, found[k]["FIDUCIAL:"+n].split(",")))
                                  for k in ("DetectedFeatures", "AlignmentFeatures"))
                    self.assertLess(math.dist(mapped(found["ImageProjection"], *pixel), bed), 2e-6)

    def test_lens_is_an_identity_and_names_match(self):
        for name, terms in (("1-down", 5), ("3-lens", 12)):
            data = tool.camera(name, height=3)
            lens, found = data["LensCalibrations"][0], data["ImageAlignments"][0]
            self.assertEqual([0]*terms, lens["DistortionMatrix"])
            self.assertEqual((*SIZE, *SIZE), (lens["CameraSizeX"], lens["CameraSizeY"],
                                              found["ImageSizeX"], found["ImageSizeY"]))
            self.assertEqual({lens["CalibrationName"]}, {found["CalibrationName"], data["SelectedCalibrationName"]})
            self.assertEqual(found["AlignmentName"], data["SelectedAlignmentName"])
            self.assertEqual((3, 4000), (found["MaterialHeight"], found["ImageDPM"]))

    def test_address_is_written_but_never_shown(self):
        for args, stdin in ((("--url", URL), ""), (("--url", "-"), URL+"\n")):
            code, text = self.run_tool(*args, "--out", self.dir, stdin=stdin)
            self.assertEqual(0, code)
            self.assertNotIn(SECRET, text)
            self.assertEqual([URL]*3, [f["CameraURL"] for f in self.files()])
            self.assertEqual("Laserbox bed 3 mm", self.files()[0]["DisplayName"])
            for path in self.dir.iterdir():
                if os.name != "nt":
                    self.assertEqual(0o600, path.stat().st_mode & 0o777)
                self.assertNotIn(SECRET, path.name)

    def test_without_an_address_nothing_private_is_needed(self):
        self.assertEqual(0, self.run_tool("--height", "2.5", "--out", self.dir)[0])
        self.assertNotIn("CameraURL", self.files()[0])
        self.assertEqual(2.5, self.files()[0]["ImageAlignments"][0]["MaterialHeight"])
        self.assertEqual(1, self.run_tool("--out", self.dir)[0])

    def test_wrong_addresses_are_refused_without_repeating_them(self):
        base = f"http://127.0.0.1:20004/feed/{SECRET}"
        for url in (base+"/snapshot.jpg", base+"/view/30/snapshot.jpg", base+"/editor/30/stream.mjpg",
                    base+"/editor/211/snapshot.jpg", base+"/editor/030/snapshot.jpg", "http://[bad",
                    URL.replace("127.0.0.1", "example.com"), URL+"?x=1", URL.replace("http", "https")):
            code, text = self.run_tool("--url", url, "--out", self.dir)
            self.assertEqual(1, code, url)
            self.assertNotIn(SECRET, text)
        code, text = self.run_tool("--url", URL, "--height", "5", "--out", self.dir)
        self.assertEqual((1, []), (code, self.files()))
        self.assertNotIn(SECRET, text)

    def test_private_files_stay_out_of_the_checkout(self):
        inside = tool.ROOT / "build" / "never-made"
        code, text = self.run_tool("--url", URL, "--out", inside)
        self.assertEqual(1, code)
        self.assertFalse(inside.exists())
        self.assertNotIn(SECRET, text)

    def test_automatic_height(self):
        self.assertEqual(0, self.run_tool("--url", URL.replace("/30/", "/auto/"), "--out", self.dir)[0])
        found = self.files()[0]
        self.assertEqual("Laserbox bed any height", found["DisplayName"])
        self.assertEqual(0, found["ImageAlignments"][0]["MaterialHeight"])

    def test_a_measured_map_moves_the_picture_to_the_beam(self):
        # The photo shows a mark 0.8 mm too high, and everything 1 % too small.
        def seen(x, y):
            return 245+(x-245)*.99, 145+(y-145)*.99-.8
        flat, misfit = tool.bed_from_photo(beam(seen), 3)
        self.assertLess(misfit, .01)
        matrix = tool.projection(flat, False)
        for x, y in ((120, 80), (245, 145), (370, 210)):
            px, py = seen(x, y)
            self.assertLess(math.dist(mapped(matrix, px*4-.5, py*4-.5), (x, y)), .02)
        up = mapped(tool.projection(flat, True), 979.5, 579.5)
        self.assertAlmostEqual(290, up[1]+mapped(matrix, 979.5, 579.5)[1])

    def test_a_map_for_another_height_or_grid_is_refused(self):
        with self.assertRaises(tool.CameraFileError):
            tool.bed_from_photo(beam(lambda x, y: (x+.5, y)), 8)
        points, saved = self.dir/"points.json", self.dir/"beam.json"
        points.write_text(json.dumps(grid()))
        out = self.dir/"out"
        args = ("--height", "3", "--beam", saved, "--points", points, "--out", out)
        code, text = self.run_tool(*args)                    # none made yet
        self.assertEqual(0, code)
        self.assertIn("Not matched", text)
        beam(lambda x, y: (x+.5, y)).save(saved)
        self.assertEqual(1, self.run_tool(*args)[0])
        beam(lambda x, y: (x+.5, y), GridCamera.load(points).grid_id).save(saved)
        code, text = self.run_tool(*args)
        self.assertEqual(0, code, text)
        self.assertNotIn("Not matched", text)
        found = json.loads(next(out.glob("*1-down*")).read_text())["ImageAlignments"][0]
        self.assertIn("matched", found["AlignmentName"])
        self.assertAlmostEqual(-.375, mapped(found["ImageProjection"], 0, 0)[0], places=3)
        self.assertEqual(1, self.run_tool(*args[:4], "--out", out)[0])

    def test_no_calibration_changes_nothing(self):
        self.assertEqual((((1, 0, 0), (0, 1, 0)), 0), tool.bed_from_photo(BeamMap.identity(), 3))


if __name__ == "__main__":
    unittest.main()
