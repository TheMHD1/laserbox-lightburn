"""Offline scan review uses nominal preview segments only."""
from copy import deepcopy
import json
import math
import unittest

from laserbox.connect.scanlines import MAX_SEGMENTS, review_scanlines


def scans(positions, *, one_way=False, modulated=False, vertical=False, margins=True):
    """Build sweeps with non-marking positioning and asymmetric margins."""
    segments = []
    end = (0, 0)
    for i, pos in enumerate(positions):
        intervals = [(10, 20, 100)]
        if modulated:
            # Unchanged positive power, blank gap and a new positive level.
            intervals = [(10, 11, 100), (11, 12, 100), (12, 14, 0),
                         (14, 15, 100), (15, 20, 350)]
        if margins:
            intervals = [(8, 10, 0)] + intervals + [(20, 23, 0)]
        if i % 2 and not one_way:
            intervals = [(b, a, s) for a, b, s in reversed(intervals)]
        start = (intervals[0][0], pos)
        if end != start:
            segments.append([*end, *start, 0])
        segments.extend([a, pos, b, pos, s] for a, b, s in intervals)
        end = (intervals[-1][1], pos)
    if vertical:
        return [[y, x, v, u, s] for x, y, u, v, s in segments]
    return segments


class ScanlineReviewTests(unittest.TestCase):
    def test_serpentine_modal_changes_and_internal_blank_gaps(self):
        segments = scans([10, 10.1, 10.2, 10.3], modulated=True)
        segments.append([8, 10.3, 450, 299, 0])
        original = deepcopy(segments)
        result = review_scanlines(segments)
        self.assertEqual(original, segments)
        self.assertTrue(result["detected"])
        self.assertEqual(result["kind"], "raster")
        self.assertEqual(result["axis"], "X")
        self.assertEqual(result["direction"], "serpentine")
        self.assertEqual(result["rows"], 4)
        self.assertEqual(result["unique_rows"], 4)
        self.assertEqual(result["repeated_rows"], 0)
        self.assertEqual(result["steps"], 3)
        self.assertAlmostEqual(result["pitch_mm"], .1)
        self.assertEqual(result["power_levels"], 2)
        self.assertEqual(result["power_changes"], 20)
        self.assertEqual(result["marked_segments"], 16)
        self.assertEqual(result["other_marked_segments"], 0)
        self.assertEqual(result["overscan_low_mm"], 2)
        self.assertEqual(result["overscan_high_mm"], 3)
        self.assertEqual(result["bounds"], [8, 10, 23, 10.3])
        self.assertEqual(result["marked_bounds"], [10, 10, 20, 10.3])
        self.assertIn("Vector export", " ".join(result["warnings"]))
        json.dumps(result, allow_nan=False)

    def test_vertical_one_way_fill_with_diagonal_returns_and_rounded_pitch(self):
        result = review_scanlines(scans([20, 19.915, 19.831, 19.746], vertical=True, one_way=True))
        self.assertEqual(result["kind"], "fill")
        self.assertEqual(result["axis"], "Y")
        self.assertEqual(result["direction"], "one-way")
        self.assertEqual(result["steps"], 3)
        self.assertAlmostEqual(result["pitch_mm"], .085)
        self.assertEqual(result["overscan_low_mm"], 2)
        self.assertEqual(result["overscan_high_mm"], 3)
        self.assertEqual(result["bounds"], [19.746, 8, 20, 23])
        self.assertEqual(result["marked_bounds"], [19.746, 10, 20, 20])

    def test_mixed_sequence_types_and_split_blank_margins(self):
        segments = scans([2, 2.1, 2.2, 2.3], one_way=True)
        split = []
        for x, y, u, v, power in segments:
            if y == v and not power:
                midpoint = (x + u) / 2
                split.extend([(x, y, midpoint, v, 0), [midpoint, y, u, v, 0]])
            else:
                split.append((x, y, u, v, power))
        self.assertEqual(review_scanlines(tuple(split)), review_scanlines(segments))

    def test_no_overscan_with_repeated_row_passes(self):
        result = review_scanlines(scans([1, 1, 1.2, 1.2, 1.4, 1.4], margins=False))
        self.assertEqual(result["rows"], 6)
        self.assertEqual(result["unique_rows"], 3)
        self.assertEqual(result["steps"], 2)
        self.assertEqual(result["repeated_rows"], 3)
        self.assertAlmostEqual(result["pitch_mm"], .2)
        self.assertEqual(result["overscan_low_mm"], 0)
        self.assertEqual(result["overscan_high_mm"], 0)
        self.assertEqual(result["power_changes"], 0)
        self.assertEqual(result["bounds"], result["marked_bounds"])
        self.assertIn("passes", " ".join(result["warnings"]))

    def test_plain_parallel_lines_need_more_detail_than_modulated_rows(self):
        self.assertFalse(review_scanlines(scans([1, 1.1]))["detected"])
        self.assertTrue(review_scanlines(scans([1, 1.1], modulated=True))["detected"])
        self.assertFalse(review_scanlines(scans([1, 1.1, 1.2], one_way=True, margins=False))["detected"])
        self.assertTrue(review_scanlines(scans([1, 1.1, 1.2, 1.3], one_way=True, margins=False))["detected"])

    def test_diagonal_marks_other_axes_and_mixed_sweeps(self):
        segments = scans([1, 1.1, 1.2, 1.3])
        segments += [[8, 1.3, 0, 0, 50]]
        segments += scans([10, 10.1, 10.2], vertical=True)
        segments += [[10.2, 23, 0, 0, 0]]
        segments += scans([20, 20.1, 20.2], one_way=True)
        result = review_scanlines(segments)
        self.assertEqual(result["axis"], "X")
        self.assertEqual(result["rows"], 7)
        self.assertEqual(result["steps"], 5)
        self.assertEqual(result["marked_segments"], 7)
        self.assertEqual(result["other_marked_segments"], 4)
        self.assertEqual(result["direction"], "mixed")
        self.assertIn("Both axes", " ".join(result["warnings"]))

    def test_vector_shapes_irregular_rows_discontinuities_and_travel(self):
        box = [[1, 1, 16, 1, 100], [16, 1, 16, 1.1, 100],
               [16, 1.1, 1, 1.1, 100], [1, 1.1, 1, 1, 100]]
        cases = [
            [], [[0, 0, 10, 10, 0]], box * 5,
            scans([1] * 12, modulated=True), scans([1, 3, 5, 7]),
            scans([1, 1.1, 1.7, 1.9]), scans([1], modulated=True),
            [[1, i / 10, 30, i / 10, 50] for i in range(10)],
            [[i, i, i + 1, i + 1, 75] for i in range(10)],
            [[x, y, u, v, 0] for x, y, u, v, _ in scans(range(20))],
        ]
        for segments in cases:
            with self.subTest(case=segments[:3]):
                result = review_scanlines(segments)
                self.assertFalse(result["detected"])
                self.assertEqual(result["kind"], "none")
                self.assertEqual(result["rows"], 0)
                self.assertEqual(result["other_marked_segments"], sum(s[4] > 0 for s in segments))
                for field in ("axis", "direction", "pitch_mm", "bounds", "marked_bounds",
                              "overscan_low_mm", "overscan_high_mm"):
                    self.assertIsNone(result[field])

    def test_compact_at_preview_limit(self):
        segments = scans([i/100 for i in range(MAX_SEGMENTS//2)], margins=False)
        self.assertEqual(len(segments), MAX_SEGMENTS)
        result = review_scanlines(segments)
        self.assertEqual(result["rows"], MAX_SEGMENTS//2)
        self.assertEqual(result["steps"], MAX_SEGMENTS//2-1)
        self.assertLess(len(json.dumps(result, allow_nan=False)), 1200)
        with self.assertRaises(ValueError):
            review_scanlines(segments + [segments[0]])

    def test_invalid_inputs_rejected(self):
        for bad in (None, {}, "x", [None], [[]], [[0, 0, 0, 0, 10]], [[-1, 0, 1, 0, 10]],
                    [[0, 0, 501, 1, 10]], [[0, 0, 1, 301, 10]], [[0, 0, 1, 1, 1001]],
                    [[0, 0, 1, 1, True]], [[0, math.inf, 1, 1, 10]], [[0, 1, 1, 1, math.nan]]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                review_scanlines(bad)


if __name__ == "__main__":
    unittest.main()
