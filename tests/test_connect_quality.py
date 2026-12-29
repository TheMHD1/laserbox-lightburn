"""Synthetic measurements only. No hardware, files or network are required."""
from copy import deepcopy
import json
import math
import unittest

from laserbox.connect.quality import MAX_MEASUREMENTS, MAX_SPEEDS, analyze_measurements


def scans(*pairs):
    return dict(mode="scanning_offset", measurements=[
        dict(speed_mm_s=speed, separation_mm=separation) for speed, separation in pairs
    ])


def width_pair(kerf, scale=1, hole=10, outside=20):
    return dict(nominal_hole_mm=hole, measured_hole_mm=scale * hole + kerf,
                nominal_outside_mm=outside, measured_outside_mm=scale * outside - kerf)


def geometry(*pairs):
    return dict(mode="geometry", measurements=list(pairs))


class QualityTests(unittest.TestCase):
    def report(self, data):
        original = deepcopy(data)
        answer = analyze_measurements(data)
        self.assertEqual(data, original)
        self.assertEqual(answer["mode"], data["mode"])
        self.assertEqual(answer["sample_count"], len(data["measurements"]))
        self.assertEqual(answer["units"]["length"], "mm")
        self.assertTrue(all(isinstance(s, str) and s for s in answer["findings"]))
        self.assertLess(len(json.dumps(answer, allow_nan=False)), 8192)
        return answer

    def test_interleaved_scan_samples_with_signed_separation(self):
        data = scans((200, .22), (50, -.12), (50, -.14), (200, .20), (200, .24), (50, -.10))
        result = self.report(data)
        self.assertFalse(result["insufficient_data"])
        self.assertEqual(result["units"]["speed"], "mm/s")
        self.assertTrue(result["summary"]["median_sign_reversal"])
        self.assertIn("reverses direction across speeds", " ".join(result["findings"]))
        self.assertEqual(result["summary"]["endpoint_comparison"], dict(
            low_speed_mm_s=50, high_speed_mm_s=200, absolute_offset_change_mm=.05,
            uncertainty_change_mm=0, absolute_offset_ranges_overlap=False))
        slow, fast = result["summary"]["by_speed"]
        self.assertEqual((slow["speed_mm_s"], fast["speed_mm_s"]), (50, 200))
        self.assertEqual((slow["separation_mm"], fast["separation_mm"]), (-.12, .22))
        self.assertEqual((slow["offset_mm"], fast["offset_mm"]), (-.06, .11))
        for group in (slow, fast):
            self.assertEqual(group["sample_count"], 3)
            self.assertFalse(group["insufficient_data"])
            self.assertEqual(group["spread_mm"], .02)
            self.assertEqual(group["uncertainty_mm"], .01)
            self.assertEqual(group["outlier_count"], 0)
        data["measurements"].reverse()
        self.assertEqual(result, self.report(data))

    def test_single_speed_can_estimate_an_offset_without_a_speed_comparison(self):
        result = self.report(scans((10, .2), (10, .12), (10, .1), (10, .14)))
        self.assertFalse(result["insufficient_data"])
        self.assertIn("one speed", " ".join(result["findings"]))
        self.assertIsNone(result["summary"]["endpoint_comparison"])
        group, = result["summary"]["by_speed"]
        self.assertEqual(group["offset_mm"], .065)
        self.assertEqual(group["separation_mm"], .13)

    def test_sparse_or_identical_scans(self):
        result = self.report(scans((1, 0), (2, -.1), (2, .1), (3, 0), (3, 0), (3, 0)))
        self.assertTrue(result["insufficient_data"])
        self.assertIsNone(result["summary"]["endpoint_comparison"])
        one, two, three = result["summary"]["by_speed"]
        self.assertIsNone(one["uncertainty_mm"])
        self.assertIsNone(one["spread_mm"])
        self.assertTrue(two["insufficient_data"])
        self.assertEqual(two["offset_mm"], 0)
        self.assertAlmostEqual(two["uncertainty_mm"], math.sqrt(.005))
        self.assertIn("changes sign", " ".join(result["findings"]))
        self.assertEqual(three["uncertainty_mm"], 0)
        self.assertFalse(three["insufficient_data"])

    def test_reversing_direction_with_many_repeats_hides_misalignment(self):
        result = self.report(scans(*([(10, -.1), (10, .1)] * 6 + [(20, .1)] * 4)))
        first, second = result["summary"]["by_speed"]
        self.assertTrue(first["sign_reversal"])
        self.assertTrue(first["insufficient_data"])
        self.assertEqual(first["outlier_count"], 0)
        self.assertEqual(first["offset_mm"], 0)
        self.assertFalse(second["sign_reversal"])
        self.assertFalse(second["insufficient_data"])
        self.assertTrue(result["insufficient_data"])
        self.assertIsNone(result["summary"]["endpoint_comparison"])

    def test_distinguishes_smaller_offset_from_worse_repeatability(self):
        # The two absolute ranges touch at 0.09 mm, with unequal sample counts.
        result = self.report(scans((50, .18), (50, .20), (50, .22), (110, .50),
                                   (200, .06), (200, .12), (200, .12), (200, .18)))
        self.assertTrue(result["insufficient_data"])  # Sparse middle group
        self.assertFalse(result["summary"]["median_sign_reversal"])
        comparison = result["summary"]["endpoint_comparison"]
        self.assertTrue(comparison["absolute_offset_ranges_overlap"])
        self.assertEqual(comparison["absolute_offset_change_mm"], -.04)
        self.assertAlmostEqual(comparison["uncertainty_change_mm"], math.sqrt(.0006) - .01)
        self.assertIn("ranges overlap", " ".join(result["findings"]))

    def test_median_and_outlier_robustness_with_and_without_ties(self):
        for values in ((.2, .2, .2, .2, 9), (.18, .19, .2, .21, 9)):
            with self.subTest(values=values):
                answer = self.report(scans(*[(100, value) for value in values]))
                row, = answer["summary"]["by_speed"]
                self.assertTrue(answer["insufficient_data"])
                self.assertEqual(row["offset_mm"], .1)
                self.assertEqual(row["outlier_count"], 1)
                self.assertGreater(row["spread_mm"], 4)
                self.assertGreater(row["uncertainty_mm"], 1)
                self.assertIn("one speed", " ".join(answer["findings"]))

    def test_paired_widths_separate_kerf_and_scale_with_different_nominals(self):
        answer = self.report(geometry(width_pair(.10, 1.002), width_pair(.12, 1.003, 5, 25),
                                      width_pair(.14, 1.004, 30, 30)))
        self.assertEqual(answer["units"]["scale_error"], "%")
        self.assertFalse(answer["insufficient_data"])
        self.assertEqual(answer["summary"], dict(
            kerf_mm=.12, scale_error_pct=.3, kerf_spread_mm=.04, scale_spread_pct=.2,
            kerf_uncertainty_mm=.02, scale_uncertainty_pct=.1, outlier_count=0))

    def test_sparse_geometry_and_kerf_flags(self):
        answer = self.report(geometry(width_pair(0, .998)))
        self.assertTrue(answer["insufficient_data"])
        self.assertEqual(answer["summary"]["kerf_mm"], 0)
        self.assertEqual(answer["summary"]["scale_error_pct"], -.2)
        for name in ("kerf_spread_mm", "scale_spread_pct", "kerf_uncertainty_mm", "scale_uncertainty_pct"):
            self.assertIsNone(answer["summary"][name])
        answer = self.report(geometry(*[width_pair(-.1)] * 3))
        self.assertTrue(answer["insufficient_data"])
        self.assertEqual(answer["summary"]["kerf_mm"], -.1)
        self.assertIn("negative kerf", " ".join(answer["findings"]))

    def test_each_suspect_pair_counts_once(self):
        pairs = [width_pair(.1)] * 4 + [width_pair(.3, 1.1), width_pair(.1, .9)]
        answer = self.report(geometry(*pairs))
        self.assertTrue(answer["insufficient_data"])
        self.assertEqual(answer["summary"]["outlier_count"], 2)
        self.assertEqual(answer["summary"]["kerf_mm"], .1)
        self.assertEqual(answer["summary"]["scale_error_pct"], 0)
        self.assertEqual(answer["summary"]["scale_spread_pct"], 20)

    def test_conflicting_pairs_can_have_no_individual_outliers(self):
        for pair_a, pair_b, warning in (
                (width_pair(.1, .995), width_pair(.1, 1.005), "expansion versus contraction"),
                (width_pair(.1, 1.001), width_pair(.1, 1.005), "Scale error range"),
                (width_pair(.05), width_pair(.25), "Kerf range")):
            with self.subTest(warning=warning):
                answer = self.report(geometry(*([pair_a, pair_b] * 4)))
                self.assertTrue(answer["insufficient_data"])
                self.assertEqual(answer["summary"]["outlier_count"], 0)
                self.assertIn(warning, " ".join(answer["findings"]))

    def test_median_model_conflicts_with_one_nominal_size(self):
        result = self.report(geometry(width_pair(.15, outside=.20), width_pair(.21), width_pair(.25)))
        self.assertTrue(result["insufficient_data"])
        self.assertEqual(result["summary"]["outlier_count"], 0)
        self.assertIn("zero or negative width", " ".join(result["findings"]))
        self.assertIn("median model is 0.06 mm", " ".join(result["findings"]))

    def test_short_nominal_width_increases_sensitivity_even_for_exact_repeats(self):
        for width, shift in ((.01, 10), (10, .01)):
            with self.subTest(width=width):
                answer = self.report(geometry(*[width_pair(0, hole=width, outside=width)] * 3))
                self.assertEqual(answer["summary"]["scale_uncertainty_pct"], 0)
                self.assertFalse(answer["insufficient_data"])
                self.assertIn(f"by {shift:g} percentage points", " ".join(answer["findings"]))
                self.assertIn("median model is 0 mm", " ".join(answer["findings"]))

    def test_bounded_report_and_batch_limits(self):
        data = scans(*[(1 + i % MAX_SPEEDS, i / 1000) for i in range(MAX_MEASUREMENTS)])
        self.assertEqual(len(self.report(data)["summary"]["by_speed"]), MAX_SPEEDS)
        self.report(geometry(*[width_pair(.1)] * MAX_MEASUREMENTS))
        data["measurements"].append(data["measurements"][0])
        with self.assertRaises(ValueError):
            analyze_measurements(data)
        with self.assertRaises(ValueError):
            analyze_measurements(scans(*[(i + 1, 1) for i in range(MAX_SPEEDS + 1)]))

    def test_reject_invalid_batches_and_fields(self):
        for data in (None, [], {}, scans(), geometry(), dict(mode=[], measurements=[{}]),
                     dict(mode="geometry", measurements="data"), geometry(None), geometry(1),
                     geometry({}), geometry(dict(width_pair(0), apply=True)),
                     dict(scans((1, .1)), extra=True), dict(geometry(width_pair(0)), mode="other"),
                     scans((0, .1)), scans((-1, .1)), scans((1, 1e7)), scans((1, -1e7))):
            with self.subTest(data=data), self.assertRaises(ValueError):
                analyze_measurements(data)

        for data in (scans((100, 0)), geometry(width_pair(.1))):
            item = data["measurements"][0]
            for key in item:
                bad_values = [False, True, None, [], {}, "1", math.inf, -math.inf, math.nan, 10**500]
                if key != "separation_mm":
                    bad_values.extend((0, -1, 1e-300))
                for value in bad_values:
                    with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, key):
                        analyze_measurements(dict(data, measurements=[dict(item, **{key: value})]))


if __name__ == "__main__":
    unittest.main()
