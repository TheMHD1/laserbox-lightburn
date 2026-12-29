"""Sheet outlines, the offcut store and placement. Synthetic photos and temporary folders only."""
from io import BytesIO
import json
import math
import os
from pathlib import Path
import random
import shutil
import subprocess
import tempfile
import threading
import unittest

from PIL import Image, ImageDraw, ImageFilter

from laserbox.grid_camera import GridCamera
from laserbox.shop import offcuts as O
from laserbox.shop import trace as T
from laserbox.shop.align import BeamMap
from laserbox.stock_camera import StockPlane

ROOT = Path(__file__).resolve().parents[1]
AUDIT = Path.home()/".local/share/laserbox-audit"
PHOTOS = sorted((AUDIT/"camera-20261229").glob("*.jpg"))
GRID = AUDIT/"usb-20261229T010323Z-0xUI/config/points.json"


def bed(draw=None, *, seed=1, colour=(195, 193, 188), light=.35, blur=1.2):
    """Dark honeycomb with thin bright wires, and an optional sheet drawn by draw(d, at)."""
    s = 2
    r = random.Random(seed)
    image = Image.new("RGB", (1960*s, 1160*s), (9, 7, 11))
    d = ImageDraw.Draw(image)
    for j in range(38):
        for i in range(51):
            x, y = (i*40+(j % 2)*20)*s, j*32*s
            tone = r.randrange(35, 120)
            d.arc((x-20*s, y-20*s, x+20*s, y+20*s), 200, 340, fill=(tone, tone-5, tone-8), width=s+1)
    sheet = Image.new("L", image.size, 0)
    if draw:
        draw(ImageDraw.Draw(sheet), lambda x, y: (x*4*s, y*4*s))
    lamp = Image.new("L", (7, 5))
    lamp.putdata([int(255*(1-light+light*math.exp(-((i-4)**2+(j-1)**2)/8))) for j in range(5) for i in range(7)])
    lamp = lamp.resize(image.size, Image.Resampling.BICUBIC)
    lit = Image.merge("RGB", [lamp.point([int(v*c/255) for v in range(256)]) for c in colour])
    image.paste(lit, (0, 0), sheet)
    image = image.resize(T.SIZE, Image.Resampling.BOX).filter(ImageFilter.GaussianBlur(blur/2))
    data = BytesIO()
    image.save(data, "JPEG", quality=88)
    with Image.open(data) as again:
        return again.convert("RGB")


def rect(l, t, r, b):
    return [[l, t], [r, t], [r, b], [l, b]]


def off(points, truth):
    edges = list(zip(truth, truth[1:]+truth[:1]))
    return max(min(T.to_segment(p, a, b)[0] for a, b in edges) for p in points)


SHEET = [(60, 40), (330, 55), (320, 210), (180, 205), (178, 250), (55, 240)]


def drawn(d, at):
    d.polygon([at(*p) for p in SHEET], fill=255)
    d.rectangle([*at(90, 80), *at(150, 130)], fill=0)
    d.ellipse([*at(220, 100), *at(260, 140)], fill=0)
    d.line([at(280, 80), at(300, 80), at(300, 100), at(280, 100), at(280, 80)], fill=0, width=5)


class DetectTest(unittest.TestCase):
    def test_outline_holes_and_marks(self):
        photo = bed(drawn)
        result = O.detect_sheet(photo, thickness=3)
        self.assertEqual(len(result["pieces"]), 1)
        piece = result["pieces"][0]
        self.assertLess(off(piece["outline"], SHEET), .8)
        self.assertLess(off(SHEET, piece["outline"]), 1)
        self.assertEqual([h["kind"] for h in sorted(piece["holes"], key=lambda h: h["kind"])],
                         ["mark", "opening", "opening"])
        square = next(h["points"] for h in piece["holes"] if off(h["points"], rect(90, 80, 150, 130)) < 1)
        self.assertLess(off(rect(90, 80, 150, 130), square), 1)
        truth = abs(T.area(SHEET))-3000-math.pi*400-20**2
        self.assertAlmostEqual(piece["area_mm2"], truth, delta=.01*truth)
        self.assertEqual(piece["touches"], [])
        self.assertGreater(piece["edge_error_mm"], .8)
        self.assertTrue(result["warnings"])

    def test_two_sheets_and_a_piece_inside_a_cutout(self):
        def draw(d, at):
            d.rectangle([*at(20, 20), *at(250, 250)], fill=255)
            d.rectangle([*at(60, 60), *at(200, 200)], fill=0)
            d.rectangle([*at(100, 100), *at(150, 150)], fill=255)
            d.rectangle([*at(300, 40), *at(400, 120)], fill=255)
        pieces = O.detect_sheet(bed(draw))["pieces"]
        self.assertEqual([round(p["area_mm2"], -2) for p in pieces], [33300, 8000, 2500])
        self.assertEqual([h["kind"] for h in pieces[0]["holes"]], ["opening"])

    def test_sheet_past_the_view_is_flagged(self):
        photo = bed(lambda d, at: d.rectangle([*at(-5, -5), *at(300, 150)], fill=255))
        piece = O.detect_sheet(photo)["pieces"][0]
        self.assertEqual(piece["touches"], ["left", "top"])
        self.assertTrue(any("out of view" in w for w in piece["warnings"]))

    def test_pale_cut_line_is_left_out(self):
        photo = bed(lambda d, at: d.rectangle([*at(40, 40), *at(300, 250)], fill=255), light=.1)
        d = ImageDraw.Draw(photo)
        d.line([(400, 400), (560, 400), (560, 560), (400, 560), (400, 400)], fill=(222, 221, 216), width=2)
        piece = O.detect_sheet(photo)["pieces"][0]
        self.assertEqual([h["kind"] for h in piece["holes"]], ["faint"])
        left, top, right, bottom = T.bounds(piece["holes"][0]["points"])
        self.assertTrue(left < 100 and top < 100 and right > 140 and bottom > 140)
        self.assertTrue(right-left < 48 and bottom-top < 48)
        self.assertTrue(any("cut part" in w for w in piece["warnings"]))

    def test_abstains_when_unsure(self):
        whole = lambda d, at: d.rectangle([*at(-5, -5), *at(495, 295)], fill=255)
        middle = lambda d, at: d.rectangle([*at(60, 60), *at(300, 200)], fill=255)
        bare = bed()
        clear = Image.blend(bare, bed(middle), .12)          # honeycomb still shows through
        soft = Image.new("RGB", T.SIZE)
        soft.putdata([(int(20+180*x/1960),)*3 for _ in range(1160) for x in range(1960)])
        for name, photo in (("bare", bare), ("clear", clear), ("black", bed(middle, colour=(35, 34, 36))),
                            ("full", bed(whole)), ("gradient", soft)):
            with self.assertRaisesRegex(O.OffcutError, "by hand", msg=name):
                O.detect_sheet(photo)

    def test_beam_map_moves_the_outline_but_not_the_overlay(self):
        class Moved(BeamMap):
            calibrated = True
            def photo_to_bed(self, x, y, thickness):
                return x+5, y-4
            def bed_to_photo(self, x, y, thickness):
                return x-5, y+4
            def covers(self, x, y, thickness):
                return x < 400
        photo = bed(lambda d, at: d.rectangle([*at(60, 60), *at(300, 200)], fill=255))
        result = O.detect_sheet(photo, thickness=3, beam_map=Moved())
        piece = result["pieces"][0]
        self.assertLess(off(piece["outline"], rect(65, 56, 305, 196)), .6)
        self.assertLess(off(piece["overlay"]["outline"], rect(60, 60, 300, 200)), .6)
        self.assertTrue(result["calibrated"])
        self.assertEqual(result["warnings"], [])

    def test_coloured_and_brown_sheets(self):
        middle = lambda d, at: d.rectangle([*at(60, 60), *at(300, 200)], fill=255)
        for colour in ((170, 125, 80), (200, 30, 30), (30, 60, 190)):
            piece = O.detect_sheet(bed(middle, colour=colour))["pieces"][0]
            self.assertAlmostEqual(piece["area_mm2"], 240*140, delta=400)


class PlacementTest(unittest.TestCase):
    outline = rect(0, 0, 200, 100)

    def check(self, outline, holes, artwork, margin, found):
        clear = O.verify(outline, holes, artwork, margin, found["center"], found["rotation_deg"])
        self.assertIsNotNone(clear)
        self.assertGreater(clear, margin)

    def test_true_outline_beats_the_bounding_box(self):
        # An L-shaped part fits round a corner cut-out where its box cannot.
        sheet = [[0, 0], [100, 0], [100, 40], [40, 40], [40, 100], [0, 100]]
        part = {"paths": [{"closed": True, "points": [[0, 0], [90, 0], [90, 30], [30, 30], [30, 90], [0, 90]]}]}
        found = O.place(sheet, [], part, 2, rotate="none")
        self.check(sheet, [], part, 2, found)
        self.assertIsNone(O.place(sheet, [], {"width": 90, "height": 90}, 2))
        # Turned stock needs turned artwork.
        turned = [[100-x, 100-y] for x, y in sheet]
        self.assertIsNone(O.place(turned, [], part, 2, rotate="none"))
        found = O.place(turned, [], part, 2, rotate="quarter")
        self.assertEqual(found["rotation_deg"], 180)
        self.check(turned, [], part, 2, found)

    def test_diagonal_rotation(self):
        slot = [[10, 0], [150, 140], [140, 150], [0, 10]]
        bar = {"width": 150, "height": 6}
        self.assertIsNone(O.place(slot, [], bar, 1, rotate="quarter"))
        found = O.place(slot, [], bar, 1)
        self.assertEqual(found["rotation_deg"] % 180, 45)
        self.check(slot, [], bar, 1, found)

    def test_holes_margin_and_material_round_a_hole(self):
        holes = [rect(80, 0, 90, 100)]
        found = O.place(self.outline, holes, {"width": 95, "height": 80}, 5)
        self.assertGreater(found["bounds"][0], 95)
        self.assertIsNone(O.place(self.outline, holes, {"width": 101, "height": 80}, 5, rotate="none"))
        # A closed shape is solid, so it may not be laid round a hole in the sheet.
        ring = {"paths": [{"closed": True, "points": rect(0, 0, 60, 60)}]}
        self.assertIsNone(O.verify(self.outline, [rect(95, 45, 105, 55)], ring, 1, [100, 50]))
        self.assertIsNotNone(O.verify(self.outline, [], ring, 1, [100, 50]))

    def test_tight_fit_and_strict_margin(self):
        part = {"width": 189.6, "height": 89.6}
        found = O.place(self.outline, [], part, 5, rotate="none")
        self.check(self.outline, [], part, 5, found)
        self.assertIsNone(O.verify(self.outline, [], {"width": 190, "height": 90}, 5, [100, 50]))
        self.assertIsNone(O.place(self.outline, [], {"width": 190, "height": 90}, 5))

    def test_corner_choice(self):
        room = O.place(self.outline, [], {"width": 20, "height": 20}, 3)
        corner = O.place(self.outline, [], {"width": 20, "height": 20}, 3, prefer="corner")
        self.assertGreater(room["clearance_mm"], 38)
        self.assertLess(max(corner["bounds"][:2]), 6)

    def test_open_lines_and_segments(self):
        segments = [(0, 0, 40, 0, 300), (40, 0, 40, 30, 300), (40, 30, 0, 0, 300), (0, 0, 5, 50, 0), (5, 50, 30, 50, 200)]
        art = O.artwork_from_segments(segments)
        self.assertEqual([p["closed"] for p in art["paths"]], [True, False])
        found = O.place(self.outline, [rect(90, 40, 110, 60)], art, 4)
        self.check(self.outline, [rect(90, 40, 110, 60)], art, 4, found)

    def test_random_sheets_against_sampled_distances(self):
        r = random.Random(11)
        fits = 0
        for _ in range(60):
            n = r.randrange(5, 9)
            sheet = [[100+r.uniform(40, 95)*math.cos(2*math.pi*k/n), 100+r.uniform(40, 95)*math.sin(2*math.pi*k/n)]
                     for k in range(n)]
            hx, hy = r.uniform(70, 130), r.uniform(70, 130)
            holes = [rect(hx-8, hy-8, hx+8, hy+8)]
            m = r.randrange(3, 7)
            part = {"paths": [{"closed": True, "points": [
                [r.uniform(8, 30)*math.cos(2*math.pi*k/m), r.uniform(8, 30)*math.sin(2*math.pi*k/m)] for k in range(m)]}]}
            margin = r.uniform(0, 5)
            found = O.place(sheet, holes, part, margin)
            if not found:
                continue
            fits += 1
            paths, _ = O._Artwork(part).turned(found["rotation_deg"])
            moved = [(x+found["center"][0], y+found["center"][1]) for x, y in paths[0][0]]
            edges = [(a, b) for s in (sheet, holes[0]) for a, b in zip(s, s[1:]+s[:1])]
            for a, b in zip(moved, moved[1:]+moved[:1]):
                for k in range(41):
                    p = a[0]+(b[0]-a[0])*k/40, a[1]+(b[1]-a[1])*k/40
                    self.assertTrue(T.inside(sheet, *p) and not T.inside(holes[0], *p))
                    self.assertGreater(min(T.to_segment(p, *e)[0] for e in edges), margin)
        self.assertGreater(fits, 30)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_agrees_with_the_dashboard_placement_helper(self):
        """laserbox/connect/web/offcuts.js on the same rectangles, both directions.

        The helper pads the box, so its margin at a corner is up to 1.41 times the distance used here.
        """
        r = random.Random(3)
        cases = []
        for _ in range(50):
            n = r.randrange(4, 9)
            sheet = [[round(200+r.uniform(50, 130)*math.cos(2*math.pi*k/n), 1),
                      round(140+r.uniform(50, 130)*math.sin(2*math.pi*k/n), 1)] for k in range(n)]
            boxes = []
            for _ in range(r.randrange(3)):
                x, y = r.randrange(120, 260), r.randrange(80, 180)
                boxes.append([x, y, x+r.randrange(5, 40), y+r.randrange(5, 40)])
            cases.append({"allowed": sheet, "excluded": boxes, "width": r.randrange(15, 120),
                          "height": r.randrange(10, 90), "margin": r.randrange(1, 6)})
        found = [O.place(c["allowed"], [rect(*b) for b in c["excluded"]], {"width": c["width"], "height": c["height"]},
                         c["margin"], rotate="none") for c in cases]
        code = ("const a=require(process.argv[1]);const {cases,centres}=JSON.parse(require('fs').readFileSync(0));"
                "console.log(JSON.stringify(cases.map((c,i)=>[a.suggest(c),centres[i]&&"
                "a.verify({...c,margin:c.margin/Math.SQRT2},centres[i])])))")
        answers = json.loads(subprocess.run(
            ["node", "-e", code, str(ROOT/"laserbox/connect/web/offcuts.js")], check=True, capture_output=True, timeout=60,
            input=json.dumps({"cases": cases, "centres": [f and f["center"] for f in found]}).encode()).stdout)
        both = 0
        for case, mine, (theirs, checked) in zip(cases, found, answers):
            if mine:
                self.assertTrue(checked["ok"], checked)
            if theirs["ok"]:
                both += 1
                holes = [rect(*b) for b in case["excluded"]]
                self.assertIsNotNone(mine, case)
                self.assertIsNotNone(O.verify(case["allowed"], holes, {"width": case["width"], "height": case["height"]},
                                              case["margin"], theirs["center"]))
        self.assertGreater(both, 15)
        self.assertLess(both, 50)


class ShelfTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)/"Offcuts"
        self.shelf = O.Shelf(self.folder)
        self.desk = O.OffcutDesk(self.shelf)

    def add(self, w, h, material="White acrylic", thickness=3, holes=()):
        return self.shelf.add(rect(10, 10, 10+w, 10+h), [{"kind": "opening", "points": x} for x in holes],
                              material=material, thickness=thickness)

    def test_detect_confirm_save(self):
        draft = self.desk.detect(bed(drawn), thickness=3, beam_map=BeamMap.identity())
        json.dumps(draft, allow_nan=False)
        self.assertTrue(draft["ok"])
        self.assertIn("Confirm", self.desk.save(draft["id"], {"material": "Birch"})["reason"])
        self.assertFalse(self.desk.confirm(draft["id"], "no")["ok"])
        self.assertFalse(self.folder.exists())
        holes = draft["pieces"][0]["holes"]
        mark = next(n for n, h in enumerate(holes) if h["kind"] == "mark")
        opening = next(n for n, h in enumerate(holes) if h["kind"] == "opening")
        self.assertFalse(self.desk.confirm(draft["id"], draft["digest"], allow=[opening])["ok"])
        self.assertFalse(self.desk.confirm(draft["id"], draft["digest"], piece=4)["ok"])
        self.assertTrue(self.desk.confirm(draft["id"], draft["digest"], allow=[mark])["ok"])
        self.assertFalse(self.desk.save(draft["id"], {"material": ""})["ok"])
        saved = self.desk.save(draft["id"], {"material": "Birch", "note": "Shelf B"})["piece"]
        self.assertEqual((saved["id"], len(saved["holes"]), saved["thickness"], saved["status"]), (1, 2, 3, "shelf"))
        self.assertEqual(T.bounds(saved["outline"])[:2], (0, 0))
        self.assertGreater(len(saved["thumbnail"]), 500)
        self.assertIn("already", self.desk.save(draft["id"], {"material": "Birch"})["reason"])
        if os.name != "nt":
            self.assertEqual(self.shelf.path.stat().st_mode & 0o777, 0o600)
        if os.name != "nt":
            self.assertEqual(self.folder.stat().st_mode & 0o777, 0o700)
        # The confirmed sheet is still on the bed, so artwork can be placed there directly.
        spot = self.desk.fit_on_bed(draft["id"], {"width": 40, "height": 20}, 4)
        self.assertGreater(spot["placement"]["bounds"][0], 55)
        self.assertFalse(self.desk.fit_on_bed(draft["id"], {"width": 400, "height": 250}, 4)["ok"])

    def test_abstention_offers_manual_corners(self):
        refused = self.desk.detect(bed())
        self.assertFalse(refused["ok"])
        self.assertIn("by hand", refused["reason"])
        draft = self.desk.manual({"outline": rect(20, 20, 120, 90), "holes": [rect(40, 40, 60, 60)]}, thickness=3)
        self.assertEqual(draft["pieces"][0]["area_mm2"], 6600)
        self.desk.confirm(draft["id"], draft["digest"])
        self.assertEqual(self.desk.save(draft["id"], {"material": "Clear"})["piece"]["source"], "manual")
        bow = [[10, 10], [60, 60], [60, 10], [10, 60]]
        for bad in (None, {}, {"outline": bow}, {"outline": [[1, 1], [2, 2]]}, {"outline": rect(0, 0, 600, 20)},
                    {"outline": rect(0, 0, 50, 20), "holes": [bow]}, {"outline": rect(0, 0, 50, 20), "extra": 1}):
            self.assertFalse(self.desk.manual(bad)["ok"], bad)

    def test_smallest_suitable_piece_first(self):
        big, holed, small = self.add(300, 200), self.add(120, 100, holes=[rect(60, 40, 90, 80)]), self.add(110, 80)
        self.add(60, 40)
        self.add(110, 70, material="Birch")
        self.add(110, 70, thickness=5)
        answer = self.desk.fit({"width": 90, "height": 60}, 4, material="white ACRYLIC", thickness=3)
        self.assertEqual([m["piece"]["id"] for m in answer["matches"]], [small["id"], big["id"]])
        self.assertTrue(answer["complete"])
        self.assertEqual(answer["considered"], 4)
        self.assertEqual(self.desk.fit({"width": 70, "height": 20}, 4, material="White acrylic", thickness=3,
                                       limit=2)["matches"][0]["piece"]["id"], small["id"])
        self.shelf.update(small["id"], status="used")
        answer = self.desk.fit({"width": 90, "height": 60}, 4, material="White acrylic", thickness=3)
        self.assertEqual([m["piece"]["id"] for m in answer["matches"]], [big["id"]])
        self.assertTrue(holed)
        json.dumps(answer, allow_nan=False)
        self.assertEqual(self.desk.fit({"width": 480, "height": 280}, 4)["matches"], [])
        for bad in ({}, {"width": -1, "height": 3}, {"paths": []}, {"paths": [{"points": [[0, 0], [1, "x"]], "closed": True}]}):
            self.assertFalse(self.desk.fit(bad, 4)["ok"])

    def test_used_area_needs_confirmation(self):
        piece = self.add(200, 100)
        part = {"paths": [{"closed": True, "points": rect(0, 0, 80, 60)}, {"closed": True, "points": rect(20, 20, 40, 40)}]}
        spot = self.desk.fit(part, 5, prefer="corner")["matches"][0]["placement"]
        before = self.shelf.path.read_bytes()
        use = self.desk.preview_use(piece["id"], part, spot["center"], spot["rotation_deg"], job="Sign")
        self.assertEqual(len(use["used"]), 1)
        self.assertAlmostEqual(use["area_after_mm2"], 20000-4800, delta=60)
        self.assertFalse(self.desk.confirm_use(use["id"], "x")["ok"])
        self.assertEqual(self.shelf.path.read_bytes(), before)
        second = self.desk.preview_use(piece["id"], part, spot["center"], spot["rotation_deg"])
        after = self.desk.confirm_use(use["id"], use["digest"])["piece"]
        self.assertEqual((after["holes"][-1]["kind"], after["jobs"][0]["note"]), ("used", "Sign"))
        self.assertAlmostEqual(after["area_mm2"], use["area_after_mm2"], delta=.1)
        self.assertFalse(self.desk.confirm_use(use["id"], use["digest"])["ok"])
        self.assertIn("changed", self.desk.confirm_use(second["id"], second["digest"])["reason"])
        self.assertFalse(self.desk.preview_use(piece["id"], part, spot["center"])["ok"])
        again = self.desk.fit(part, 5, rotate="none")["matches"][0]["placement"]
        self.assertGreater(again["bounds"][0], spot["bounds"][2]+5)

    def test_nothing_is_removed_silently(self):
        one = self.add(100, 50)
        self.assertFalse(self.desk.purge(one["id"], confirm=True)["ok"])
        self.desk.update(one["id"], {"status": "deleted"})
        self.assertEqual(self.desk.list()["pieces"], [])
        self.assertEqual(len(self.desk.list(["deleted"])["pieces"]), 1)
        self.assertFalse(self.desk.purge(one["id"])["ok"])
        self.assertTrue(self.desk.purge(one["id"], confirm=True)["ok"])
        self.assertEqual(self.add(100, 50)["id"], 2)            # numbers on labels are not reused
        for bad in ({}, {"status": "gone"}, {"area_mm2": 1}, {"note": "x"*400}, {"material": " "}):
            self.assertFalse(self.desk.update(2, bad)["ok"])
        self.assertFalse(self.desk.update(True, {"note": "x"})["ok"])

    def test_damaged_or_full_store_is_left_alone(self):
        self.add(100, 50)
        good = self.shelf.path.read_bytes()
        for bad in (good[:-9], b"[]", b"", good.replace(b'"version":1', b'"version":2')):
            self.shelf.path.write_bytes(bad)
            for call in (lambda: self.add(50, 50), self.shelf.pieces, lambda: self.shelf.update(1, status="used")):
                with self.assertRaises(O.OffcutError):
                    call()
            self.assertEqual(self.shelf.path.read_bytes(), bad)
        self.shelf.path.write_bytes(good)
        limit, O.MAX_PIECES = O.MAX_PIECES, 1
        try:
            with self.assertRaisesRegex(O.OffcutError, "Purge"):
                self.add(50, 50)
        finally:
            O.MAX_PIECES = limit
        self.assertEqual(self.shelf.path.read_bytes(), good)
        other = self.folder/"other.json"
        os.rename(self.shelf.path, other)
        try:
            os.symlink(other, self.shelf.path)
        except OSError as exc:
            if os.name == "nt" and getattr(exc, "winerror", None) == 1314:
                return  # No permission to make symlinks on this account.
            raise
        with self.assertRaises(O.OffcutError):
            self.add(50, 50)
        self.assertEqual(other.read_bytes(), good)

    def test_failed_write_keeps_the_old_file(self):
        self.add(100, 50)
        good, write = self.shelf.path.read_bytes(), O.write_private
        def fail(path, data):
            raise OSError("disk full")
        O.write_private = fail
        try:
            with self.assertRaisesRegex(O.OffcutError, "could not be saved"):
                self.add(50, 50)
        finally:
            O.write_private = write
        self.assertEqual(self.shelf.path.read_bytes(), good)
        self.assertEqual(sorted(os.listdir(self.folder)), [".offcuts.lock", "offcuts.json"])

    def test_writers_do_not_lose_each_other(self):
        def work():
            other = O.Shelf(self.folder)       # its own lock object, as a second process would have
            for _ in range(5):
                other.add(rect(0, 0, 50, 50), [], material="Birch", thickness=3)
        threads = [threading.Thread(target=work) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(p["id"] for p in self.shelf.pieces()), list(range(1, 31)))


@unittest.skipUnless(PHOTOS and GRID.is_file(), "private bed photos are not on this computer")
class RealPhotoTest(unittest.TestCase):
    """White acrylic, two large cut-outs open at the top, two small slots, a faint cut square."""

    def test_white_acrylic_sheet(self):
        plane = StockPlane(GridCamera.load(GRID), 3)
        areas = []
        for path in PHOTOS:
            photo = plane.jpeg(path.read_bytes(), editor=True)
            result = O.detect_sheet(photo, thickness=3)
            piece = result["pieces"][0]
            areas.append(piece["area_mm2"])
            self.assertEqual(sorted({"top", "bottom"}-set(piece["touches"])), [])
            kinds = [h["kind"] for h in piece["holes"]]
            self.assertEqual(kinds.count("opening"), 2, path.name)
            self.assertIn("faint", kinds)
            # The two big cut-outs are not sheet, the wide right side is.
            for x, y, solid in ((100, 100, False), (250, 15, False), (400, 150, True), (100, 250, True), (187, 100, True)):
                self.assertEqual(T.inside(piece["outline"], x, y), solid, (path.name, x, y))
            spot = O.place(piece["outline"], [h["points"] for h in piece["holes"]], {"width": 150, "height": 200}, 4)
            self.assertGreater(spot["clearance_mm"], 4)
        self.assertLess(max(areas)-min(areas), .01*max(areas))


if __name__ == "__main__":
    unittest.main()
