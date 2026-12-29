"""Loose blanks on a synthetic honeycomb bed. No camera, LightBurn or machine is involved."""
import json
import math
import random
import unittest

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from laserbox.shop import blanks
from laserbox.shop.printcut import PlacementError, apply

FINE = 3                                             # drawing pixels per photo pixel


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


def corners(x, y, w, h, degrees):
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    return [(x+c*u-s*v, y+s*u+c*v) for u, v in ((-w/2, -h/2), (w/2, -h/2), (w/2, h/2), (-w/2, h/2))]


class Scene:
    def __init__(self, seed=1):
        self.image = Image.new("L", (1960*FINE, 1160*FINE), 8)
        self.draw = ImageDraw.Draw(self.image)
        self.random = random.Random(seed)
        pitch = 40*FINE
        for row, y in enumerate(range(0, 1160*FINE+pitch, pitch//2)):
            for x in range(-(row % 2)*pitch//2, 1960*FINE, pitch):
                self.draw.ellipse((x, y, x+pitch*.72, y+pitch*.72), outline=self.random.randint(35, 120), width=FINE+1)

    def polygon(self, points, level=190):
        self.draw.polygon([(x*4*FINE, y*4*FINE) for x, y in points], fill=level)
        return self

    def rect(self, x, y, w, h, degrees=0, level=190):
        return self.polygon(corners(x, y, w, h, degrees), level)

    def disc(self, x, y, diameter, level=190):
        k, r = 4*FINE, diameter/2
        self.draw.ellipse(((x-r)*k, (y-r)*k, (x+r)*k, (y+r)*k), fill=level)
        return self

    def rounded(self, x, y, w, h, radius, level=190):
        k = 4*FINE
        self.draw.rounded_rectangle(((x-w/2)*k, (y-h/2)*k, (x+w/2)*k, (y+h/2)*k), radius*k, fill=level)
        return self

    def photo(self, light=(1.0, 1.0), noise=4):
        """Reduce, shade from left to right, blur and add sensor noise."""
        view = self.image.reduce(FINE)
        shade = Image.linear_gradient("L").rotate(90).resize(view.size)
        low, high = light
        shade = shade.point(lambda v: round(255*(high+(low-high)*v/255)/max(light)))
        view = ImageChops.multiply(view, shade).point(lambda v: min(255, round(v*max(light))))
        view = view.filter(ImageFilter.GaussianBlur(.9))
        if noise:
            view = ImageChops.add(view, Image.effect_noise(view.size, noise), 1, -128)
        return view.convert("RGB")


def find(scene, beam=None, **more):
    return blanks.detect(scene if isinstance(scene, Image.Image) else scene.photo(), beam or Beam(), 3.0, **more)


SQUARE = (b'<svg xmlns="http://www.w3.org/2000/svg" width="20mm" height="10mm" viewBox="0 0 20 10">'
          b'<rect x="1" y="1" width="18" height="8" fill="none" stroke="#ff0000"/>'
          b'<path d="M3 3h4" fill="none" stroke="#0000ff"/></svg>')


class FindingBlanks(unittest.TestCase):
    def assertBlank(self, blank, x, y, w, h, degrees, slack=.25, turn=.4):
        self.assertTrue(blank["usable"], blank["reasons"])
        self.assertLess(math.dist(blank["centre"], (x, y)), slack)
        self.assertAlmostEqual(blank["width"], w, delta=slack)
        self.assertAlmostEqual(blank["height"], h, delta=slack)
        self.assertAlmostEqual(blank["rotation_deg"], degrees, delta=turn)

    def test_turned_blanks_in_uneven_light_are_measured(self):
        truth = [(60, 50, 60, 30, 0), (160, 60, 60, 30, 8), (270, 70, 60, 30, -17), (390, 80, 60, 30, 38),
                 (80, 180, 40, 40, 5), (200, 200, 30, 60, 3), (420, 220, 85, 54, -6)]
        scene = Scene()
        for item in truth:
            scene.rect(*item)
        found = find(scene.photo(light=(.55, 1.25)))
        self.assertTrue(found["ok"])
        self.assertEqual(len(found["blanks"]), len(truth))
        for item in truth:
            blank = min(found["blanks"], key=lambda b: math.dist(b["centre"], item[:2]))
            self.assertBlank(blank, *item)
        json.dumps(found, allow_nan=False)
        self.assertEqual(max(len(g["ids"]) for g in found["groups"]), 5)     # 60 x 30 either way round

    def test_round_and_rounded_blanks_and_a_keyring_hole(self):
        scene = Scene().disc(80, 80, 50).rounded(200, 80, 70, 40, 6).rect(330, 80, 60, 30)
        scene.disc(307, 80, 5, 10)
        found = find(scene)
        round_one, rounded, tag = sorted(found["blanks"], key=lambda b: b["centre"][0])
        self.assertEqual(round_one["shape"], "round")
        self.assertBlank(round_one, 80, 80, 50, 50, 0)
        self.assertEqual(rounded["shape"], "rect")
        self.assertBlank(rounded, 200, 80, 70, 40, 0)
        self.assertGreater(len(rounded["outline"]), 8)                       # keeps its real corners
        self.assertBlank(tag, 330, 80, 60, 30, 0)
        self.assertEqual(len(tag["holes"]), 1)

    def test_only_the_wanted_size_is_selected(self):
        scene = Scene().rect(60, 60, 60, 30).rect(160, 60, 30, 60, 4).rect(260, 60, 50, 50)
        found = find(scene, wanted={"width": 60, "height": 30})
        self.assertEqual([b["selected"] for b in sorted(found["blanks"], key=lambda b: b["centre"][0])], [True, True, False])
        self.assertFalse(find(scene, wanted={"width": 90, "height": 90})["ok"])

    def codes(self, scene, **more):
        found = find(scene, **more)
        self.assertFalse(any(b["selected"] for b in found["blanks"]), found["blanks"])
        self.assertFalse(found["ok"])
        self.assertTrue(found["reason"])
        for blank in found["blanks"]:
            self.assertTrue(blank["reasons"])
        return {code for b in found["blanks"] for code in b["codes"]}

    def test_touching_pieces_are_not_used(self):
        self.assertIn("touching", self.codes(Scene().rect(100, 100, 60, 30).rect(150, 118, 60, 30)))
        both = Scene().rect(100, 100, 60, 30).rect(160, 100, 60, 30)
        self.assertEqual(self.codes(both, wanted={"width": 60, "height": 30}), {"multiple"})
        found = find(both.rect(300, 100, 60, 30))                            # a single one gives it away
        self.assertEqual([b["usable"] for b in sorted(found["blanks"], key=lambda b: b["centre"][0])], [False, True])

    def test_partly_hidden_pieces_are_not_used(self):
        self.assertIn("edge", self.codes(Scene().rect(5, 100, 60, 30)))
        covered = Scene().rect(100, 100, 60, 40).polygon([(118, 75), (135, 75), (135, 95)], 8)
        self.assertTrue({"hidden_corner", "touching", "shape"} & self.codes(covered))

    def test_glare_and_clear_pieces_are_not_used(self):
        scene = Scene().rect(100, 100, 70, 50, 0, 60)                        # clear: bed shows, glare spots
        for x, y, d in ((80, 90, 16), (110, 108, 22), (122, 86, 9)):
            scene.disc(x, y, d, 235)
        self.assertIn("mixed", self.codes(scene))
        faint = Scene().rect(100, 100, 70, 50, 0, 36).disc(100, 100, 20, 235)
        self.assertIn("reflection", self.codes(faint))
        striped = Scene().rect(300, 100, 70, 50)
        for x in range(270, 332, 6):
            striped.rect(x, 100, 2.4, 44, 0, 110)
        self.assertIn("mixed", self.codes(striped))

    def test_soft_glare_on_a_plain_blank_does_not_move_it(self):
        scene = Scene().rect(100, 100, 70, 50, 6, 170)
        glare = Image.radial_gradient("L").resize((320, 320)).point(lambda v: max(0, 110-v))
        photo = scene.photo()
        spot = Image.new("L", photo.size)
        spot.paste(glare, (250, 240))
        photo = ImageChops.add(photo, spot.convert("RGB"))
        blank, = find(photo)["blanks"]
        self.assertBlank(blank, 100, 100, 70, 50, 6)

    def test_empty_bed_sheet_with_cutouts_and_part_of_a_sheet(self):
        self.assertEqual(find(Scene())["blanks"], [])
        frame = Scene().rect(200, 140, 200, 160).rect(200, 140, 150, 110, 0, 8)
        self.assertIn("sheet", self.codes(frame))
        scored = Scene().rect(200, 140, 200, 160).rect(200, 140, 40, 40, 0, 8).rect(200, 140, 38.4, 38.4)
        inner, = (b for b in find(scored)["blanks"] if b["width"] < 50)
        self.assertIn("inside", inner["codes"])

    def test_dark_grey_and_coloured_blanks(self):
        scene = Scene().rect(100, 100, 60, 30, 4, 95)
        blank, = find(scene)["blanks"]
        self.assertBlank(blank, 100, 100, 60, 30, 4)
        photo = Scene().photo(noise=0)
        ImageDraw.Draw(photo).rectangle((400, 400, 639, 519), fill=(20, 30, 210))
        blank, = find(photo)["blanks"]
        self.assertBlank(blank, 130, 115, 60, 30, 0)

    def test_photo_positions_go_through_the_beam_map(self):
        scene = Scene().rect(100, 100, 60, 30)
        blank, = find(scene, Beam(True, (1.5, -2)))["blanks"]
        self.assertBlank(blank, 101.5, 98, 60, 30, 0)


class CorrectingAndPlacing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.beam = Beam()
        scene = Scene().rect(60, 60, 60, 30, 10).rect(200, 60, 30, 60, -5).rect(330, 100, 60, 30).rect(380, 118, 60, 30)
        cls.found = find(scene, wanted={"width": 60, "height": 30})
        cls.left, cls.upright = sorted((b for b in cls.found["blanks"] if b["selected"]), key=lambda b: b["centre"][0])
        cls.doubtful, = (b for b in cls.found["blanks"] if not b["usable"])

    def test_corrections_by_hand(self):
        before = json.dumps(self.found)
        edits = [{"op": "remove", "id": self.left["id"]}, {"op": "accept", "id": self.doubtful["id"]},
                 {"op": "add", "shape": "rect", "x": 60, "y": 200, "width": 30, "height": 60, "rotation_deg": 80},
                 {"op": "add", "outline": [[150, 180], [210, 180], [210, 210], [150, 210]]},
                 {"op": "add", "shape": "round", "x": 300, "y": 220, "width": 50}]
        fixed = blanks.correct(self.found, edits, self.beam)
        self.assertEqual(json.dumps(self.found), before)
        self.assertNotEqual(fixed["detection_id"], self.found["detection_id"])
        self.assertNotIn(self.left["id"], [b["id"] for b in fixed["blanks"]])
        accepted = next(b for b in fixed["blanks"] if b["id"] == self.doubtful["id"])
        self.assertEqual((accepted["usable"], accepted["source"]), (True, "accepted"))
        turned, clicked, disc = fixed["blanks"][-3:]
        self.assertEqual((turned["width"], turned["height"], turned["rotation_deg"]), (60, 30, -10))
        self.assertEqual((clicked["shape"], clicked["width"], clicked["height"]), ("rect", 60, 30))
        self.assertEqual((disc["shape"], disc["selected"]), ("round", False))
        self.assertEqual(len({b["id"] for b in fixed["blanks"]}), len(fixed["blanks"]))
        moved = blanks.correct(fixed, [{"op": "replace", "id": turned["id"], "shape": "rect", "x": 61, "y": 200,
                                        "width": 60, "height": 30}], Beam(shift=(2, 0)))
        self.assertEqual(next(b for b in moved["blanks"] if b["id"] == turned["id"])["centre"], [63, 200])

    def test_bad_corrections_are_refused(self):
        for edit in ({"op": "remove", "id": 99}, {"op": "move", "id": 1}, "x", {"op": "add", "outline": [[0, 0], [1, 1]]},
                     {"op": "add", "outline": [[0, 0], [50, 50], [50, 0], [0, 50]]},
                     {"op": "add", "x": 5, "y": None, "width": 5, "height": 5},
                     {"op": "add", "x": 5, "y": 5, "width": float("nan"), "height": 5}):
            with self.subTest(edit=edit), self.assertRaises(PlacementError):
                blanks.correct(self.found, [edit], self.beam)
        edited = {**self.found, "thickness_mm": 5}
        for call in (lambda: blanks.correct(edited, [], self.beam), lambda: blanks.preview(SQUARE, edited, self.beam),
                     lambda: blanks.preview(SQUARE, None, self.beam)):
            with self.assertRaises(PlacementError):
                call()
        off = find(Scene().rect(5, 100, 60, 30))
        with self.assertRaises(PlacementError):
            blanks.correct(off, [{"op": "accept", "id": off["blanks"][0]["id"]}], self.beam)

    def test_each_blank_gets_the_design_along_its_long_side(self):
        shown = blanks.preview(SQUARE, self.found, self.beam, margin_mm=5)
        self.assertTrue(shown["ok"], shown["reason"])
        self.assertEqual([p["id"] for p in shown["placements"]],
                         [b["id"] for b in self.found["blanks"] if b["selected"]])
        turns = {p["id"]: p["transform"]["rotation_deg"] for p in shown["placements"]}
        self.assertAlmostEqual(turns[self.left["id"]], 10, delta=.4)
        self.assertAlmostEqual(abs(turns[self.upright["id"]]), 85, delta=.4)
        for p in shown["placements"]:
            blank = next(b for b in self.found["blanks"] if b["id"] == p["id"])
            self.assertLess(math.dist(apply(p["transform"], 10, 5), blank["centre"]), .001)
            self.assertAlmostEqual(p["transform"]["scale"], 1)
            self.assertAlmostEqual(p["clearance_mm"], 11, delta=.4)          # (30 - 8) / 2
        codes = {w["code"] for w in shown["warnings"]}
        self.assertLessEqual({"uncalibrated", "which_way_up", "unseen"}, codes)
        json.dumps(shown, allow_nan=False)

    def test_margin_holes_and_overlap_block_the_placement(self):
        self.assertFalse(blanks.preview(SQUARE, self.found, self.beam, margin_mm=12)["ok"])
        shifted = blanks.preview(SQUARE, self.found, self.beam, offset_mm=(25, 0))
        self.assertFalse(shifted["ok"])
        self.assertIn("crosses", shifted["placements"][0]["reason"])
        with self.assertRaises(PlacementError):
            blanks.export(SQUARE, shifted, {"confirmed": True})
        holed = find(Scene().rect(100, 100, 60, 30).disc(100, 100, 5, 8))
        self.assertTrue(blanks.preview(SQUARE.replace(b'<path d="M3 3h4"', b'<path d="M3 3h1"'), holed, self.beam)["ok"])
        crossing = SQUARE.replace(b"M3 3h4", b"M3 5h14")
        self.assertFalse(blanks.preview(crossing, holed, self.beam)["ok"])
        twice = blanks.correct(self.found, [{"op": "add", "x": 70, "y": 62, "width": 60, "height": 30}], self.beam)
        self.assertIn("overlap", blanks.preview(SQUARE, twice, self.beam)["reason"])
        with self.assertRaises(PlacementError):
            blanks.preview(SQUARE, self.found, self.beam, ids=[self.doubtful["id"]])
        self.assertFalse(blanks.preview(SQUARE, self.found, self.beam, ids=[])["ok"])

    def test_nothing_is_exported_without_the_matching_confirmation(self):
        shown = blanks.preview(SQUARE, self.found, self.beam)
        other = blanks.preview(SQUARE, self.found, self.beam, turns={self.left["id"]: 180})
        with self.assertRaises(PlacementError):
            blanks.export(SQUARE, shown, None)
        with self.assertRaises(PlacementError):
            blanks.export(SQUARE, shown, blanks.confirm(other, other["preview_id"]))
        with self.assertRaises(PlacementError):
            blanks.confirm({**shown, "bounds_mm": [0, 0, 1, 1]}, shown["preview_id"])
        record = blanks.confirm(shown, shown["preview_id"])
        with self.assertRaises(PlacementError):
            blanks.export(SQUARE.replace(b"M3 3h4", b"M3 3h5"), shown, record)
        browser = json.loads(json.dumps(shown).replace(".0,", ","))          # as JavaScript would send it back
        result = blanks.export(SQUARE, browser, record)
        self.assertEqual(result["svg"].count("<path"), 4)
        self.assertEqual({c["colour"] for c in result["layers"]}, {"#ff0000", "#0000ff"})
        self.assertEqual(result["lightburn"]["upload"]["origin"], "center")
        self.assertTrue(blanks.check_job(result, result["bounds_mm"])["ok"])

    def test_accuracy_warning_follows_the_calibration(self):
        def codes(beam):
            return {w["code"] for w in blanks.preview(SQUARE, self.found, beam)["warnings"]}
        self.assertIn("uncalibrated", codes(Beam()))
        self.assertFalse({"uncalibrated", "outside_calibration"} & codes(Beam(True)))
        self.assertIn("outside_calibration", codes(Beam(True, covered=False)))


if __name__ == "__main__":
    unittest.main()
