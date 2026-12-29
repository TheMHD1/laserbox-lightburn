"""Offline measurements only. No transport or vendor components are needed."""
from copy import deepcopy
from itertools import pairwise
import json
import math
import random
import unittest

from laserbox.connect.path_review import MAX_CONTOURS, MAX_SEGMENTS, review_segments


def paths(*loops):
    result = []
    end = None
    for loop in loops:
        if end is not None:
            result.append([*end, *loop[0], 0])
        result.extend([*a, *b, 100] for a, b in pairwise(loop))
        end = loop[-1]
    return result


def box(x, y=0, size=1):
    return [(x, y), (x + size, y), (x + size, y + size), (x, y + size), (x, y)]


class PathReviewTests(unittest.TestCase):
    def test_same_reverse_and_extra_passes_are_not_pair_counts(self):
        segments = [[1, 1, 4, 5, 300], [4, 5, 1, 1, 0],
                    [1, 1, 4, 5, 300], [4, 5, 1, 1, 75], [1, 1, 4, 5, 75]]
        data = review_segments(segments)
        self.assertEqual(data["marked_segments"], 4)
        self.assertEqual(data["contours"], 2)
        self.assertEqual(data["possible_repeats"], 3)
        self.assertEqual(data["reversed_repeats"], 2)
        self.assertEqual(data["partial_repeats"], 0)
        self.assertEqual(data["repeated_mm"], 15)
        self.assertIsNone(data["route"])
        self.assertIn("intentional", data["route_reason"])

    def test_occurrences_covering_prior_gaps_are_counted_once(self):
        segments = [[1, 3, 1, 5, 7], [1, 7, 1, 9, 8],
                    [1, 8, 1, 4, 8], [1, 3, 1, 9, 8]]
        data = review_segments(segments)
        self.assertEqual(data["possible_repeats"], 2)
        self.assertEqual(data["partial_repeats"], 1)
        self.assertEqual(data["reversed_repeats"], 2)
        self.assertEqual(data["repeated_mm"], 8)

    def test_oblique_decimals_exactly_collinear_and_offset_neighbor(self):
        data = review_segments([
            [.1, .9, .3, .3, 10],
            [.4, 0, .2, .6, 10],
            [.1, .90000000000001, .3, .30000000000001, 10],
        ])
        self.assertEqual(data["possible_repeats"], 1)
        self.assertEqual(data["partial_repeats"], 1)
        self.assertEqual(data["reversed_repeats"], 1)
        self.assertAlmostEqual(data["repeated_mm"], math.hypot(.1, .3))

    def test_touches_crossings_and_travel_do_not_count(self):
        data = review_segments([
            [0, 0, 4, 4, 10], [4, 4, 8, 8, 10], [8, 8, 0, 0, 0],
            [0, 4, 4, 0, 10], [6, 6, 6, 1, 10], [0, 0, 8, 8, 0]
        ])
        self.assertEqual(data["possible_repeats"], 0)
        self.assertEqual(data["repeated_mm"], 0)
        self.assertIsNone(data["route"])

    def test_random_intervals_match_independent_unit_span_oracle(self):
        rng = random.Random(407)
        for _ in range(20):
            segments = []
            histories = [set(), set()]
            repeats = partial = reverse = excess = 0
            for _ in range(100):
                x, y = rng.sample(range(81), 2)
                segments.append([x, 12, y, 12, 200])
                spans = set(range(min(x, y), max(x, y)))
                old = spans & (histories[0] | histories[1])
                repeats += bool(old)
                reverse += bool(spans & histories[x < y])
                partial += bool(old and spans - old)
                excess += len(old)
                histories[x > y].update(spans)
            data = review_segments(segments)
            self.assertEqual(data["possible_repeats"], repeats)
            self.assertEqual(data["partial_repeats"], partial)
            self.assertEqual(data["reversed_repeats"], reverse)
            self.assertEqual(data["repeated_mm"], excess)

    def test_route_comparison_excludes_entry_and_exit_and_preserves_input(self):
        segments = [[0, 0, 10, 0, 0]]
        segments += paths(box(10), box(30)[::-1], box(20), box(40))
        segments += [[40, 0, 100, 100, 0]]
        original = deepcopy(segments)
        data = review_segments(segments)
        self.assertEqual(segments, original)
        self.assertEqual(data["contours"], 4)
        self.assertEqual(data["route"], {
            "travel_mm": 50, "candidate_mm": 30, "reduction_mm": 20,
        })
        self.assertEqual(set(data), {
            "marked_segments", "contours", "possible_repeats", "partial_repeats",
            "reversed_repeats", "repeated_mm", "route", "route_reason",
        })
        json.dumps(data, allow_nan=False)

    def test_block_comparison_agrees_with_full_distance_recomputation(self):
        rng = random.Random(407)
        grid = [(3 * i, 3 * j) for i in range(10) for j in range(10)]

        def distance(points):
            return math.fsum(math.dist(a, b) for a, b in pairwise(points))

        for size in range(4, 14):
            points = rng.sample(grid, size)
            data = review_segments(paths(*(box(*point) for point in points)))
            lengths = [distance(points)]
            for start in range(1, size - 2):
                for end in range(start + 2, size):
                    order = points[:start] + points[start:end][::-1] + points[end:]
                    lengths.append(distance(order))
            self.assertAlmostEqual(data["route"]["travel_mm"], lengths[0])
            self.assertAlmostEqual(data["route"]["candidate_mm"], min(lengths))

    def test_no_shorter_comparison(self):
        data = review_segments(paths(box(0), box(10), box(20), box(30)))
        self.assertEqual(data["route"]["reduction_mm"], 0)
        self.assertEqual(data["route"]["travel_mm"], 30)
        self.assertEqual(data["route"]["candidate_mm"], 30)

    def test_no_comparison_for_ambiguous_contours(self):
        cases = {
            "nested": paths(box(0, 0, 10), box(2, 2), box(14), box(18)),
            "touch": paths(box(0), box(1, 1), box(4), box(7)),
            "overlap": paths(box(0), box(.5, .5), box(4), box(7)),
            "repeated": paths(box(0), box(4), box(0), box(7)),
            "open": paths(box(0), box(4), box(6)[:-1], box(8)),
            "cross": paths(box(0), [(4, 0), (5, 1), (4, 1), (5, 0), (4, 0)], box(6), box(8)),
            "concave": paths(box(0), [(4, 0), (5, 0), (4.4, .4), (4, 1), (4, 0)], box(6), box(8)),
            "scan": paths(*[[(0, y), (5, y)] for y in range(30)]),
            "short": paths(box(0), box(3), box(6)),
            "large": paths(*[box(i, size=.25) for i in range(MAX_CONTOURS + 1)]),
            "travel only": [[0, 0, 1, 1, 0]],
            "empty": [],
        }
        for name, segments in cases.items():
            with self.subTest(name=name):
                data = review_segments(segments)
                self.assertIsNone(data["route"])
                self.assertTrue(data["route_reason"])

    def test_unknown_gap_travel_detour_and_power_changes_abstain(self):
        ordinary = paths(box(10), box(30), box(20), box(40))
        mixed = deepcopy(ordinary)
        mixed[-1][-1] = 200
        gap = ordinary[:4] + ordinary[5:]
        detour = ordinary[:4] + [[10, 0, 12, 7, 0], [12, 7, 30, 0, 0]] + ordinary[5:]
        for segments in (mixed, gap, detour):
            data = review_segments(segments)
            self.assertIsNone(data["route"])
            self.assertTrue(data["route_reason"])

    def test_bounded_dense_repeats(self):
        segments = [[0, 1, (i + 1) / 1000, 1, 1] for i in range(MAX_SEGMENTS)]
        data = review_segments(segments)
        self.assertEqual(data["possible_repeats"], MAX_SEGMENTS - 1)
        self.assertEqual(data["partial_repeats"], MAX_SEGMENTS - 1)
        self.assertEqual(data["repeated_mm"], (MAX_SEGMENTS - 1) * MAX_SEGMENTS / 2000)
        self.assertIsNone(data["route"])
        with self.assertRaises(ValueError):
            review_segments(segments + [segments[0]])

    def test_malformed_and_nonfinite_input(self):
        for bad in (None, [], [1, 2, 3], [1, 1, 1, 1, 1], [1, 2, 3, math.inf, 1],
                    [math.nan, 1, 2, 3, 1], [0, 0, 2, 1, True], [1, 2, 3, 4, -1],
                    [0, 0, 501, 2, 3], [0, 0, 2, 301, 3], [1, 2, 3, 4, 1001]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                review_segments([bad])


if __name__ == "__main__":
    unittest.main()
