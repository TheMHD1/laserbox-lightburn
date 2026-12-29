"""Numerical and parser contracts of the local-only G17 arc preview."""
import math
import unittest
from itertools import pairwise
from unittest.mock import patch

from laserbox.connect.arcs import expand_arc
from laserbox.preview import analyze_preview


class ArcTests(unittest.TestCase):
    def assert_arc(self, start, end, clockwise, center, radius, **kwargs):
        path = expand_arc(start, end, clockwise, **kwargs)
        self.assertEqual(path[-1], tuple(end))
        self.assertTrue(all(type(point) is tuple for point in path))
        points = [tuple(start), *path]
        angle = 0
        for (x, y), (u, v) in pairwise(points):
            self.assertNotEqual((x, y), (u, v))
            self.assertTrue(0 <= u <= 500 and 0 <= v <= 300)
            # The closest point on each chord gives its worst inward error.
            dx, dy = u - x, v - y
            a, b = x - center[0], y - center[1]
            t = min(1, max(0, -(a * dx + b * dy) / (dx * dx + dy * dy)))
            self.assertLessEqual(radius - math.hypot(a + t * dx, b + t * dy), 0.01)
            self.assertLessEqual(abs(math.dist((u, v), center) - radius), 0.01)
            turn = math.atan2(a * dy - b * dx, a * (a + dx) + b * (b + dy))
            self.assertGreater(-turn if clockwise else turn, 0)
            angle += abs(turn)
        return points, angle

    def test_ij_offsets_are_relative_and_missing_component_is_zero(self):
        for cw, expected in ((False, math.pi / 2), (True, 3 * math.pi / 2)):
            pts, angle = self.assert_arc([30, 20], [20, 30], cw, (20, 20), 10, i=-10)
            self.assertAlmostEqual(angle, expected)
            self.assertEqual(pts[1][1] < 20, cw)
            back = expand_arc((20, 30), (30, 20), not cw, j=-10)
            self.assertEqual(pts[-2::-1], back)

    def test_signed_r_selects_short_and_long_sweeps_in_both_directions(self):
        short = 2 * math.asin(3 / 5)
        for cw, r, cy, extreme in ((False, 5, 24, 19), (True, 5, 16, 21),
                                   (False, -5, 16, 11), (True, -5, 24, 29)):
            with self.subTest(clockwise=cw, r=r):
                pts, angle = self.assert_arc((24, 20), (30, 20), cw, (27, cy), 5, r=r)
                self.assertAlmostEqual(angle, short if r > 0 else math.tau - short)
                self.assertIn((27, extreme), pts)
                if r < 0:
                    self.assertIn((22, cy), pts)
                    self.assertIn((32, cy), pts)
                self.assertEqual(pts[-2::-1], expand_arc(pts[-1], pts[0], not cw, r=r))

    def test_full_circles_include_all_extrema_and_exact_endpoint(self):
        for cw in (True, False):
            for start in ((23, 24), (15, 20), (20, 15)):
                pts, angle = self.assert_arc(start, start, cw, (20, 20), 5,
                                             i=20-start[0], j=20-start[1])
                self.assertAlmostEqual(angle, math.tau)
                self.assertEqual(pts.count(start), 2)
                for extreme in ((15, 20), (20, 15), (25, 20), (20, 25)):
                    self.assertIn(extreme, pts)

    def test_semicircles_allow_inclusive_bed_edges_and_either_radius_sign(self):
        for r in (-150, 150):
            for cw in (False, True):
                pts, angle = self.assert_arc((0, 150), (300, 150), cw, (150, 150), 150, r=r)
                self.assertAlmostEqual(angle, math.pi)
                self.assertIn((150, 300 if cw else 0), pts)
        self.assert_arc((0.1, 1), (0.4, 1), False, (0.25, 1), 0.15, r=0.15)
        # Subtraction can round a decimal diameter either way. Its half
        # must not move the tangent just past the edge.
        for x in (1, 3, 100):
            for r in (-0.15, 0.15):
                path = expand_arc((x, 0.15), (x + 0.3, 0.15), False, r=r)
                self.assertEqual(min(y for _, y in path), 0)

    def test_rejects_sub_tolerance_excursion_between_in_bounds_endpoints(self):
        # The sagitta is only 0.0002 mm, so a single chord could hide it.
        for start, end in (
            ((20, 0.0001), (20.4, 0.0001)),
            ((20.4, 299.9999), (20, 299.9999)),
            ((0.0001, 20.4), (0.0001, 20)),
            ((499.9999, 20), (499.9999, 20.4)),
        ):
            with self.subTest(start=start), self.assertRaisesRegex(ValueError, "outside"):
                expand_arc(start, end, False, r=100)
        with self.assertRaisesRegex(ValueError, "outside"):
            expand_arc((10, 10), (10, 10), False, i=-6)

    def test_minor_arc_may_have_remote_center_and_must_retain_extremum(self):
        pts, angle = self.assert_arc((0, 150), (500, 150), True,
                                     (250, 150 - math.sqrt(1e12 - 250**2)), 1e6, r=1e6)
        self.assertAlmostEqual(angle, 2 * math.asin(250 / 1e6))
        self.assertIn(250, [x for x, y in pts])
        with self.assertRaisesRegex(ValueError, "outside"):
            expand_arc((0, 150), (500, 150), True, r=-1e6)

    def test_tiny_arc_does_not_become_full_circle(self):
        end = (30, 20.000000001)
        self.assertEqual(expand_arc((30, 20), end, False, i=-10), [end])
        self.assertEqual(len(expand_arc((50, 50), (50, 50), True, i=1e-9)), 4)
        with self.assertRaises(ValueError):
            expand_arc((50, 50), (50, 50), True, i=1e-30)
        with self.assertRaises(ValueError):
            expand_arc((30, 20), (30.0001, 20), True, i=-10)
        # A radial-only change may perturb atan2 slightly in either direction.
        for cw in (False, True):
            with self.assertRaisesRegex(ValueError, "resolvable"):
                expand_arc((450, 175), (450.00015, 175.0002), cw, i=-0.3, j=-0.4)

    def test_rounded_ij_end_preserved_without_a_radial_tail(self):
        for cw in (False, True):
            self.assert_arc((30, 20), (20, 30.0009), cw, (20, 20), 10, i=-10)
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            expand_arc((30, 20), (20, 30.002), True, i=-10)
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            expand_arc((20.01, 20), (20, 20.0101), True, i=-0.01)
        for y in (9.9995, 9.9999999999):
            with self.assertRaisesRegex(ValueError, "outside"):
                expand_arc((20, y), (10, 0), True, i=-10)

    def test_varied_radii_and_wraparound_angles(self):
        for radius in (0.005, 1.25, 15, 123.5):
            for start_angle, sweep in ((-2.4, 1.8), (2.7, 1.5), (-1.9, 5.99), (0.33, 3.15)):
                def xy(theta):
                    return 250 + radius * math.cos(theta), 150 + radius * math.sin(theta)
                start = xy(start_angle)
                for cw in (False, True):
                    end = xy(start_angle + (-sweep if cw else sweep))
                    ij = dict(i=250-start[0], j=150-start[1])
                    for kwargs in (ij, dict(r=-radius if sweep > math.pi else radius)):
                        with self.subTest(radius=radius, sweep=sweep, cw=cw, kwargs=kwargs):
                            _, angle = self.assert_arc(start, end, cw, (250, 150), radius, **kwargs)
                            self.assertAlmostEqual(angle, sweep)

    def test_invalid_or_conflicting_geometry(self):
        for kwargs in ({}, dict(r=0), dict(r=0.99), dict(i=0, j=0), dict(i=1, r=1),
                       dict(j=0, r=1), dict(i=0.9), dict(i=2), dict(r=1e7)):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                expand_arc((10, 10), (12, 10), True, **kwargs)
        with self.assertRaisesRegex(ValueError, "distinct"):
            expand_arc((10, 10), (10, 10), True, r=-1)

    def test_invalid_types_nonfinite_and_excessive_values(self):
        for bad in (True, "1", object(), float("inf"), float("-inf"), float("nan"), 10**5000):
            for word in "ijr":
                with self.assertRaises(ValueError):
                    expand_arc((10, 10), (12, 10), True, **{word: bad})
            with self.assertRaises(ValueError):
                expand_arc((bad, 10), (12, 10), False, r=1)
        for point in ((1,), [1, 2, 3], "xy", None, (-0.01, 0), (500.01, 30), (0, 301)):
            with self.assertRaises(ValueError):
                expand_arc((10, 10), point, False, r=1)
        with self.assertRaises(ValueError):
            expand_arc((10, 10), (12, 10), 1, i=1)

    def test_segment_budget_is_checked_before_sampling(self):
        start = (275, 150)
        path = expand_arc(start, start, False, i=-125)
        self.assertEqual(path, expand_arc(start, start, False, i=-125, max_segments=len(path)))
        with patch("laserbox.connect.arcs.cos", side_effect=AssertionError("sampled too early")):
            for limit in (False, 1.5, None, 0, -1, 1, len(path) - 1, 50_001):
                with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, "budget"):
                    expand_arc(start, start, False, i=-125, max_segments=limit)


class ArcParserTests(unittest.TestCase):
    def assert_rejected(self, prefix, bad, *, origin=(0, 0)):
        """A rejected line, including its modes, must leave the prefix intact."""
        before = analyze_preview(prefix + "M5 M2", relative_origin=origin)
        after = analyze_preview(prefix + bad + "\nG0 X499 Y299\nM2", relative_origin=origin)
        line = prefix.count("\n") + 1
        self.assertIn(f"Line {line}:", after["errors"][0])
        self.assertIn(f"Partial preview. Interpretation stopped at line {line}.", after["warnings"])
        self.assertFalse(after["program_end"])
        self.assertIsNone(after["handoff"])
        self.assertIsNone(after["normalized_sha256"])
        self.assertEqual([w for w in after["warnings"] if "Partial preview" not in w],
                         before["warnings"])
        for key in before.keys() - {"lines", "errors", "warnings", "normalized_sha256",
                                   "handoff", "program_end"}:
            self.assertEqual(after[key], before[key], key)
        return after["errors"][0]

    def test_rejected_arc_does_not_change_modal_state_or_metrics(self):
        prefix = "G21G90\nG0X30Y20\nG1X40M4F600S100\n"
        for bad in (
            "G91G2X10R1F900S700M3M8M2", "G3X30I-4F900S700", "G2X501R250",
            "G3I-25", "G3X30R0", "G2X30R5I-5", "G2R10", "G3I0J0",
            "G2X30I-5I-5", "G3X30R5R5", "G2X30", "G3", "G2G3I-5",
            "G18G2I-5", "G19G3I-5", "G90.1G3I-5", "G2I-5Z1", "G3J1K3",
            "G2I-5F0S700", "G3I-5F-1M3", "G2I-5F700S-1", "G3I-5F700S1001",
            "G0X30R5", "G1X30I-5", "J5",
        ):
            with self.subTest(bad=bad):
                self.assert_rejected(prefix, bad)
        self.assertIn("feed", self.assert_rejected("G0X30Y20\n", "G2I-10M3S200"))
        self.assertIn("outside", self.assert_rejected("G0X20Y0.0001\n", "G3X20.4R100F200"))

    def test_failed_first_relative_arc_does_not_claim_virtual_origin(self):
        for bad in ("G21G91G2X10R1F700M3M8S500M2", "G91G3I-10S-1F700",
                    "G91G2I-10Y.0000000000000000001F700"):
            with self.subTest(bad=bad):
                self.assert_rejected("", bad, origin=(30, 20))

    def test_rounded_absolute_endpoint_cannot_turn_tiny_move_into_a_circle(self):
        prefix = "G21G90\nG0X30Y20\n"
        error = self.assert_rejected(prefix, "G3I-10Y20.000000000000001F600M4S100")
        self.assertIn("precision", error)
        result = analyze_preview(prefix + "G3I-10Y20.000000000000000F600M4S100\nM5M2")
        self.assertFalse(result["errors"])
        self.assertEqual(result["arcs"], 1)

    def test_modal_arc_requires_fresh_geometry_and_valid_requests(self):
        prefix = "G21G90\nG0X30Y20\nG3I-10M4S100F500\n"
        for bad in ("X20Y30", "F0S800", "M3S1001F800", "G91X10R2M8F700", "G1I-5"):
            with self.subTest(bad=bad):
                self.assert_rejected(prefix, bad)

    def test_full_circle_metrics_and_chord_metadata(self):
        for command, clockwise in (("G02I-10", True), ("g3x30y20i-10j0", False)):
            result = analyze_preview(f"G17G21G90\nG0X30Y20\n{command}F600M4S200\nM5M2")
            self.assertFalse(result["errors"])
            self.assertTrue(result["program_end"])
            self.assertEqual(result["end_xy"], [30, 20])
            self.assertEqual(result["powered_bounds"], [10, 10, 30, 30])
            self.assertEqual(result["bounds"], [0, 0, 30, 30])
            self.assertEqual(result["arcs"], 1)
            self.assertEqual(result["single_axis_moves"], 0)
            self.assertEqual(result["explicit_moves"], 2)
            n = result["arc_chords"]
            self.assertEqual(result["segment_count"], n + 1)
            self.assertEqual(result["rates_mm_min"], [None] + [600] * n)
            self.assertEqual(result["laser_modes"], [5] + [4] * n)
            self.assertEqual([s[4] for s in result["segments"]], [0] + [200] * n)
            self.assertEqual(result["segments"][1][3] < 20, clockwise)
            self.assertAlmostEqual(result["powered_mm"], math.tau * 10, delta=0.02)
            self.assertAlmostEqual(result["distance_mm"], math.hypot(30, 20) + result["powered_mm"])
            self.assertEqual(result["handoff"]["horizontal"], 0)
            self.assertIsNone(result["handoff"]["sample"])
            self.assertIn("0.01 mm", " ".join(result["warnings"]))

    def test_relative_origin_absolute_switch_and_non_motion_modal_updates(self):
        result = analyze_preview(
            "G21G17G91M4G3X-10Y10I-10F600S200\nF800S0\nG90X10Y20J-10\n"
            "M5\nG2X30R10\nG1X40\nM2", relative_origin=(30, 20))
        self.assertFalse(result["errors"])
        self.assertEqual(result["start_xy"], [30, 20])
        self.assertEqual(result["end_xy"], [40, 20])
        self.assertTrue(result["relative_moves"])
        self.assertIsNone(result["handoff"])
        self.assertEqual(result["powered_bounds"], [20, 20, 30, 30])
        self.assertEqual(result["bounds"], [10, 20, 40, 30])
        self.assertEqual(result["arcs"], 3)
        self.assertEqual(result["explicit_moves"], 3)
        self.assertEqual(result["modal_moves"], 1)
        self.assertEqual(result["single_axis_moves"], 2)
        self.assertEqual(result["segment_count"], result["arc_chords"] + 1)
        ends = [s[2:4] for s in result["segments"]]
        first = ends.index([20, 30]) + 1
        second = ends.index([10, 20]) + 1
        self.assertEqual(result["rates_mm_min"], [600] * first + [800] * (len(ends) - first))
        self.assertEqual(result["laser_modes"], [4] * second + [5] * (len(ends) - second))
        self.assertEqual([s[4] for s in result["segments"]],
                         [200] * first + [0] * (len(ends) - first))

    def test_signed_r_and_disabled_laser_travel(self):
        for r, extremum in ((5, 19), (-5, 11)):
            result = analyze_preview(f"G21G90G0X24Y20\nG3X30R{r}S500F400\nM2")
            self.assertFalse(result["errors"])
            self.assertEqual(result["bounds"][3], 20)
            self.assertIn([27, extremum], [s[2:4] for s in result["segments"]])
            self.assertIsNone(result["powered_bounds"])
            self.assertEqual(result["powered_mm"], 0)
            self.assertIn("drawn as travel", " ".join(result["warnings"]))

    def test_segment_limit_counts_previous_moves_and_rejects_entire_arc(self):
        prefix = "G21G90G0X30Y20\nG2I-10M4F600S100\n"
        second = "G3I-10F800S700"
        complete = analyze_preview(prefix + second + "\nM5M2")
        total = complete["segment_count"]
        self.assertEqual(total, 1 + complete["arc_chords"])
        with patch("laserbox.preview.MAX_SEGMENTS", total):
            self.assertEqual(analyze_preview(prefix + second + "\nM5M2"), complete)
        for limit in (total - 1, (total + 1) // 2):
            with patch("laserbox.preview.MAX_SEGMENTS", limit):
                self.assertIn("budget", self.assert_rejected(prefix, second))
