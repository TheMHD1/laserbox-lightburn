"""Offline checks of the nominal exposure grid with synthetic paths only."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from fractions import Fraction
import json
import math
import unittest

from laserbox.connect.exposure import review_exposure
from laserbox.preview import analyze_preview, MAX_SEGMENTS


def preview(moves):
    return analyze_preview("G21 G90\n" + moves + "\nM5")


def clipped_fraction(a, b, col, row):
    """Independent exact clipping of the segment to one 5 mm square."""
    start, end = Fraction(0), Fraction(1)
    for x, u, index, limit in zip(a, b, (col, row), (500, 300)):
        x, u = Fraction(str(x)), Fraction(str(u))
        low, high = index * 5, (index + 1) * 5
        if x == u:
            if not (low <= x < high or x == high == limit):
                return 0
            continue
        t, s = sorted(((low - x) / (u - x), (high - x) / (u - x)))
        start, end = max(start, t), min(end, s)
    return max(0, end - start)


class ExposureTests(unittest.TestCase):
    def test_modal_requests_rates_rapids_and_blanks(self):
        source = preview("G0 X5 Y10\nM4 S500\nG1 X10 F300\nX15 F600\n"
                         "X20 S1000\nX25 S0\nG0 X30\nM5\nG1 X35 S900")
        original = deepcopy(source)
        result = review_exposure(source)
        self.assertEqual(source, original)
        self.assertEqual(review_exposure(source), result)
        self.assertEqual(result["segment_count"], 7)
        self.assertEqual(result["marked_segments"], 3)
        self.assertEqual(result["rapid_segments"], 2)
        self.assertEqual(result["zero_power_feed_segments"], 2)
        self.assertEqual(result["bounds"], [0, 0, 500, 300])
        self.assertEqual(result["marked_bounds"], [5, 10, 20, 10])
        self.assertEqual(result["marked_mm"], 15)
        self.assertEqual(result["marked_s"], 2)
        self.assertEqual(result["weighted_s"], 1.25)
        self.assertEqual(result["peak_weighted_s"], .5)
        self.assertEqual(result["active_cells"], 3)
        self.assertEqual(result["intensity"][201:204], [255, 128, 255])
        self.assertEqual(result["high_cells"][0],
                         dict(x=7.5, y=12.5, intensity=255, weighted_s=.5, segments=1))
        self.assertTrue(result["assumptions"])
        self.assertIn("not modelled", " ".join(result["limits"]))

    def test_diagonal_contributes_by_length_between_crossings(self):
        # Cross x=5, y=5 and x=10 at fractions .4, .6 and .9 respectively.
        result = review_exposure(preview("G0 X1 Y2\nM3 S250\nG1 X11 Y7 F60"))
        weight = math.hypot(10, 5) * .25
        self.assertAlmostEqual(result["weighted_s"], weight)
        self.assertEqual(result["active_cells"], 4)
        expected = {(2.5, 2.5): .4, (7.5, 2.5): .2, (7.5, 7.5): .3, (12.5, 7.5): .1}
        for cell in result["high_cells"]:
            self.assertAlmostEqual(cell["weighted_s"], weight * expected.pop((cell["x"], cell["y"])))
        self.assertFalse(expected)
        reverse = review_exposure(preview("G0 X11 Y7\nM3 S250\nG1 X1 Y2 F60"))
        self.assertEqual(reverse, result)

    def test_corner_touches_and_outer_edges(self):
        cases = [
            ("G0 Y10\nM4 S300\nG1 X10 Y0 F300", [1, 100]),
            ("G0 X10 Y10\nM4 S300\nG1 X0 Y0 F300", [0, 101]),
            ("G0 X500 Y300\nM4 S300\nG1 Y290 F300", [5899, 5999]),
            ("G0 X500 Y300\nM4 S300\nG1 X490 F300", [5998, 5999]),
            ("G0 X5 Y10\nM4 S300\nG1 Y0 F300", [1, 101]),
        ]
        for moves, cells in cases:
            with self.subTest(moves=moves):
                result = review_exposure(preview(moves))
                self.assertEqual([i for i, n in enumerate(result["intensity"]) if n], cells)
                self.assertEqual(result["active_cells"], 2)
                self.assertEqual(result["multi_segment_cells"], 0)

    def test_repeat_requests_and_unrelated_marks_in_one_cell(self):
        one = review_exposure(preview("M4 S500\nG1 X10 F600"))
        twice = review_exposure(preview("M4 S500\nG1 X10 F600\nX0 S1000 F300"))
        self.assertEqual(twice["repeat_segments"], 1)
        self.assertEqual(twice["multi_segment_cells"], 2)
        self.assertEqual(twice["weighted_s"], 5 * one["weighted_s"])
        self.assertEqual(twice["intensity"], one["intensity"])
        self.assertEqual(twice["high_cells"][0]["segments"], 2)
        nearby = review_exposure(preview("M4 S500\nG1 X4 F600\nG0 Y3\nG1 X0"))
        self.assertEqual(nearby["multi_segment_cells"], 1)
        self.assertEqual(nearby["repeat_segments"], 0)

    def test_decimal_corners_near_misses_and_reversals_against_clipping(self):
        # The first diagonal goes through (5, 5). The others include genuine
        # sub-cell slivers on either side of grid lines, which must survive.
        points = [(.2, 9.8), (6.2, 3.8), (0, 0), (5, 5), (5, 0), (14.9, 5),
                  (math.nextafter(5., 0.), 10), (math.nextafter(5., 10.), 10)]
        for i, a in enumerate(points):
            for b in points[i+1:]:
                with self.subTest(a=a, b=b):
                    fractions = [clipped_fraction(a, b, x, y) for y in range(3) for x in range(3)]
                    self.assertEqual(sum(fractions), 1)
                    expected = [max(1, round(255 * f / max(fractions))) if f else 0
                                for f in fractions]
                    for (x, y), (u, v) in ((a, b), (b, a)):
                        result = review_exposure(preview(
                            f"G0 X{x} Y{y}\nM4 S250\nG1 X{u} Y{v} F60"))
                        observed = [result["intensity"][j * 100 + k]
                                    for j in range(3) for k in range(3)]
                        self.assertEqual(observed, expected)
                        self.assertEqual(result["active_cells"], sum(bool(f) for f in fractions))
                        self.assertAlmostEqual(result["weighted_s"], math.dist(a, b) * .25)

    def test_uniform_scaling_and_concurrent_calls(self):
        sources = [preview(f"M4 S{s}\nG1 X6 Y11 F{f}")
                   for s, f in [(100, 600), (700, 600), (100, 150)]]
        originals = deepcopy(sources)
        expected = [review_exposure(p) for p in sources]
        for result, factor in zip(expected, (1, 7, 4)):
            self.assertEqual([n for n in result["intensity"] if n], [255, 212, 42, 51])
            self.assertAlmostEqual(result["weighted_s"], factor * expected[0]["weighted_s"])
        with ThreadPoolExecutor(max_workers=4) as pool:
            concurrent = list(pool.map(review_exposure, sources * 8))
        self.assertEqual(concurrent, expected * 8)
        self.assertEqual(sources, originals)
        concurrent[0]["intensity"][0] = 0
        self.assertEqual(concurrent[3], expected[0])

    def test_travel_only(self):
        result = review_exposure(preview("G0 X15 Y20\nG1 X125 F1000"))
        self.assertEqual(result["intensity"], [0] * 6000)
        self.assertEqual(result["high_cells"], [])
        self.assertIsNone(result["marked_bounds"])
        for key in ("active_cells", "multi_segment_cells", "peak_weighted_s", "weighted_s"):
            self.assertEqual(result[key], 0)

    def test_incomplete_and_invalid_previews(self):
        base = preview("M4 S500\nG1 X5 F600")
        invalid = [None, {}, preview("G91\nG1 X5 F600"), preview("G1 X5 F600\nG2 X3")]
        for field, value in [("rates_mm_min", []), ("segment_count", 2),
                             ("segment_count", True), ("preview_origin", "bottom_left"),
                             ("start_xy", [2, 3]), ("start_xy", [False, 0])]:
            invalid.append({**base, field: value})
        for rate in (None, 0, -3, math.inf, math.nan, False, "60", 1e-320):
            invalid.append({**base, "rates_mm_min": [rate]})
        for edge in (None, [], [0, 0, 0, 0, 1], [0, 0, 0, 301, 1], [0, 0, 501, 0, 1],
                     [0, 0, -1, 0, 1], [0, 0, 1, 0, 1001], [0, 0, 2, 0, True],
                     [0, 0, math.inf, 0, 1], [0, 0, 2, 0, math.nan]):
            invalid.append({**base, "segments": [edge]})
        for i, case in enumerate(invalid):
            with self.subTest(i=i), self.assertRaises(ValueError):
                review_exposure(case)

    def test_preview_limit_and_bounded_output(self):
        source = preview("M4 S1000\nG1 X500 F600\nX0")
        source["segments"] *= MAX_SEGMENTS // 2
        source["rates_mm_min"] *= MAX_SEGMENTS // 2
        source["segment_count"] = MAX_SEGMENTS
        result = review_exposure(source)
        self.assertEqual(result["active_cells"], 100)
        self.assertEqual(result["repeat_segments"], MAX_SEGMENTS - 1)
        self.assertAlmostEqual(result["weighted_s"], MAX_SEGMENTS * 50)
        self.assertEqual(len(result["high_cells"]), 8)
        self.assertLess(len(json.dumps(result, allow_nan=False)), 35000)
        source["segments"].append(source["segments"][0])
        source["rates_mm_min"].append(600)
        source["segment_count"] += 1
        with self.assertRaises(ValueError):
            review_exposure(source)


if __name__ == "__main__":
    unittest.main()
