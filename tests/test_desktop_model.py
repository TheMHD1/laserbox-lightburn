"""Numerical checks for the desktop 1.1.9 flat education worker model."""
import json
import math
import unittest

from laserbox.motion_lab.desktop import desktop_parameters


class DesktopTests(unittest.TestCase):
    def test_vector_branches_rounding_and_unclamped_speed(self):
        for feed, expected in ((100, 10), (2000, 10), (2125, 10.3), (3000, 12),
                               (5000, 16), (6000, 18), (15000, 36)):
            result = desktop_parameters(feed / 60, "vector")
            self.assertAlmostEqual(result["feed_mm_min"], feed)
            self.assertEqual((result["m32_p"], result["m33_p"]), (expected, expected))
            self.assertEqual((result["m34_s"], result["rapid_mm_min"]), (0, 8000))
            self.assertEqual(result["vector_extrapolated"], feed > 5000)
            self.assertIsNone(result["pitch_mm"])
            self.assertIsNone(result["overscan_mm"])

    def test_vector_local_preference_and_fallback(self):
        for setting, effective, value in ((None, 16, 12), (9.99, 16, 12),
                                          (10, 10, 10), (25, 25, 15)):
            result = desktop_parameters(50, "vector", max_acceleration=setting)
            self.assertEqual(result["vector_max_setting"], effective)
            self.assertEqual(result["m32_p"], value)

    def test_raster_integer_root_caps_and_mode_boundary(self):
        for feed, expected in ((25, 10), (120, 10), (121, 11), (5000, 70),
                               (5001, 70), (6000, 77), (15000, 122), (1200000, 1000)):
            result = desktop_parameters(feed / 60, "raster", max_acceleration=29)
            self.assertEqual((result["m32_p"], result["m33_p"]), (expected, 10))
            self.assertEqual(result["m34_s"], int(feed > 5000))
            self.assertEqual(result["rapid_mm_min"], 15000 if feed > 5000 else 8000)
            self.assertIsNone(result["vector_max_setting"])

    def test_bitmap_selector_to_pitch(self):
        for selector, nominal in ((115, 0.07875), (140, 0.0675), (190, 0.05625),
                                  (215, 0.045), (300, 0.03375), (200, 0.05)):
            result = desktop_parameters(100, "raster", line_density=selector)
            self.assertAlmostEqual(result["pitch_mm"], nominal, delta=1e-7)

    def test_education_raster_edge_geometry(self):
        for speed in (15, 100, 250):
            for left, expected in ((None, None), (-1, 0), (0, 0), (2.5, 2.5),
                                   (19.99, 19.99), (20, 20), (250, 20)):
                result = desktop_parameters(speed, "raster", left_mm=left)
                self.assertEqual(result["overscan_mm"], 20)
                self.assertEqual(result["left_overscan_mm"], expected)
                self.assertEqual(result["right_overscan_mm"], 20)
                self.assertEqual(result["left_clipped"], None if left is None else left < 20)

    def test_invalid_input_and_numeric_only_result(self):
        for operation in ("raster", "vector"):
            for value in (True, False, None, "4", -1, 0, math.nan, math.inf, 10**400):
                with self.assertRaises(ValueError):
                    desktop_parameters(value, operation)
            result = desktop_parameters(100, operation)
            self.assertTrue(all(type(v) in (int, float, bool, type(None)) for v in result.values()))
            json.dumps(result, allow_nan=False)
        for selector in (0, -1, "190", 115.5, False, math.nan):
            with self.assertRaises(ValueError):
                desktop_parameters(100, "raster", line_density=selector)
        with self.assertRaises(ValueError):
            desktop_parameters(100, "rotate")
        with self.assertRaises(ValueError):
            desktop_parameters(100, "vector", max_acceleration=math.inf)
        with self.assertRaises(ValueError):
            desktop_parameters(100, "raster", left_mm=math.nan)
