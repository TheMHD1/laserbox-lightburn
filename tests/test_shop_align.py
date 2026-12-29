"""Camera to beam matching on synthetic photos only. No machine and no real picture."""
import contextlib
from io import BytesIO, StringIO
import json
import math
from pathlib import Path
import random
import tempfile
import unittest

from laserbox.grid_camera import GridCamera
from laserbox.live_job import convert
from laserbox.shop import align
from laserbox.shop.align import AlignError, BeamMap, Found, Mark
from laserbox.stock_camera import SIZE, StockPlane

from laserbox.tools import make_alignment_job as tool

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None

GRID = "a"*64
OVER = 16                        # supersampling of drawn lines


def fisheye():
    """A made-up lens with dense pixels in the middle and sparse ones at the sides."""
    def node(i, j):
        x, y = (i-25.5)*10, (j-15.5)*10
        k = 1115*math.atan(math.hypot(x, y)/177)/math.hypot(x, y)
        return {"x": round(1300+k*x), "y": round(972+k*y)}
    return {"type": "second", "focus": 3,
            "points": [[node(i, j) for i in range(50)] for j in range(30)]}


def draw(image, points, width, shade):
    """An antialiased polyline in pixel-centre coordinates."""
    xs, ys = zip(*points)
    x0, y0 = math.floor(min(xs))-4, math.floor(min(ys))-4
    w, h = math.ceil(max(xs))+5-x0, math.ceil(max(ys))+5-y0
    ink = Image.new("L", (w*OVER, h*OVER))
    ImageDraw.Draw(ink).line([((x-x0+.5)*OVER, (y-y0+.5)*OVER) for x, y in points],
                             fill=255, width=max(1, round(width*OVER)))
    image.paste(Image.new(image.mode, (w, h), shade), (x0, y0),
                ink.resize((w, h), Image.Resampling.BOX))


def paper(shade=170, seed=1, noise=4):
    """Uneven light and grain."""
    rng = random.Random(seed)
    image = Image.linear_gradient("L").resize(SIZE).point(lambda v: shade-25+v//5)
    grain = Image.frombytes("L", (490, 290), bytes(
        int(max(0, min(255, rng.gauss(128, noise*6)))) for _ in range(490*290)))
    return Image.blend(image, grain.resize(SIZE, Image.Resampling.BILINEAR), .12)


def view_with(marks, move, *, shade=45, width=.9, image=None):
    """Corrected view in which every bed point p shows up at move(p)."""
    image = image or paper()
    for m in marks:
        r = m.size/2
        for a, b in (((m.x-r, m.y), (m.x+r, m.y)), ((m.x, m.y-r), (m.x, m.y+r))):
            draw(image, [(x*4-.5, y*4-.5) for x, y in map(move, (a, b))], width, shade)
    return image


def seen(move, *, marks=None, thickness=3.0, noise=0.0, seed=1):
    rng = random.Random(seed)
    out = []
    for m in marks or align.plan_marks():
        x, y = move((m.x, m.y))
        out.append(Found(m.name, (m.x, m.y), (x+rng.gauss(0, noise), y+rng.gauss(0, noise)),
                         thickness))
    return out


def turn(p, angle=.004, scale=1.0, dx=.3, dy=-.6):
    x, y = p[0]-245, p[1]-145
    return (245+dx+scale*(x*math.cos(angle)-y*math.sin(angle)),
            145+dy+scale*(x*math.sin(angle)+y*math.cos(angle)))


def bulge(p, k=1.2):
    x, y = (p[0]-235)/245, (p[1]-135)/245
    r = math.hypot(x, y)
    return p[0]-k*4*x*r*r, p[1]-k*4*y*r*r-.5


class MapTests(unittest.TestCase):
    def test_uncalibrated_is_identity_and_says_so(self):
        for beam in (BeamMap(), BeamMap.identity(GRID, "Because."),
                     BeamMap.open("/nonexistent/beam.json", GRID)):
            self.assertFalse(beam.calibrated)
            self.assertEqual(beam.photo_to_bed(12, 34.5, 3), (12.0, 34.5))
            self.assertEqual(beam.bed_to_photo(12, 34.5, 3), (12.0, 34.5))
            self.assertFalse(beam.covers(245, 145, 3))
            self.assertEqual((beam.model, beam.area, beam.residuals), ("identity", None, {}))
            self.assertTrue(beam.reason)
            json.dumps(beam.describe())
            with self.assertRaises(AlignError):
                beam.save("/nonexistent/beam.json")

    def test_both_directions_agree_everywhere(self):
        for move in (turn, bulge):
            beam = align.fit(seen(move, noise=.02), GRID)
            for x in range(0, 491, 35):
                for y in range(0, 291, 29):
                    p = beam.bed_to_photo(x, y, 3)
                    self.assertLess(math.dist(beam.photo_to_bed(*p, 3), (x, y)), 1e-3)

    def test_correction_points_from_photo_to_bed(self):
        beam = align.fit(seen(lambda p: (p[0]-1, p[1]+.5)), GRID)
        self.assertLess(math.dist(beam.photo_to_bed(200, 100, 3), (201, 99.5)), 1e-9)
        self.assertLess(math.dist(beam.bed_to_photo(200, 100, 3), (199, 100.5)), 1e-6)

    def test_nothing_is_guessed_for_another_thickness(self):
        beam = align.fit(seen(turn), GRID)
        self.assertNotEqual(beam.photo_to_bed(200, 100, 3.4), (200, 100))
        for thickness in (0, 2.4, 3.6, 10, None, float("nan"), "3"):
            self.assertEqual(beam.photo_to_bed(200, 100, thickness), (200, 100))
            self.assertEqual(beam.bed_to_photo(200, 100, thickness), (200, 100))
            self.assertFalse(beam.covers(200, 100, thickness))

    def test_outside_the_area_holds_the_edge_correction(self):
        beam = align.fit(seen(bulge), GRID)
        x0, y0, x1, y1 = beam.area
        self.assertEqual(beam.area, (115, 65, 375, 225))
        self.assertTrue(beam.covers(245, 145, 3) and beam.covers(x0+.1, y0+.1, 3))
        self.assertFalse(beam.covers(x0-1, 145, 3) or beam.covers(245, y1+1, 3))
        px, py = beam.bed_to_photo(x1, 145, 3)
        edge = [a-b for a, b in zip(beam.photo_to_bed(px, py, 3), (px, py))]
        far = [a-b for a, b in zip(beam.photo_to_bed(px+80, py, 3), (px+80, py))]
        self.assertLess(math.dist(edge, far), .02)

    def test_save_load_and_refusals(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"beam.json"
            for move in (turn, bulge):
                beam = align.fit(seen(move, noise=.02), GRID)
                beam.save(path)
                again = BeamMap.load(path, GRID)
                self.assertTrue(again.calibrated)
                self.assertEqual(json.dumps(again.describe()), json.dumps(beam.describe()))
                self.assertLess(math.dist(again.photo_to_bed(170, 90, 3),
                                          beam.photo_to_bed(170, 90, 3)), 1e-9)
            self.assertEqual([p.name for p in Path(folder).iterdir()], ["beam.json"])
            good = json.loads(path.read_text())

            def refused(text, grid=GRID):
                path.write_text(text)
                with self.assertRaises(AlignError):
                    BeamMap.load(path, grid)
                beam = BeamMap.open(path, grid)
                self.assertFalse(beam.calibrated)
                self.assertEqual(beam.bed_to_photo(170, 90, 3), (170, 90))
                self.assertTrue(beam.reason)
                return beam.reason

            self.assertIn("grid has changed", refused(json.dumps(good), "b"*64))
            self.assertIn("grid has changed", refused(json.dumps(good), None))
            self.assertIn("version", refused(json.dumps(good | {"version": 2})))
            self.assertIn("photo size", refused(json.dumps(good | {"view": [1, 1, 490, 290]})))
            for text in ("", "{", "[]", "null", "[" * 100000, "{}", json.dumps(good)[:-40]):
                refused(text)
            for key in ("terms", "hull", "area", "thickness_range", "model", "residuals", "marks"):
                refused(json.dumps({k: v for k, v in good.items() if k != key}))
                refused(json.dumps(good | {key: None}))
            broken = json.loads(json.dumps(good))
            broken["terms"]["flat"][0][1] = 90          # would fold the map
            refused(json.dumps(broken))
            broken["terms"]["flat"][0][1] = float("nan")
            refused(json.dumps(broken))


class FitTests(unittest.TestCase):
    def model(self, move, **kw):
        beam = align.fit(seen(move, noise=.03, **kw), GRID)
        # Judge between the marks, where nothing was fitted.
        worst = max(math.dist(beam.photo_to_bed(*move((x, y)), 3), (x, y))
                    for x in range(120, 371, 25) for y in range(70, 221, 15))
        return beam, worst

    def test_uses_the_simplest_model_the_marks_support(self):
        for move, name in ((lambda p: (p[0]+.3, p[1]-.8), "offset"), (turn, "similarity"),
                           (lambda p: (p[0]*1.004, p[1]*.996), "affine"), (bulge, "smooth")):
            with self.subTest(name):
                beam, worst = self.model(move)
                self.assertEqual(beam.model, name)
                self.assertLess(worst, .15)
                r = beam.residuals
                # Leaving out a corner forces a guess beyond the other marks, so
                # for a curved error this number is higher than the real one.
                self.assertLess(r["left_out_rms"], .3 if name == "smooth" else .1)
                self.assertGreater(r["before_rms"], .3)
                self.assertLessEqual(r["rms"], r["left_out_rms"])

    def test_few_marks_never_get_a_smooth_model(self):
        marks = align.plan_marks(columns=3, rows=3)
        beam, _ = self.model(bulge, marks=marks)
        self.assertNotIn("smooth", beam.trials)

    def test_a_wrong_mark_is_dropped_with_a_reason(self):
        found = seen(turn, noise=.02)
        bad = found[7]
        found[7] = Found(bad.name, bad.bed, (bad.photo[0]+1.5, bad.photo[1]), 3.0)
        beam = align.fit(found, GRID)
        self.assertEqual([r["name"] for r in beam.rejected], [bad.name])
        self.assertIn("disagrees", beam.rejected[0]["reason"])
        self.assertLess(beam.residuals["left_out_max"], .1)

    def test_refuses_weak_evidence(self):
        good = seen(turn, noise=.02)
        lost = [Found(f.name, f.bed, None, 3.0, reason="Glare hides it.") for f in good]
        row = [f for f in good if f.bed[1] == 65]
        random.seed(3)
        wild = [Found(f.name, f.bed, (f.bed[0]+random.uniform(-3, 3),
                                      f.bed[1]+random.uniform(-3, 3)), 3.0) for f in good]
        near = seen(turn, marks=[Mark(str(i), 200+10*(i % 3), 100+10*(i//3)) for i in range(9)])
        for found in ([], good[:5], lost, good[:14]+lost[14:], row*3, wild, near):
            with self.assertRaises(AlignError):
                align.fit(found, GRID)
        with self.assertRaisesRegex(AlignError, "Glare"):
            align.fit(good[:14]+lost[14:], GRID)
        with self.assertRaises(AlignError):
            align.fit(good, None)

    def test_height_effect_is_reported_and_corrected(self):
        grown = lambda t: lambda p: turn(p, angle=0, scale=1-.004*(t-3))
        one = align.fit(seen(grown(3), noise=.02), GRID)
        self.assertEqual((one.height["tested"], one.height["changes_error"]), (False, None))
        both = align.fit(seen(grown(3), noise=.02)+seen(grown(8), thickness=8.0, noise=.02, seed=2),
                         GRID)
        self.assertTrue(both.height["tested"] and both.height["changes_error"])
        self.assertAlmostEqual(both.height["mm_per_mm"], .004*math.hypot(130, 80), delta=.03)
        self.assertEqual(both.thickness_range, (3, 8))
        self.assertLess(math.dist(both.photo_to_bed(*grown(5.5)((350, 90)), 5.5), (350, 90)), .05)
        same = align.fit(seen(turn, noise=.02)+seen(turn, thickness=8.0, noise=.02, seed=2), GRID)
        self.assertTrue(same.height["tested"])
        self.assertFalse(same.height["changes_error"])


class JobTests(unittest.TestCase):
    def test_default_job_is_light_short_and_accepted(self):
        for material in align.MATERIALS:
            marks = align.plan_marks()
            job = convert(align.job_gcode(marks, material), 3)
            self.assertEqual(len(marks), 20)
            self.assertFalse(job.warnings or job.raster or job.trimmed)
            self.assertLess(job.seconds, 60)
            self.assertLessEqual(job.peak_power, 350)
            self.assertEqual(job.marked, (110, 60, 380, 230))
            lit = job.outline()["powered"]
            self.assertEqual(len(lit), 40)
            for (ax, ay), (bx, by) in lit:          # one direction, no belt slack surprises
                self.assertAlmostEqual(math.dist((ax, ay), (bx, by)), 10)
                self.assertTrue(bx > ax or by > ay)

    def test_marks_stay_away_from_every_edge(self):
        for sheet, at in (((300, 200), None), ((490, 290), None), ((120, 90), (0, 0)),
                          ((160, 100), (330, 190)), ((400, 250), (10, 5))):
            left, top = at or ((490-sheet[0])/2, (290-sheet[1])/2)
            marks = align.plan_marks(sheet, at, columns=3, rows=3)
            convert(align.job_gcode(marks), 3)
            for m in marks:
                r = m.size/2
                self.assertGreaterEqual(min(m.x-r-left, left+sheet[0]-m.x-r,
                                            m.y-r-top, top+sheet[1]-m.y-r), 14.99)
                self.assertGreaterEqual(min(m.x-r, 490-m.x-r, m.y-r, 290-m.y-r), 14.99)

    def test_refuses_unsuitable_sheets_and_settings(self):
        for args, kw in ((((60, 60),), {}), (((500, 200),), {}), (((300, 200), (250, 0)), {}),
                         ((), {"inset": 5}), ((), {"columns": 2}), (((120, 90),), {"columns": 8}),
                         (((float("nan"), 200),), {})):
            with self.assertRaises(AlignError):
                align.plan_marks(*args, **kw)
        for kw in ({"power": 90}, {"power": 0}, {"speed": 2}, {"material": "steel"}):
            with self.assertRaises(AlignError):
                align.job_gcode(align.plan_marks(), **kw)
        with self.assertRaises(AlignError):
            align.job_gcode([Mark("A", 16, 100)])


@unittest.skipIf(Image is None, "Pillow is not installed")
class PhotoTests(unittest.TestCase):
    def test_sub_pixel_centres(self):
        marks = align.plan_marks()
        rng = random.Random(5)
        shift = {(m.x, m.y): (rng.uniform(-2.5, 2.5), rng.uniform(-2.5, 2.5)) for m in marks}
        for shade in (45, 240):
            image = paper(130)
            for m in marks:
                dx, dy = shift[m.x, m.y]
                view_with([m], lambda p: turn((p[0]+dx, p[1]+dy)), image=image, shade=shade)
            errors = []
            for f in align.find_marks(image, marks, 3):
                self.assertEqual(f.reason, "", f.name)
                dx, dy = shift[f.bed]
                errors.append(math.dist(f.photo, turn((f.bed[0]+dx, f.bed[1]+dy))))
            self.assertLess(max(errors), .08)        # a third of a pixel
            self.assertLess(align._rms(errors), .04)

    def test_far_marks_are_found_from_the_near_ones(self):
        """A 3 % size error moves the outer marks 6 mm, past the first search."""
        marks = align.plan_marks((450, 270), columns=6)
        move = lambda p: turn(p, angle=0, scale=.97)
        found = align.find_marks(view_with(marks, move), marks, 3)
        self.assertGreater(max(math.dist(move(f.bed), f.bed) for f in found), 6)
        for f in found:
            self.assertEqual(f.reason, "", f.name)
            self.assertLess(math.dist(f.photo, move(f.bed)), .08)

    def reason(self, change, image=None):
        mark = Mark("A1", 245, 145)
        image = image or paper()
        change(image, lambda *p, width=.9, shade=45: draw(
            image, [(x*4-.5, y*4-.5) for x, y in p], width, shade))
        found, = align.find_marks(image, [mark], 3)
        self.assertIsNone(found.photo)
        return found.reason

    def test_bad_marks_are_rejected_with_a_reason(self):
        flat, tall = ((240, 145), (250, 145)), ((245, 140), (245, 150))
        cases = {
            "No mark": lambda image, line: None,
            "faint": lambda image, line: (line(*flat, shade=150), line(*tall, shade=150)),
            "carries on": lambda image, line: (line((200, 145), (290, 145)), line(*tall)),
            "More than one": lambda image, line: (line(*flat), line(*tall),
                                                  line((239, 143), (251, 143))),
            "missing|No mark": lambda image, line: line(*flat),
            "size|missing": lambda image, line: (line((242, 145), (248, 145)), line(*tall)),
            "angle|squarely|straight": lambda image, line: (line((240, 144.6), (250, 145.4)),
                                                            line(*tall)),
        }
        for words, change in cases.items():
            with self.subTest(words):
                self.assertRegex(self.reason(change), words)
        self.assertRegex(self.reason(lambda *_: None, Image.new("L", SIZE, 255)), "Glare")
        # A sheet edge is a step, not a line.
        self.assertRegex(self.reason(lambda image, line: image.paste(30, (0, 0, 980, 1160))),
                         "No mark")

    def test_measures_a_plain_line(self):
        image = paper()
        draw(image, [(x*4-.5, y*4-.5) for x, y in ((279.3, 129.3), (318.2, 129.5))], .9, 45)
        line = align.measure_line(image, (280, 130), (320, 130))
        self.assertLess(math.dist(line.start, (279.3, 129.3)), .2)
        self.assertLess(math.dist(line.end, (318.2, 129.5)), .2)
        self.assertLess(abs(line.middle[1]-129.406), .03)
        with self.assertRaises(AlignError):
            align.measure_line(image, (100, 100), (140, 100))
        with self.assertRaises(AlignError):
            align.measure_line(image, (0, 1), (40, 1))

    @classmethod
    def photograph(cls, grid, marks, height, move, thickness_drawn=None):
        """A sensor JPEG of marks whose surface really sits at `height`."""
        sensor = Image.new("RGB", (2592, 1944), (168, 170, 172))
        plane = StockPlane(grid, height)
        for m in marks:
            r = m.size/2
            for a, b in (((m.x-r, m.y), (m.x+r, m.y)), ((m.x, m.y-r), (m.x, m.y+r))):
                points = []
                for k in range(11):
                    x, y = move((a[0]+(b[0]-a[0])*k/10, a[1]+(b[1]-a[1])*k/10))
                    points.append(plane.sensor_pixel(490-x, 290-y))
                draw(sensor, points, 1.1, (50, 48, 45))
        out = BytesIO()
        sensor.save(out, "JPEG", quality=88)
        return out.getvalue()

    def test_whole_chain_from_job_to_corrected_position(self):
        """Marks 1.5 mm lower than assumed, beam offset and turned, fisheye JPEG."""
        data = fisheye()
        grid = GridCamera.from_dict(data)
        move = lambda p: turn(p, angle=.002, dx=.2, dy=-.7)
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder/"points.json").write_text(json.dumps(data))
            said = StringIO()
            with contextlib.redirect_stdout(said):
                tool.main(["job", "--thickness", "3", "--sheet", "400", "240",
                           "--out", str(folder/"align")])
                plan = json.loads((folder/"align.json").read_text())
                marks = [Mark(**m) for m in plan["marks"]]
                (folder/"photo.jpg").write_bytes(self.photograph(grid, marks, 1.5, move))
                tool.main(["fit", "--job", str(folder/"align.json"), "--grid",
                           str(folder/"points.json"), "--photo", str(folder/"photo.jpg"), "3",
                           "--out", str(folder/"beam.json")])
            self.assertIn("20 marks", said.getvalue())
            beam = BeamMap.load(folder/"beam.json", grid.grid_id)
        self.assertEqual(beam.rejected, [])
        self.assertGreater(beam.residuals["before_max"], 1)
        self.assertLess(beam.residuals["left_out_rms"], .2)
        # New marks in places the fit never saw.
        x0, y0, x1, y1 = beam.area
        fresh = [Mark(f"{i}{j}", x0+25+i*70, y0+20+j*45) for i in range(5) for j in range(4)]
        view = align.corrected_view(self.photograph(grid, fresh, 1.5, move), grid, 3)
        errors = []
        for f in align.find_marks(view, fresh, 3):
            self.assertEqual(f.reason, "", f.name)
            errors.append(math.dist(beam.photo_to_bed(*f.photo, 3), f.bed))
        self.assertLess(align._rms(errors), .2)
        self.assertLess(max(errors), .45)

    def test_unreadable_photos_are_refused(self):
        grid = GridCamera.from_dict(fisheye())
        small = BytesIO()
        Image.new("RGB", (64, 64)).save(small, "JPEG")
        for data in (b"", b"no photo", small.getvalue()):
            with self.assertRaises(AlignError):
                align.corrected_view(data, grid, 3)
        with self.assertRaises(AlignError):
            align.find_marks(Image.new("L", (10, 10)), align.plan_marks(), 3)
        with self.assertRaises(AlignError):
            align.find_marks(Image.new("L", SIZE), align.plan_marks(), None)


if __name__ == "__main__":
    unittest.main()
