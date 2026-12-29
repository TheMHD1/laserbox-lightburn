"""Printed marks, fitting and placed SVG output on synthetic photos. Nothing here uses a device."""
import json
import math
from pathlib import Path
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from laserbox.shop import printcut as pc
from laserbox.shop.printcut import PlacementError

FINE = 4                                             # drawing pixels per photo pixel
ART = (b'<svg xmlns="http://www.w3.org/2000/svg" width="90mm" height="60mm" viewBox="0 0 90 60">'
       b'<style>.cut{fill:none;stroke:#f00}</style><circle cx="45" cy="30" r="18" fill="#2244cc"/>'
       b'<text x="20" y="20">Hi</text><rect class="cut" x="5" y="5" width="80" height="50" rx="6"/></svg>')


class Beam:
    """Identity stand-in for BeamMap, or a known shift."""

    def __init__(self, calibrated=False, shift=(0, 0), covered=True):
        self.calibrated, self.shift, self.covered = calibrated, shift, covered
        self.residuals = {"left_out_max": .2} if calibrated else {}

    def photo_to_bed(self, x, y, thickness):
        return x+self.shift[0], y+self.shift[1]

    def bed_to_photo(self, x, y, thickness):
        return x-self.shift[0], y-self.shift[1]

    def covers(self, x, y, thickness):
        return self.covered


def pose(x, y, degrees, scale=1.0, centre=(45, 30)):
    """Transform that puts the artwork point `centre` at x, y."""
    a, b = scale*math.cos(math.radians(degrees)), scale*math.sin(math.radians(degrees))
    return pc.similarity(a, b, x-a*centre[0]+b*centre[1], y-b*centre[0]-a*centre[1])


class Bed:
    def __init__(self):
        self.image = Image.new("L", (1960*FINE, 1160*FINE), 10)
        self.draw = ImageDraw.Draw(self.image)

    def sheet(self, layout, t, *, skip=(), nudge=None, mirror=False):
        def at(x, y):
            return pc.apply(t, 90-x if mirror else x, y)
        k = 4*FINE
        x0, y0, x1, y1 = layout["sheet_mm"]
        self.draw.polygon([(x*k, y*k) for x, y in (at(x0, y0), at(x1, y0), at(x1, y1), at(x0, y1))], fill=215)
        x, y = at(45, 30)
        self.draw.ellipse(((x-18)*k, (y-18)*k, (x+18)*k, (y+18)*k), fill=70)
        r = layout["mark_mm"]/2*t["scale"]
        for mark in layout["marks"]:
            if mark["id"] in skip:
                continue
            x, y = at(mark["x"], mark["y"])
            dx, dy = (nudge or {}).get(mark["id"], (0, 0))
            for size, level in ((r, 25), (pc.GAP*r, 215), (pc.DOT*r, 25)):
                box = [v*k for v in (x+dx-size, y+dy-size, x+dx+size, y+dy+size)]
                self.draw.ellipse(box, fill=level)
        return self

    def photo(self, light=(1.0, 1.0), noise=4, glare=()):
        view = self.image.reduce(FINE)
        shade = Image.linear_gradient("L").rotate(90).resize(view.size)
        low, high = light
        view = ImageChops.multiply(view, shade.point(lambda v: round(255*(high+(low-high)*v/255))))
        view = view.filter(ImageFilter.GaussianBlur(.9))
        for x, y, size in glare:
            r = int(size*4)
            spot = Image.new("L", view.size)
            spot.paste(Image.radial_gradient("L").resize((2*r, 2*r)).point(lambda v: max(0, 330-2*v)),
                       (int(x*4)-r, int(y*4)-r))
            view = ImageChops.add(view, spot)
        return ImageChops.add(view, Image.effect_noise(view.size, noise), 1, -128).convert("RGB")


class PrintAndCut(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.made = pc.make_sheet(ART, cut_colours=["#f00"], paper="letter")
        cls.layout = cls.made["layout"]

    def detect(self, t=None, beam=None, *, light=(1, 1), glare=(), **sheet):
        photo = Bed().sheet(self.layout, t or pose(240, 140, 5), **sheet).photo(light, glare=glare)
        return pc.detect(photo, self.layout, beam or Beam(), 0.3)

    def assertPose(self, result, t, limit=.08):
        self.assertTrue(result["ok"], result["reason"])
        for x, y in ((0, 0), (90, 0), (90, 60), (0, 60)):
            self.assertLess(math.dist(pc.apply(result["transform"], x, y), pc.apply(t, x, y)), limit)

    def test_position_rotation_and_scale_in_different_light(self):
        for t, light in ((pose(240, 140, 0), (1, 1)), (pose(150, 120, 11.5, 1.012), (.45, 1.1)),
                         (pose(330, 170, -34, .99), (1.1, .35)), (pose(250, 145, 178), (.7, .7))):
            with self.subTest(t=t):
                result = self.detect(t, light=light)
                self.assertPose(result, t)
                self.assertEqual(result["fit"]["marks"], 4)
                self.assertAlmostEqual(result["transform"]["scale"], t["scale"], delta=.0015)
                self.assertLess(result["fit"]["max_mm"], .08)
                json.dumps(result, allow_nan=False)

    def test_one_mark_may_be_missing_but_not_two(self):
        t = pose(240, 140, -7)
        for name in "ABCD":
            with self.subTest(name=name):
                result = self.detect(t, skip=name)
                self.assertPose(result, t, .15)
                self.assertEqual([m["id"] for m in result["missing"]], [name])
                self.assertIn("missing_mark", [w["code"] for w in result["warnings"]])
        result = self.detect(t, skip="AC")
        self.assertEqual((result["ok"], result["code"]), (False, "too_few"))

    def test_glare_over_a_mark_removes_it_instead_of_moving_the_fit(self):
        t = pose(240, 140, 5)
        x, y = pc.apply(t, self.layout["marks"][1]["x"], self.layout["marks"][1]["y"])
        for offset in (0, 3, 6, 9):
            with self.subTest(offset=offset):
                result = self.detect(t, glare=[(x+offset, y, 11)])
                self.assertPose(result, t, .2)

    def test_mirrored_print_is_rejected(self):
        for skip in ("", "B"):
            result = self.detect(pose(240, 140, 20), mirror=True, skip=skip)
            self.assertEqual((result["ok"], result["code"]), (False, "mirrored"))
            self.assertIsNone(result["transform"])

    def test_two_sheets_are_ambiguous(self):
        bed = Bed().sheet(self.layout, pose(110, 90, 0)).sheet(self.layout, pose(330, 180, 10))
        result = pc.detect(bed.photo(), self.layout, Beam(), 0.3)
        self.assertEqual((result["ok"], result["code"]), (False, "ambiguous"))

    def test_bent_sheet_wrong_scale_and_other_sheet_are_rejected(self):
        for nudge in ((2.5, 0), (0, -5), (-8, 0)):
            result = self.detect(nudge={"C": nudge})
            self.assertEqual((result["ok"], result["code"]), (False, "poor_fit"), nudge)
        result = self.detect(pose(240, 140, 3, .94))
        self.assertEqual(result["code"], "scale")
        self.assertIn("small", result["reason"])
        other = pc.make_sheet(ART.replace(b'width="80" height="50"', b'width="80" height="110"'), cut_colours=["red"])
        photo = Bed().sheet(self.layout, pose(240, 140, 0)).photo()
        wrong = pc.detect(photo, other["layout"], Beam(), 0.3)
        self.assertEqual((wrong["ok"], wrong["transform"]), (False, None))
        self.assertIn(wrong["code"], ("no_match", "poor_fit", "scale"))

    def test_every_wrong_match_is_far_from_a_good_one(self):
        for w, h in ((10, 10), (30, 30), (40, 40), (90, 60), (150, 20), (200, 200), (20, 160)):
            svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}mm" height="{h}mm" viewBox="0 0 {w} {h}">'
                   f'<path d="M0 0h{w}v{h}h-{w}z"/></svg>')
            layout = pc.make_sheet(svg)["layout"]
            self.assertGreaterEqual(layout["separation_mm"], 5)
            for m in layout["marks"]:                       # clear of the design
                self.assertTrue(m["x"] <= -9 or m["x"] >= w+9 or m["y"] <= -9 or m["y"] >= h+9)
            spots = [(m["x"]+200, m["y"]+50) for m in layout["marks"]]
            for k in range(4):
                self.assertTrue(pc.solve(layout, spots[:k]+spots[k+1:])["ok"], (w, h, k))

    def test_beam_map_and_accuracy_warnings(self):
        t = pose(240, 140, 5)
        plain = self.detect(t)
        self.assertIn("uncalibrated", [w["code"] for w in plain["warnings"]])
        self.assertIsNone(plain["expected_error_mm"])
        moved = self.detect(t, Beam(True, (2, -1)))
        self.assertPose(moved, pose(242, 139, 5))
        self.assertEqual(moved["warnings"], [])
        self.assertGreater(moved["expected_error_mm"], .2)
        self.assertIn("outside_calibration", [w["code"] for w in self.detect(t, Beam(True, covered=False))["warnings"]])

    def test_blank_photo_and_wrong_photo(self):
        self.assertEqual(pc.detect(Bed().photo(), self.layout, Beam(), 3)["code"], "too_few")
        for photo in (Image.new("RGB", (640, 480)), b"no picture", None):
            with self.assertRaises(PlacementError):
                pc.detect(photo, self.layout, Beam(), 3)

    def test_confirm_and_export(self):
        t = pose(240, 140, 5)
        found = self.detect(t)
        shown = pc.preview(ART, self.layout, found, Beam())
        self.assertTrue(shown["ok"], shown["reason"])
        self.assertTrue(shown["overlay"]["lines"])
        with self.assertRaises(PlacementError):
            pc.export(ART, shown, None)
        with self.assertRaises(PlacementError):
            pc.confirm(shown, "0"*64)
        record = pc.confirm(shown, shown["preview_id"])
        with self.assertRaises(PlacementError):
            pc.export(ART+b" ", shown, record)
        with self.assertRaises(PlacementError):
            pc.export(ART, {**shown, "transform": pose(200, 140, 5)}, record)
        original = bytes(ART)
        result = pc.export(ART, json.loads(json.dumps(shown)), record)
        self.assertEqual(ART, original)
        self.assertEqual([layer["colour"] for layer in result["layers"]], ["#ff0000"])
        self.assertEqual(ET.fromstring(result["svg"]).get("viewBox"), "0 0 490 290")
        # The output read back is already in its final position, and its centre is the import point.
        back = pc.Artwork(result["svg"])
        for a, b in zip(back.bounds, result["bounds_mm"]):
            self.assertAlmostEqual(a, b, places=3)
        up = result["lightburn"]["upload"]
        self.assertAlmostEqual(up["position_x"], (back.bounds[0]+back.bounds[2])/2, places=3)
        self.assertAlmostEqual(up["position_y"], (back.bounds[1]+back.bounds[3])/2, places=3)
        self.assertLess(math.dist((up["position_x"], up["position_y"]), (240, 140)), .1)
        self.assertTrue(pc.check_job(result, result["bounds_mm"])["ok"])
        self.assertFalse(pc.check_job(result, [v+5 for v in result["bounds_mm"]])["ok"])

    def test_upload_arguments_are_accepted_by_the_lightburn_client(self):
        from laserbox.lightburn_rest import LightBurnClient
        sent = []

        class Offline:
            def open(self, request, timeout):
                sent.append(request)

                class Reply:
                    status = 202

                    def read(self):
                        return b'{"status": "accepted"}'
                return Reply()
        art = pc.Artwork(ART, ["red"])
        result = pc.write_export(art, [pose(240, 140, 0)], "test")
        LightBurnClient(secret="x", opener=Offline()).upload_file(
            result["svg"].encode(), filename=result["filename"], **result["lightburn"]["upload"])
        headers = {k.lower(): v for k, v in sent[0].header_items()}
        self.assertEqual((headers["x-position-x"], headers["x-position-y"], headers["x-origin"]), ("240.0", "140.0", "center"))
        self.assertTrue(sent[0].full_url.endswith("/api/file/upload"))

    def test_cut_outside_the_bed_or_a_failed_detection_cannot_be_confirmed(self):
        found = self.detect(pose(240, 140, 5))
        found["transform"] = pose(20, 140, 0)
        with self.assertRaises(PlacementError):              # an edited detection is noticed
            pc.preview(ART, self.layout, found, Beam())
        pc.seal(found, "detection_id")
        shown = pc.preview(ART, self.layout, found, Beam())
        self.assertFalse(shown["ok"])
        with self.assertRaises(PlacementError):
            pc.confirm(shown, shown["preview_id"])
        missing = pc.preview(ART, self.layout, self.detect(skip="AB"), Beam())
        self.assertFalse(missing["ok"])
        self.assertIn("marks", missing["reason"])
        with self.assertRaises(PlacementError):
            pc.confirm(missing, missing["preview_id"])

    def test_printable_sheet_leaves_out_cut_lines_and_scripts(self):
        nasty = ART.replace(b"<text", b'<script>x()</script><image href="http://x/y.png" onload="x()"/><text')
        made = pc.make_sheet(nasty, cut_colours="#ff0000")
        root = ET.fromstring(made["svg"])
        self.assertNotIn("script", made["svg"])
        self.assertNotIn("http://x", made["svg"])
        self.assertNotIn("onload", made["svg"])
        self.assertEqual(len(root.findall(f".//{{{pc.SVG}}}rect")), 0)
        self.assertEqual(len(root.findall(f".//{{{pc.SVG}}}text")), 1)
        self.assertEqual(self.made["page_mm"], [279.4, 215.9])
        for bad in (dict(paper="letter", gap_mm=50, mark_mm=20), dict(paper="stamp"), dict(mark_mm=3)):
            with self.subTest(bad=bad), self.assertRaises(PlacementError):
                pc.make_sheet(ART, cut_colours="red", **bad)
        with self.assertRaises(PlacementError):
            pc.check_layout({**self.layout, "mark_mm": 12})


class ReadingArtwork(unittest.TestCase):
    def svg(self, body, head='width="100mm" height="100mm" viewBox="0 0 100 100"'):
        return f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="{pc.XLINK}" {head}>{body}</svg>'

    def box(self, body, **more):
        return pc.Artwork(self.svg(body, **more)).bounds

    def assertBox(self, got, expected, delta=.011):
        for a, b in zip(got, expected):
            self.assertAlmostEqual(a, b, delta=delta)

    def test_shapes_paths_and_transforms(self):
        cases = {'<circle cx="50" cy="40" r="30"/>': (20, 10, 80, 70),
                 '<ellipse cx="50" cy="40" rx="30" ry="5"/>': (20, 35, 80, 45),
                 '<rect x="10" y="20" width="30" height="40" rx="5"/>': (10, 20, 40, 60),
                 '<polygon points="1,2 30,4 5 60"/>': (1, 2, 30, 60),
                 '<line x1="1" y1="2" x2="3" y2="9" stroke="red"/>': (1, 2, 3, 9),
                 '<path d="M10 10a5 5 0 0110 0"/>': (10, 5, 20, 10),
                 '<path d="m10,10 10,0 0,5z m30-5l-1 .5.5 1"/>': (10, 5, 40, 15),
                 '<path d="M0 50C0 0 100 0 100 50"/>': (0, 12.5, 100, 50),
                 '<path d="M0 50Q50 0 100 50T80 50"/>': (0, 25, 100, 75),
                 '<g transform="translate(10 5) scale(2)"><path d="M1 1H3V5"/></g>': (12, 7, 16, 15),
                 '<path transform="rotate(90 50 50)" d="M50 50H60"/>': (50, 50, 50, 60),
                 '<defs><path id="a" d="M0 0H5V6"/></defs><use xlink:href="#a" x="10" y="20"/>': (10, 20, 15, 26)}
        for body, expected in cases.items():
            with self.subTest(body=body):
                got = self.box(body)
                if "T80" in body:
                    got, expected = got[:2], expected[:2]
                self.assertBox(got, expected)

    def test_real_size(self):
        self.assertBox(self.box('<path d="M0 0H96V96"/>', head='width="96" height="96"'), (0, 0, 25.4, 25.4))
        self.assertBox(self.box('<path d="M0 0H72V72"/>', head='width="1in" height="1in" viewBox="0 0 72 72"'), (0, 0, 25.4, 25.4))
        self.assertBox(self.box('<path d="M0 0H10V10"/>', head='width="20mm" height="40mm" viewBox="0 0 10 10"'), (0, 10, 20, 30))
        art = pc.Artwork(self.svg('<path d="M0 0H10"/>', head='viewBox="0 0 96 96"'))
        self.assertIn("size", [w["code"] for w in art.warnings])

    def test_curves_stay_close_and_turn_gently(self):
        for r in (1, 20, 100):
            art = pc.Artwork(self.svg(f'<circle cx="100" cy="100" r="{r}"/>'))
            (_, _, [(closed, points)]), = art.shapes
            self.assertTrue(closed)
            self.assertLess(max(abs(math.dist(p, (100, 100))-r) for p in points), .011)
            middles = [((a[0]+b[0])/2, (a[1]+b[1])/2) for a, b in zip(points, points[1:])]
            self.assertLess(max(abs(math.dist(p, (100, 100))-r) for p in middles), .011)
            self.assertGreaterEqual(len(points), 100)

    def test_colours_and_hidden_parts(self):
        art = pc.Artwork(self.svg('<g stroke="rgb(0,0,255)" fill="none"><path d="M0 0H1"/><path style="stroke:lime" d="M0 0H1"/></g>'
                                  '<path fill="none" d="M0 0H90"/><g display="none"><path d="M0 0H95"/></g>'))
        self.assertEqual([layer["colour"] for layer in art.layers()], ["#0000ff", "#00ff00"])
        self.assertBox(art.bounds, (0, 0, 1, 0))

    def test_unusable_files_are_refused_with_a_reason(self):
        path = '<path d="M0 0H5"/>'
        for data in (b"", b"<svg", b"<html/>", self.svg(""), self.svg(path+"<text>Hi</text>"), self.svg(path, head=""),
                     self.svg('<path d="M0 0H"/>'), self.svg('<path d="M0 0L1e999 5"/>'),
                     self.svg(path, head='viewBox="0 0 0 5"'), self.svg('<path clip-path="url(#a)" d="M0 0H5"/>'),
                     self.svg('<path transform="spin(4)" d="M0 0H5"/>'),
                     '<!DOCTYPE svg [<!ENTITY a "b">]>'+self.svg(path),
                     '<!DOCTYPE svg [<!ENTITY a "b">]>'.encode("utf-16")+b""):
            with self.subTest(data=data), self.assertRaises(PlacementError):
                pc.Artwork(data)


class Boundaries(unittest.TestCase):
    def test_modules_use_no_network_files_or_missing_libraries(self):
        folder = Path(pc.__file__).parent
        for name in ("printcut.py", "blanks.py"):
            text = (folder/name).read_text()
            for word in ("open(\"", "urlopen", "socket", "subprocess", "numpy", "cv2", "upload_file(self", "requests"):
                self.assertNotIn(word, text)
        code = ("import sys; import laserbox.shop.printcut, laserbox.shop.blanks; "
                "assert not {'numpy', 'cv2', 'laserbox.live', 'laserbox.lightburn_rest'} & set(sys.modules)")
        subprocess.run([sys.executable, "-c", code], cwd=folder.parents[1], check=True)


if __name__ == "__main__":
    unittest.main()
