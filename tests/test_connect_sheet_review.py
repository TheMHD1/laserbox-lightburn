"""Synthetic, offline printed-target comparisons on a generated raw grid."""
from copy import deepcopy
import json
import math
import unittest

from laserbox.connect.sheet import MARKS, assess
from laserbox.connect.sheet_review import review_sheets
from laserbox.grid_camera import GridCamera


class SheetReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.grid = GridCamera.from_dict({"type": "second", "points": [
            [{"x": 100 + c * 40, "y": 100 + r * 50} for c in range(50)] for r in range(30)
        ]})

    def row(self, height=3, origin=(1, 1), error=(0, 0), spans=(180, 120), rotate=False):
        pixels = []
        for x, y in MARKS:
            if rotate:
                x, y = 1 - x, 1 - y
            pixels.append(list(self.grid.grid_to_pixel(origin[0] + x * spans[0] / 10,
                                                       origin[1] + y * spans[1] / 10)))
        pixels[4][0] += error[0] * 4
        pixels[4][1] += error[1] * 5
        result = assess(self.grid, dict(points=pixels, grid_id=self.grid.grid_id,
                                        width=spans[0], height=spans[1], tolerance=1))
        return dict(height_mm=height, record=result["record"])

    def report(self, *rows):
        data = {"sheets": list(rows)}
        original = deepcopy(data)
        result = review_sheets(self.grid, data)
        self.assertEqual(data, original)
        self.assertNotIn('"pixel"', json.dumps(result, allow_nan=False))
        self.assertEqual(result["check_count"], 3 * result["sheet_count"])
        self.assertEqual(result["sheet_count"] + result["duplicate_count"], len(rows))
        return result

    def test_recomputes_signed_independent_checks_and_observes_tolerance(self):
        row = self.row(error=(.3, -.4))
        row["record"].update(max_error_mm=.45, within_tolerance=True, residuals=[0, 0, 0],
                               check_stats={"max": 0})
        result = self.report(row)
        sheet, = result["sheets"]
        self.assertEqual(result["exceeded_count"], 1)
        self.assertFalse(sheet["within_tolerance"])
        self.assertAlmostEqual(result["anchor_max_mm"], 0)
        self.assertAlmostEqual(result["max_mm"], .5)
        self.assertAlmostEqual(result["rms_mm"], .5 / math.sqrt(3))
        e, f, g = sheet["checks"]
        self.assertEqual([c["mark"] for c in (e, f, g)], list("EFG"))
        self.assertAlmostEqual(e["dx_mm"], .3)
        self.assertAlmostEqual(e["dy_mm"], -.4)
        self.assertAlmostEqual(e["error_mm"], .5)
        self.assertAlmostEqual(f["error_mm"], 0)
        self.assertAlmostEqual(g["error_mm"], 0)
        self.assertIsNone(result["by_height"][0]["repeat_sd_mm"])
        self.assertIn("no bound", " ".join(result["findings"]))

    def test_anchor_error_can_exceed_tolerance_separately(self):
        row = self.row()
        for anchor, dx in zip(row["record"]["anchors"], (1, -1, 1, -1)):
            anchor["pixel"][0] += dx
        row["record"]["max_error_mm"] = .15
        result = self.report(row)
        self.assertEqual(result["exceeded_count"], 1)
        self.assertGreater(result["anchor_max_mm"], .15)
        self.assertLess(result["max_mm"], .15)

    def test_raw_regions_and_heights_are_observed_only(self):
        result = self.report(self.row(21, (30, 16), (.6, 0)),
                             self.row(0, (1, 1), (0, .2)), self.row(0, (1, 1), (0, .4)))
        low, high = result["by_height"]
        self.assertEqual((low["height_mm"], high["height_mm"]), (0, 21))
        self.assertEqual((low["check_count"], high["check_count"]), (6, 3))
        self.assertAlmostEqual(result["rms_mm"], math.sqrt((.36 + .04 + .16) / 9))
        self.assertAlmostEqual(low["max_mm"], .4)
        self.assertAlmostEqual(high["max_mm"], .6)
        self.assertEqual([v["region"] for v in low["by_region"]], ["top left", "middle left"])
        self.assertEqual([v["region"] for v in high["by_region"]], ["bottom right"])
        self.assertEqual([v["check_count"] for v in result["by_region"]], [4, 2, 3])
        self.assertAlmostEqual(result["by_region"][0]["rms_mm"], math.sqrt(.2 / 4))
        self.assertEqual(low["repeat_pairs"], 1)
        self.assertEqual(high["repeat_pairs"], 0)

    def test_signed_scatter_compares_matched_poses_and_excludes_exact_copies(self):
        first, second = self.row(error=(.3, -.4)), self.row(error=(-.3, .4))
        moved = self.row(origin=(1.1, 1))
        result = self.report(first, deepcopy(first), second, moved)
        group, = result["by_height"]
        self.assertEqual(result["duplicate_count"], 1)
        self.assertEqual(result["sheet_count"], 3)
        self.assertEqual([s["duplicate_of"] for s in result["sheets"]], [None, 1, None, None])
        self.assertEqual(group["repeat_pairs"], 1)
        # Same radial errors, opposite signed vectors at E. F and G are fixed.
        self.assertAlmostEqual(group["repeat_sd_mm"], math.sqrt(1 / 6))
        self.assertAlmostEqual(group["rms_mm"], math.sqrt(.5 / 9))
        self.assertIsNone(self.report(first, first)["by_height"][0]["repeat_sd_mm"])
        reverse = self.report(moved, second, first)
        self.assertEqual(result["by_height"], reverse["by_height"])

    def test_scatter_uses_matching_marks_and_keeps_bias_distinct(self):
        rows = [self.row(error=(x, .5)) for x in (-.3, 0, .3)]
        group, = self.report(*rows)["by_height"]
        self.assertEqual(group["repeat_pairs"], 3)
        self.assertAlmostEqual(group["repeat_sd_mm"], .3 / math.sqrt(3))
        self.assertGreater(group["rms_mm"], group["repeat_sd_mm"])
        other = self.row(height=4, error=(.1, .5))
        result = self.report(rows[0], other, self.row(rotate=True))
        self.assertTrue(all(g["repeat_sd_mm"] is None for g in result["by_height"]))

    def test_match_cutoff_is_per_corner_euclidean_and_inclusive(self):
        first = self.row()
        edge = self.row()
        edge["record"]["anchors"][2]["pixel"][1] += 3
        over = deepcopy(edge)
        over["record"]["anchors"][2]["pixel"][0] += .01
        self.assertEqual(self.report(first, edge)["by_height"][0]["repeat_pairs"], 1)
        self.assertEqual(self.report(first, over)["by_height"][0]["repeat_pairs"], 0)

    def test_warped_grid_full_region_coverage_and_common_motion(self):
        self.grid = GridCamera.from_dict({"type": "second", "points": [
            [{"x": 90 + 35*c + .12*c*c + .04*c*r, "y": 60 + 44*r + .1*r*r + .02*c*c}
             for c in range(50)] for r in range(30)
        ]})
        rows = [self.row(origin=(x, y)) for y in (1, 8, 16) for x in (1, 15, 30)]
        result = self.report(*rows)
        self.assertEqual(len(result["by_region"]), 9)
        self.assertEqual(result["check_count"], 27)
        self.assertLess(result["max_mm"], 1e-8)
        self.assertIsNone(result["by_height"][0]["repeat_sd_mm"])

    def test_rotated_target_and_noninteger_spans(self):
        row = self.row(2.75, error=(.1, -.3), spans=(179.93, 120.08), rotate=True)
        result = self.report(json.loads(json.dumps(row)))
        self.assertEqual(result["span_mm"], [179.93, 120.08])
        self.assertAlmostEqual(result["sheets"][0]["checks"][0]["dx_mm"], -.1)
        self.assertAlmostEqual(result["sheets"][0]["checks"][0]["dy_mm"], .3)

    def test_batch_bounds_and_invalid_height(self):
        row = self.row()
        self.assertEqual(self.report(*([row] * 24))["duplicate_count"], 23)
        for data in (None, {}, [], {"sheets": []}, {"sheets": "file"}, {"sheets": [row] * 25},
                     {"sheets": [row], "write": True}, {"sheets": [None]}, {"sheets": [{}]},
                     {"sheets": [dict(row, write=True)]}):
            with self.subTest(data=type(data)), self.assertRaises(ValueError):
                review_sheets(self.grid, data)
        for height in (True, False, "3", None, -.1, 21.1, math.inf, math.nan, 10 ** 400):
            with self.subTest(height=height), self.assertRaisesRegex(ValueError, "height"):
                self.report(dict(row, height_mm=height))

    def test_cannot_mix_grid_frame_datum_geometry_or_relabel_identical_clicks(self):
        first = self.row()
        for key, value in (("grid_id", "different"), ("image_size", [1944, 2592]),
                           ("plane", "machine"), ("image_size", [2592.0, 1944]),
                           ("anchors", []), ("checks", [{}]), ("max_error_mm", math.nan),
                           ("max_error_mm", True), ("max_error_mm", 0), ("max_error_mm", 501),
                           ("max_error_mm", .1)):
            other = deepcopy(first)
            other["record"][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "Sheet 2"):
                self.report(first, other)
        with self.assertRaisesRegex(ValueError, "conflicting heights"):
            self.report(first, self.row(4))
        with self.assertRaisesRegex(ValueError, "same measured"):
            self.report(first, self.row(spans=(181, 120)))

    def test_rejects_invalid_mark_geometry_and_extrapolation(self):
        row = self.row()
        for key, pair in (("mm", [35, 36]), ("mm", [False, 36]), ("mm", [math.nan, 36]),
                          ("pixel", [100, 100]), ("pixel", [50, 60]), ("pixel", [None, 400]),
                          ("pixel", [math.inf, 100]), ("pixel", [-1, 100]), ("pixel", {}),
                          ("pixel", row["record"]["anchors"][0]["pixel"])):
            other = deepcopy(row)
            other["record"]["checks"][0][key] = pair
            with self.subTest(key=key, pair=pair), self.assertRaises(ValueError):
                self.report(other)
        a, b, c, d = row["record"]["anchors"]
        b["pixel"], c["pixel"] = c["pixel"], b["pixel"]
        with self.assertRaisesRegex(ValueError, "corner order"):
            self.report(row)
