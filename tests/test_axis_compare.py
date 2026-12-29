"""Horizontal geometry can be identical while the stock queue inputs differ."""
import json
import math
import unittest

from laserbox.motion_lab.axis_compare import compare_x_forms
from laserbox.motion_lab.straight import compare_straight


class AxisComparisonTests(unittest.TestCase):
    def test_replayed_queue_defaults_and_timer_regression(self):
        result = compare_x_forms(50, 250)
        self.assertTrue(result["modeled"])
        self.assertEqual(result["steps"], 4444)
        self.assertEqual(result["feed_mm_min"], 15000)
        self.assertEqual(result["converted_mm_s"], 250.00498962402344)
        for name, cap, acceleration, ticks in [
                ("x_only", 250.00498962402344, 2800, 1191784),
                ("explicit_xy", 200, 800, 1994332)]:
            trace = result[name]
            self.assertEqual((trace["entry_mm_s"], trace["cap_mm_s"],
                              trace["acceleration_mm_s2"]), (5, cap, acceleration))
            self.assertEqual(trace["ticks"], ticks)
            self.assertEqual(trace["seconds"], ticks / 4_200_000)
            self.assertEqual(trace["max_level"], 64)
            # The reconstructed timer rate includes integer reload truncation.
            self.assertGreater(trace["peak_mm_s"], cap)
        json.dumps(result, allow_nan=False)

    def test_below_both_caps_the_ramps_still_differ(self):
        result = compare_x_forms(100, 100)
        x, xy = result["x_only"], result["explicit_xy"]
        self.assertEqual(x["cap_mm_s"], xy["cap_mm_s"])
        self.assertEqual(x["peak_mm_s"], xy["peak_mm_s"])
        self.assertNotEqual(x["ticks"], xy["ticks"])

    def test_quantization_can_mask_a_difference(self):
        result = compare_x_forms(20, 5.01)
        self.assertEqual(result["x_only"]["ticks"], result["explicit_xy"]["ticks"])

    def test_limit_caps_and_truncated_ramp(self):
        result = compare_x_forms(0.1, 500)
        self.assertEqual(result["steps"], 8)
        self.assertEqual(result["x_only"]["cap_mm_s"], 350)
        self.assertEqual(result["explicit_xy"]["cap_mm_s"], 200)
        for axis in ("x_only", "explicit_xy"):
            self.assertLess(result[axis]["max_level"], 64)
            self.assertLess(result[axis]["peak_mm_s"], result[axis]["cap_mm_s"])

    def test_existing_staircase_reference_and_sample_integrity(self):
        for length, speed in [(0.1, 9), (3, 70.25), (12.5, 200), (500, 1000)]:
            result = compare_x_forms(length, speed)
            for name in ("x_only", "explicit_xy"):
                trace = result[name]
                reference = compare_straight(length, 5, trace["cap_mm_s"],
                                             trace["acceleration_mm_s2"], 4000)["stock"]
                self.assertEqual(trace["seconds"], reference["seconds"])
                self.assertEqual(trace["samples"], reference["samples"])
                self.assertEqual(trace["samples"][0], [0, 5])
                self.assertEqual(trace["samples"][-1][0], trace["seconds"])
                self.assertLessEqual(len(trace["samples"]), 260)
                for (t1, v1), (t2, v2) in zip(trace["samples"], trace["samples"][1:]):
                    self.assertLessEqual(t1, t2)
                    self.assertTrue(t1 == t2 or v1 == v2)

    def test_low_rates_and_invalid_inputs(self):
        for speed in [0, 0.64, 1, 4.9999, 5]:
            result = compare_x_forms(10, speed)
            self.assertFalse(result["modeled"])
            self.assertTrue(result["reason"])
            self.assertIsNone(result["x_only"])
            self.assertIsNone(result["explicit_xy"])
        for bad in (True, "1", None, math.inf, math.nan, -1, 1001, 10**400):
            with self.assertRaises(ValueError):
                compare_x_forms(50, bad)
            with self.assertRaises(ValueError):
                compare_x_forms(bad, 50)
