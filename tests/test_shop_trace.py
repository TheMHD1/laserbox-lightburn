"""Tracing pen lines from simulated camera views. No camera, network or machine."""
from io import BytesIO
import json
import math
import os
from pathlib import Path
import random
import re
import tempfile
import unittest

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from laserbox.grid_camera import GridCamera
from laserbox.shop import trace as T
from laserbox.shop.align import BeamMap
from laserbox.stock_camera import StockPlane

AUDIT = Path.home()/".local/share/laserbox-audit"
PHOTOS = sorted((AUDIT/"camera-20261229").glob("*.jpg"))
GRID = AUDIT/"usb-20261229T010323Z-0xUI/config/points.json"
SCALE = 16


def scene(draw, box=(30, 30, 130, 110), *, seed=1, blur=.55, paper=205, light=.38, background=(12, 10, 14)):
    """Paper photographed at the real sensor pitch, with uneven light, noise, sharpening and JPEG."""
    x0, y0, x1, y1 = box
    w, h = x1-x0, y1-y0
    big = Image.new("RGB", (w*SCALE, h*SCALE), (paper, paper, paper-6))
    draw(ImageDraw.Draw(big), lambda x, y: ((x-x0)*SCALE, (y-y0)*SCALE))
    view = big.resize((round(w/.24), round(h/.19)), Image.Resampling.BOX)
    view = view.filter(ImageFilter.GaussianBlur(blur)).filter(ImageFilter.UnsharpMask(1, 80, 0))
    lamp = Image.new("L", (9, 7))
    lamp.putdata([int(255*(1-light+light*math.exp(-((i-5)**2+(j-2)**2)/9))) for j in range(7) for i in range(9)])
    view = ImageChops.multiply(view, Image.merge("RGB", [lamp.resize(view.size, Image.Resampling.BICUBIC)]*3))
    r = random.Random(seed)
    grain = Image.frombytes("L", view.size, bytes(int(max(0, min(255, r.gauss(128, 2)))) for _ in range(view.width*view.height)))
    view = Image.merge("RGB", [ImageChops.add(c, grain, 1, -128) for c in view.split()])
    data = BytesIO()
    view.save(data, "JPEG", quality=88)
    with Image.open(data) as again:
        view = again.convert("RGB").resize((w*4, h*4), Image.Resampling.BILINEAR)
    photo = Image.new("RGB", T.SIZE, background)
    photo.paste(view, (x0*4, y0*4))
    return photo


def pen(draw, at, points, width, colour=(30, 30, 34)):
    """A round-tipped stroke."""
    r = width*SCALE/2
    p = [at(*q) for q in points]
    draw.line(p, fill=colour, width=round(2*r))
    for x, y in p:
        draw.ellipse((x-r, y-r, x+r, y+r), fill=colour)


def arc(cx, cy, r, a=0, b=2*math.pi, n=120):
    return [(cx+r*math.cos(a+(b-a)*i/n), cy+r*math.sin(a+(b-a)*i/n)) for i in range(n+1)]


def off(points, truth, closed=True):
    """Largest distance from traced points to the true path."""
    edges = list(zip(truth, truth[1:]+(truth[:1] if closed else [])))
    return max(min(T.to_segment(p, a, b)[0] for a, b in edges) for p in points)


class Shifted(BeamMap):
    """A stand-in for a calibrated map: 1 % larger and moved."""
    calibrated = True

    def photo_to_bed(self, x, y, thickness):
        return x*1.01+2, y*1.01-3+thickness*.1

    def bed_to_photo(self, x, y, thickness):
        return (x-2)/1.01, (y+3-thickness*.1)/1.01

    def covers(self, x, y, thickness):
        return x < 120


REGION = [33, 33, 127, 107]


class TraceTest(unittest.TestCase):
    def test_rectangle_and_circle_at_true_size(self):
        square = [(45, 45), (75, 45), (75, 65), (45, 65)]
        def draw(d, at):
            pen(d, at, square+square[:1], 1.2)
            pen(d, at, arc(100, 70, 15), 1.2, (30, 40, 150))
        result = T.trace(scene(draw), REGION)
        self.assertEqual([p["closed"] for p in result["paths"]], [True, True])
        small, circle = sorted(result["paths"], key=lambda p: p["points"][0][0])
        self.assertLess(off(small["points"], square), .3)
        self.assertLess(off(circle["points"], arc(100, 70, 15)), .2)
        self.assertAlmostEqual(abs(T.area(small["points"])), 600, delta=8)
        self.assertAlmostEqual(abs(T.area(circle["points"])), math.pi*225, delta=8)
        self.assertLess(len(small["points"]), 24)
        self.assertLessEqual(result["deviation_mm"], result["smooth_mm"])

    def test_crossing_strokes_stay_whole(self):
        a, b = [(45, 45), (115, 95)], [(45, 95), (115, 45)]
        def draw(d, at):
            pen(d, at, a, 1.5, (170, 20, 30))
            pen(d, at, b, 1.5)
        result = T.trace(scene(draw), REGION)
        self.assertEqual(len(result["paths"]), 2)
        for path in result["paths"]:
            truth = a if off(path["points"], a, False) < off(path["points"], b, False) else b
            self.assertLess(off(path["points"], truth, False), .2)
            ends = sorted((path["points"][0], path["points"][-1]))
            self.assertLess(math.dist(ends[0], min(truth)), .8)
            self.assertLess(math.dist(ends[1], max(truth)), .8)

    def test_sharp_tip_and_stem(self):
        tip = [(45, 95), (55, 45), (65, 95)]
        def draw(d, at):
            pen(d, at, tip, 1.2)
            pen(d, at, [(80, 60), (120, 60)], 1)
            pen(d, at, [(100, 60), (100, 95)], 1)
        result = T.trace(scene(draw), REGION)
        self.assertEqual(len(result["paths"]), 3)
        points = [q for p in result["paths"] for q in p["points"]]
        self.assertLess(min(math.dist(q, (55, 45)) for q in points), .7)
        self.assertLess(min(math.dist(q, (100, 60)) for q in points), .3)

    def test_outline_mode_keeps_holes_and_large_solids(self):
        def draw(d, at):
            d.rectangle([*at(40, 40), *at(80, 80)], fill=(20, 20, 20))
            d.ellipse([*at(50, 50), *at(70, 70)], fill=(205, 205, 199))
            d.ellipse([*at(95, 60), *at(115, 80)], fill=(20, 120, 40))
        result = T.trace(scene(draw), REGION, mode="outline")
        areas = [T.area(p["points"]) for p in result["paths"]]
        self.assertEqual(len(areas), 3)
        self.assertAlmostEqual(max(areas), 1600, delta=16)
        self.assertAlmostEqual(min(areas), -math.pi*100, delta=6)
        # The hole is cut before the shape round it.
        self.assertLess(areas.index(min(areas)), areas.index(max(areas)))

    def test_breaks_join_only_within_the_limit(self):
        def draw(d, at):
            pen(d, at, [(45, 60), (75, 60)], 1)
            pen(d, at, [(77.5, 60), (110, 60)], 1)       # 1.5 mm of bare paper
        photo = scene(draw)
        self.assertEqual(len(T.trace(photo, REGION)["paths"]), 2)
        self.assertEqual(len(T.trace(photo, REGION, join_mm=3)["paths"]), 1)
        # A gap in a ring closes the ring.
        ring = scene(lambda d, at: pen(d, at, arc(80, 70, 20, .06, 2*math.pi-.06), 1))
        self.assertEqual([p["closed"] for p in T.trace(ring, REGION, join_mm=3)["paths"]], [True])

    def test_specks_dots_and_edges(self):
        def draw(d, at):
            pen(d, at, [(45, 60), (75, 60)], 1)
            for k in range(6):
                pen(d, at, [(50+8*k, 80)], .5)
            pen(d, at, [(90, 60)], 3)
            pen(d, at, [(110, 45), (129, 45)], 1)        # leaves the region
        result = T.trace(scene(draw), REGION)
        self.assertEqual(result["specks_removed"], 6)
        self.assertEqual(len(result["paths"]), 3)
        dot = next(p for p in result["paths"] if p["closed"])
        left, top, right, bottom = T.bounds(dot["points"])
        self.assertAlmostEqual((left+right)/2, 90, delta=.3)
        self.assertAlmostEqual(right-left, 3, delta=.7)
        self.assertTrue(any("cut off" in w for w in result["warnings"]))

    def test_stated_limits_hold(self):
        for mode in ("centerline", "outline"):
            limit = T.LIMITS[mode]
            for angle in (0, .4, math.pi/4, 1.3):
                ux, uy = math.cos(angle), math.sin(angle)
                single = [(80.1-ux*20, 70.2-uy*20), (80.1+ux*20, 70.2+uy*20)]
                photo = scene(lambda d, at: pen(d, at, single, limit["line_mm"]), seed=3)
                self.assertEqual(len(T.trace(photo, REGION, mode=mode)["paths"]), 1, (mode, angle))
                offset = (1+limit["gap_mm"])/2
                pair = [[(x-uy*offset*s, y+ux*offset*s) for x, y in single] for s in (1, -1)]
                photo = scene(lambda d, at: [pen(d, at, p, 1) for p in pair], seed=4)
                result = T.trace(photo, REGION, mode=mode)
                self.assertEqual(len(result["paths"]), 2, (mode, angle))
                self.assertFalse(any(T.area(p["points"]) < 0 for p in result["paths"]) and mode == "outline")

    def test_uneven_light_and_threshold_control(self):
        def draw(d, at):
            pen(d, at, [(45, 50), (115, 50)], 1)
            pen(d, at, [(45, 90), (115, 90)], 1, (150, 150, 146))      # pale pencil
        photo = scene(draw, light=.55)
        dark = T.trace(photo, REGION, threshold=50)
        both = T.trace(photo, REGION, threshold=12)
        self.assertEqual((len(dark["paths"]), len(both["paths"])), (1, 2))

    def test_bare_paper_in_a_dim_corner_is_not_ink(self):
        def draw(d, at):
            pen(d, at, [(45, 50), (115, 50)], 1)
            pen(d, at, [(45, 90), (115, 90)], 1, (150, 150, 146))
        for light in (.55, .62):
            result = T.trace(scene(draw, light=light), REGION, threshold=12)
            self.assertEqual(sorted(round(p["points"][0][1]) for p in result["paths"]), [50, 90], light)
            self.assertFalse([w for w in result["warnings"] if "mm wide" in w or "cut off" in w], light)

    def test_refuses_unsuitable_regions(self):
        blank = scene(lambda d, at: None)
        for photo, region, words in (
                (blank, REGION, "No marks"), (blank, [200, 100, 300, 200], "too dark"),
                (scene(lambda d, at: d.rectangle([*at(35, 35), *at(125, 95)], fill=(20,)*3)), REGION, "dark")):
            with self.assertRaisesRegex(T.TraceError, words):
                T.trace(photo, region, mode="outline")
        for region in ([1, 2, 3], [50, 50, 40, 90], [40, 40, 42, 42], [0, 0, 500, 100], "all", [[1, 1], [2, 2]],
                       [float("nan"), 0, 50, 50]):
            with self.assertRaises(T.TraceError):
                T.trace(blank, region)
        for wrong in ({"mode": "photo"}, {"threshold": 0}, {"threshold": True}, {"smooth_mm": 0}, {"join_mm": -1}):
            with self.assertRaises(T.TraceError):
                T.trace(blank, REGION, **wrong)
        for photo in (b"", b"nonsense", Image.new("RGB", (100, 100)), None):
            with self.assertRaises(T.TraceError):
                T.trace(photo, REGION)

    def test_beam_map(self):
        photo = scene(lambda d, at: pen(d, at, [(45, 60), (115, 60)], 1))
        plain = T.trace(photo, REGION, beam_map=BeamMap.identity())
        self.assertFalse(plain["calibrated"])
        self.assertTrue(any("not been matched" in w for w in plain["warnings"]))
        mapped = T.trace(photo, REGION, beam_map=Shifted(), thickness=2)
        self.assertTrue(mapped["calibrated"])
        self.assertAlmostEqual(mapped["size_mm"][0], plain["size_mm"][0]*1.01, delta=.05)
        self.assertAlmostEqual(mapped["bounds"][1], 60*1.01-3+.2, delta=.15)
        self.assertAlmostEqual(mapped["overlay"][0]["points"][0][1], 60, delta=.15)
        self.assertFalse(any("not been matched" in w for w in mapped["warnings"]))

    def test_polygon_region_leaves_out_the_rest(self):
        def draw(d, at):
            pen(d, at, [(45, 45), (60, 45)], 1)
            pen(d, at, [(100, 95), (115, 95)], 1)
        result = T.trace(scene(draw), [[34, 34], [120, 34], [34, 100]])
        self.assertEqual(len(result["paths"]), 1)


class GeometryTest(unittest.TestCase):
    def test_tidy_bound_on_random_paths(self):
        r = random.Random(5)
        for _ in range(60):
            n, closed, limit = r.randrange(5, 200), r.random() < .5, r.choice((.05, .15, .5))
            walk, x, y, a = [], 0., 0., 0.
            for _ in range(n):
                a += r.gauss(0, .5)
                x, y = x+.25*math.cos(a), y+.25*math.sin(a)
                walk.append((x, y))
            path, moved = T.tidy(walk, closed, limit)
            self.assertLessEqual(moved, limit+1e-9)
            self.assertLessEqual(off(walk, path, closed), limit+1e-9)

    def test_contours_have_exact_orientation_and_area(self):
        image = Image.new("L", (40, 30), 255)
        ImageDraw.Draw(image).rectangle((5, 5, 24, 19), fill=0)
        ImageDraw.Draw(image).rectangle((10, 10, 14, 14), fill=255)
        image.putpixel((30, 25), 0)
        image.putpixel((31, 26), 0)      # diagonal neighbours
        shapes = sorted(T.area(s) for s in T.contours(image, 127.5))
        self.assertAlmostEqual(shapes[0], -25, delta=.6)
        self.assertAlmostEqual(shapes[-1], 300, delta=.6)

    def test_thinning_keeps_every_connected_part(self):
        r = random.Random(9)
        for _ in range(25):
            image = Image.new("L", (60, 60), 0)
            d = ImageDraw.Draw(image)
            for _ in range(5):
                d.line([r.randrange(4, 56) for _ in range(4)], fill=1, width=r.randrange(1, 7))
            d.rectangle((0, 0, 59, 59), outline=0, width=2)
            before = image.tobytes()
            on = bytearray(before)
            T.thin(on, 60)
            self.assertEqual(len(T.components(before, 60, 60)), len(T.components(bytes(on), 60, 60)))
            flip = bytes([1, 0])+bytes(254)
            self.assertEqual(len(T.components(before.translate(flip), 60, 60, False)),
                             len(T.components(bytes(on).translate(flip), 60, 60, False)))
            # Nothing left is more than one pixel wide.
            self.assertFalse(any(on[i] and on[i+1] and on[i+60] and on[i+61] for i in range(59*60-1)))

    def test_order_visits_inner_shapes_first(self):
        box = lambda a, b: ([(a, a), (b, a), (b, b), (a, b)], True)
        paths = T.order([box(0, 100), box(40, 50), box(10, 90), ([(200, 0), (120, 0)], False)])
        sizes = [T.bounds(p)[2]-T.bounds(p)[0] for p, _ in paths]
        self.assertEqual(sizes[:2], [10, 80])
        self.assertEqual(set(sizes[2:]), {100, 80})


class DeskTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.photo = scene(lambda d, at: pen(d, at, [(45, 60), (115, 60), (115, 90)], 1))

    def test_nothing_leaves_without_confirmation(self):
        desk = T.TraceDesk()
        data = BytesIO()
        self.photo.save(data, "JPEG", quality=92)
        draft = desk.detect(data.getvalue(), {"region": REGION})
        json.dumps(draft, allow_nan=False)
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder)/"Traces"
            for refused in (desk.export(draft["id"]), desk.save(draft["id"], target),
                            desk.confirm(draft["id"], "0"*64), desk.confirm("other", draft["digest"])):
                self.assertFalse(refused["ok"])
                self.assertTrue(refused["reason"])
            self.assertFalse(target.exists())
            self.assertTrue(desk.confirm(draft["id"], draft["digest"])["ok"])
            sent = desk.export(draft["id"])
            saved = Path(desk.save(draft["id"], target)["path"])
            self.assertEqual(saved.read_text(), sent["svg"])
            if os.name != "nt":
                self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
            if os.name != "nt":
                self.assertEqual(target.stat().st_mode & 0o777, 0o700)
            self.assertEqual(os.listdir(target), [saved.name])
            if os.name != "nt":
                os.chmod(target, 0o755)
                self.assertFalse(desk.save(draft["id"], target)["ok"])
        self.assertIn('width="490mm" height="290mm" viewBox="0 0 490 290"', sent["svg"])
        numbers = [float(v) for v in re.findall(r"-?\d+\.\d+", re.search(r' d="([^"]+)', sent["svg"])[1])]
        # LightBurn 2.2 mirrors corner anchors on this device, so the centre is the only usable one.
        self.assertEqual(sent["upload"]["origin"], "center")
        for name, values in (("position_x", numbers[::2]), ("position_y", numbers[1::2])):
            self.assertAlmostEqual((min(values)+max(values))/2, sent["upload"][name], places=3)

    def test_drafts_expire_and_errors_are_replies(self):
        desk = T.TraceDesk()
        first = desk.detect(self.photo, {"region": REGION})
        for _ in range(8):
            desk.detect(self.photo, {"region": REGION})
        self.assertIn("expired", desk.confirm(first["id"], first["digest"])["reason"])
        for options in (None, {}, {"region": REGION, "beam": 1}, {"region": REGION, "mode": 3}):
            self.assertFalse(desk.detect(self.photo, options)["ok"])


@unittest.skipUnless(PHOTOS and GRID.is_file(), "private bed photos are not on this computer")
class RealPhotoTest(unittest.TestCase):
    """Laser marks on white acrylic: a commanded 20 mm square with fine lines inside."""

    @classmethod
    def setUpClass(cls):
        plane = StockPlane(GridCamera.load(GRID), 3)
        cls.views = {p.stem: plane.jpeg(p.read_bytes(), editor=True) for p in PHOTOS if p.stem in ("now", "after-resume")}

    def test_square_reads_close_to_its_commanded_size(self):
        for name, photo in self.views.items():
            result = T.trace(photo, [228, 128, 262, 162])
            big = max(result["paths"], key=lambda p: T.bounds(p["points"])[2]-T.bounds(p["points"])[0])
            self.assertTrue(big["closed"], name)
            left, top, right, bottom = T.bounds(big["points"])
            self.assertAlmostEqual(right-left, 20, delta=.4)
            self.assertAlmostEqual(bottom-top, 20, delta=.4)

    def test_lines_one_millimetre_apart_stay_separate(self):
        lines = [p for p in T.trace(self.views["now"], [228, 128, 262, 162])["paths"] if not p["closed"]]
        self.assertEqual(len(lines), 3)
        heights = sorted(sum(y for _, y in p["points"])/len(p["points"]) for p in lines)
        for a, b in zip(heights, heights[1:]):
            self.assertAlmostEqual(b-a, 1, delta=.15)


if __name__ == "__main__":
    unittest.main()
