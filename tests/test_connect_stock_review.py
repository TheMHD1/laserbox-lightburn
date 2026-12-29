"""Offline comparisons of operator entries against a local preview."""
from copy import deepcopy
import json
import unittest

from laserbox.connect.receiver import PreviewStore
from laserbox.connect.stock_review import review_stock


RECTANGLE = "G21G90\nG0X220Y132\nM4S600\nG1X280F2819.91\nY168\nX220\nY132\nM5\nG0X0Y0\nM2"
OBSERVED = dict(width_mm=60, height_mm=36, center_x_mm=245, center_y_mm=145,
                speed_mm_s=47, power_percent=35, passes=1, operation="cut")


def parsed(code=RECTANGLE):
    return PreviewStore().preview(code.encode(), "G-code file")


class StockReviewTests(unittest.TestCase):
    def test_stock_import_defaults_are_visible_discrepancies(self):
        preview = parsed()
        before = deepcopy(preview)
        observed = dict(OBSERVED, speed_mm_s=0, power_percent=0)
        report = review_stock(preview, observed)
        self.assertEqual(report["revision"], preview["revision"])
        self.assertEqual(report["source"], "operator")
        self.assertEqual(report["target_center_mm"], [245, 145])
        self.assertEqual(report["target_size_mm"], [60, 36])
        self.assertEqual(report["observed_bounds_mm"], [215, 127, 275, 163])
        self.assertTrue(report["size_match"] and report["placement_match"] and report["fits"])
        self.assertFalse(report["speed_match"])
        self.assertAlmostEqual(report["speed_delta_mm_s"], -46.9985)
        for warning in ("zero speed", "zero power"):
            self.assertIn(warning, " ".join(report["issues"]))
        self.assertEqual(before, preview)
        observed["passes"] = 2
        self.assertEqual(report["observed"]["passes"], 1)

    def test_no_power_or_operation_equivalence_even_for_equal_numbers(self):
        for pct in (35, 60):
            report = review_stock(parsed(), dict(OBSERVED, operation="engrave", power_percent=pct))
            self.assertTrue(report["speed_match"])
            self.assertAlmostEqual(report["speed_delta_mm_s"], .0015)
            self.assertEqual(report["issues"], [])
            self.assertIn("no established equivalence", " ".join(report["notes"]))
            payload = json.dumps(report, allow_nan=False)
            for key in ("power_match", "operation_match", "passes_match", "segments", "G21", "M4"):
                self.assertNotIn(key, payload)

    def test_custom_target_and_observed_size_have_independent_bounds(self):
        report = review_stock(parsed(), dict(OBSERVED, width_mm=55, height_mm=40,
                               center_x_mm=100, center_y_mm=99, speed_mm_s=25), [10, 20])
        self.assertFalse(report["target_fits"])
        self.assertTrue(report["fits"])
        self.assertFalse(report["placement_match"] or report["size_match"] or report["speed_match"])
        self.assertEqual(report["size_delta_mm"], [-5, 4])
        self.assertEqual(report["center_delta_mm"], [90, 79])
        self.assertAlmostEqual(report["speed_delta_mm_s"], -21.9985)
        report = review_stock(parsed(), dict(OBSERVED, center_x_mm=-1))
        self.assertFalse(report["fits"])
        self.assertTrue(report["target_fits"])

    def test_rounding_and_line_spans(self):
        line = parsed(RECTANGLE.replace("Y168\nX220\nY132\n", ""))
        report = review_stock(line, dict(OBSERVED, height_mm=0, width_mm=60.05, center_x_mm=244.95))
        self.assertTrue(report["size_match"] and report["placement_match"])
        report = review_stock(line, dict(OBSERVED, height_mm=.001, width_mm=60.051, center_x_mm=244.949))
        self.assertFalse(report["size_match"] or report["placement_match"])
        slow = parsed(RECTANGLE.replace("2819.91", "15"))
        self.assertFalse(review_stock(slow, dict(OBSERVED, speed_mm_s=0))["speed_match"])

    def test_mix_and_repeated_passes(self):
        preview = parsed(RECTANGLE.replace("Y168", "Y168S400\nY150F1200"))
        report = review_stock(preview, dict(OBSERVED, passes=2))
        self.assertIsNone(report["speed_match"])
        self.assertIsNone(report["request_mm_s"])
        self.assertIsNone(report["speed_delta_mm_s"])
        for warning in ("multiple marking speeds", "varies power", "repeated"):
            self.assertIn(warning, " ".join(report["issues"]))

    def test_multiple_modes_with_distinct_feeds(self):
        preview = parsed(RECTANGLE.replace("Y168", "M3Y168F1200"))
        report = review_stock(preview, OBSERVED)
        self.assertIn("laser mode", " ".join(report["issues"]))

    def test_settings_after_first_32_groups_count(self):
        preview = parsed("G21G90\nG0X1Y1\nM4G1F1200\n" +
                         "\n".join(f"X{i}S{i}" for i in range(2, 36)) + "\nX36F2400\nM5M2")
        report = review_stock(preview, OBSERVED)
        self.assertIsNone(report["speed_match"])

    def test_invalid_inputs_and_incomplete_streams(self):
        preview = parsed()
        for invalid in (None, {}, dict(OBSERVED, file="example.lq"), dict(OBSERVED, passes=11),
                        dict(OBSERVED, operation="unknown"), dict(OBSERVED, speed_mm_s=4.5),
                        dict(OBSERVED, power_percent=101), dict(OBSERVED, width_mm=-1),
                        dict(OBSERVED, width_mm=0, height_mm=0), dict(OBSERVED, center_y_mm=10**500)):
            with self.assertRaises(ValueError):
                review_stock(preview, invalid)
        for key in OBSERVED:
            for bad in (False, None, float("nan"), float("inf"), "12", []):
                with self.assertRaises(ValueError):
                    review_stock(preview, dict(OBSERVED, **{key: bad}))
        for center in ([False, 0], [], [491, 1], [1, float("nan")]):
            with self.assertRaises(ValueError):
                review_stock(preview, OBSERVED, center)
        for bad_preview in (None, parsed(RECTANGLE[:-2]), parsed("G21G90\nG0X1Y1\nM2"),
                            dict(preview, source="GRBL preview", stream_outcome="received"),
                            dict(preview, rates_mm_min=[]), dict(preview, relative_moves=True)):
            with self.assertRaises(ValueError):
                review_stock(bad_preview, OBSERVED)
