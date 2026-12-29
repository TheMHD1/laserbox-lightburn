"""Numerical and scope checks against actual local preview records."""
from copy import deepcopy
import json
import math
import random
import unittest

from laserbox.preview import analyze_preview, MAX_SEGMENTS
from laserbox.motion_lab.curve import Curve
from laserbox.motion_lab.job_sweep import sweep
from laserbox.motion_lab.junctions import compare_junctions


def preview(body):
    result = analyze_preview(f"G21 G90\n{body}\nM2")
    assert not result["errors"], result["errors"]
    return result


class JobSweepTests(unittest.TestCase):
    def test_per_move_rates_include_blank_feeds_and_unscaled_rapids(self):
        job = preview("G0X30\nM4G1Y20F600S100\nY40F1200S0\nG0X60")
        job.update(revision=42, source="GRBL preview", stream_outcome="played")
        before = deepcopy(job)
        result = sweep(job, 800, 8000)
        self.assertEqual(job, before)
        self.assertEqual(result["revision"], 42)
        self.assertEqual(result["rapid_assumption_mm_min"], 8000)
        self.assertEqual(result["segments"], 4)
        self.assertEqual(result["rapid_segments"], 2)
        self.assertEqual(result["feed_segments"], 2)
        self.assertEqual(result["zero_power_feed_segments"], 1)
        self.assertEqual(result["feed_mm"], 40)
        self.assertEqual(result["power_changes"], 1)
        self.assertEqual(result["feed_changes"], 1)
        self.assertEqual(result["feed_change_joins"], 0)
        short, long = result["examples"]
        self.assertEqual([short["first_move"], long["first_move"]], [2, 3])
        self.assertEqual([short["length_mm"], long["length_mm"]], [20, 20])
        self.assertEqual([r["feed_pct"] for r in result["rows"]], [75, 100, 125, 150])
        rapid = 2 * Curve(30, 8000 / 60, 800, 8000).duration
        self.assertAlmostEqual(result["rapid_s"], rapid)
        for row in result["rows"]:
            k = row["feed_pct"] / 100
            self.assertAlmostEqual(row["nominal_s"], 60 * 60 / 8000 + 3 / k)
            self.assertAlmostEqual(row["max_request_mm_s"], 20 * k)
            total = rapid + sum(Curve(20, v * k, 800, 8000).duration for v in (10, 20))
            for key in ("exact_stop_s", "merged_s", "lookahead_s"):
                self.assertAlmostEqual(row[key], total)
            self.assertAlmostEqual(row["delta_s"], total - result["rows"][1]["lookahead_s"])
            self.assertAlmostEqual(row["peak_mm_s"], 20 * k)
            self.assertEqual(row["at_cap_runs"], 2)
        self.assertGreater(result["rows"][0]["delta_s"], 0)
        self.assertLess(result["rows"][-1]["delta_s"], 0)
        json.dumps(result, allow_nan=False)

    def test_short_segments_reach_a_cap_only_as_a_long_straight_run(self):
        job = preview("M4G1F6000S100\n" + "\n".join(f"X{i}" for i in range(1, 101)))
        result = sweep(job, 1000, 10000)
        self.assertEqual(result["feed_runs"], 1)
        self.assertEqual(result["feed_segments"], 100)
        example, = result["examples"]
        self.assertEqual(example["kind"], "only")
        self.assertEqual((example["first_move"], example["last_move"]), (1, 100))
        self.assertEqual(example["length_mm"], 100)
        self.assertEqual(example["request_mm_s"], 100)
        self.assertEqual(example["rows"], [{k: r[k] for k in ("feed_pct", "lookahead_s", "peak_mm_s")}
                                           for r in result["rows"]])
        for row in result["rows"]:
            cap = row["feed_pct"]  # This fixture requests 100 mm/s at 100%.
            self.assertAlmostEqual(row["exact_stop_s"], 100 * Curve(1, cap, 1000, 10000).duration)
            self.assertAlmostEqual(row["merged_s"], Curve(100, cap, 1000, 10000).duration)
            self.assertEqual(row["lookahead_s"], row["merged_s"])
            self.assertEqual(row["at_cap_segments"], 0)
            self.assertEqual(row["at_cap_runs"], 1)
            self.assertLess(row["exact_stop_peak_mm_s"], row["peak_mm_s"])
            self.assertEqual(row["peak_mm_s"], cap)
            self.assertGreater(row["cruise_mm"], 0)
        rows = result["rows"]
        self.assertEqual(rows[0]["exact_stop_s"], rows[3]["exact_stop_s"])
        self.assertGreater(rows[0]["lookahead_s"], rows[3]["lookahead_s"])
        self.assertAlmostEqual(rows[1]["cruise_mm"], 80)
        # At the exact threshold a cap can be touched with no cruise.
        touch = sweep(preview("G1X20F6000"), 1000, 10000)["rows"][1]
        self.assertEqual(touch["at_cap_runs"], 1)
        self.assertEqual(touch["cruise_mm"], 0)

    def test_turns_reversals_mode_power_and_rapids_split_chains(self):
        job = preview("G1M4X0.1Y0.2F6000S100\nX0.3Y0.6\nX0.4Y0.8000000000001\n"
                      "X0.3Y0.6\nX1\nM3X2\nS101X3\nG0X4\nG1X5")
        result = sweep(job, 600, 6000)
        self.assertEqual(result["feed_segments"], 8)
        # Only the first two decimal diagonals are forward and collinear.
        self.assertEqual(result["feed_runs"], 7)
        self.assertEqual(result["power_changes"], 1)
        self.assertEqual(result["mode_changes"], 1)
        self.assertEqual(result["feed_change_joins"], 0)
        for row in result["rows"]:
            self.assertLess(row["merged_s"], row["exact_stop_s"])
            self.assertEqual(row["merged_s"], row["lookahead_s"])
            self.assertEqual(row["at_cap_runs"], 0)
            self.assertEqual(row["cruise_mm"], 0)
            self.assertEqual(row["delta_s"], 0)

    def test_lookahead_brakes_before_a_lower_cap_after_merging(self):
        job = preview("M4G1X1S100F15000\nX5\nX10F600\nY20F1200")
        result = sweep(job, 800, 8000)
        self.assertEqual(result["feed_changes"], 2)
        self.assertEqual(result["feed_runs"], 3)
        self.assertEqual(result["feed_change_joins"], 1)
        short, long = result["examples"]
        self.assertEqual((short["kind"], short["first_move"], short["last_move"]), ("shortest", 1, 2))
        self.assertEqual((long["kind"], long["first_move"], long["last_move"]), ("longest", 4, 4))
        for i, row in enumerate(result["rows"]):
            k = row["feed_pct"] / 100
            planned = compare_junctions([5, 5], [250 * k, 10 * k], 800, 8000)
            tail = Curve(20, 20 * k, 800, 8000)
            self.assertAlmostEqual(row["merged_s"], planned["exact_stop_seconds"] + tail.duration)
            self.assertAlmostEqual(row["lookahead_s"], planned["seconds"] + tail.duration)
            self.assertLess(row["lookahead_s"], row["merged_s"])
            self.assertLess(row["merged_s"], row["exact_stop_s"])
            self.assertAlmostEqual(row["peak_mm_s"], planned["segments"][0]["peak_mm_s"])
            self.assertAlmostEqual(short["rows"][i]["lookahead_s"], planned["segments"][0]["seconds"])
            self.assertAlmostEqual(long["rows"][i]["lookahead_s"], tail.duration)
            self.assertEqual(row["at_cap_runs"], 2)
            # The second run starts at cap and needs only the braking half.
            braking = (10 * k) ** 1.5 / math.sqrt(8000)
            self.assertAlmostEqual(row["cruise_mm"], 5 - braking + 20 * k * tail.phases[3][0])

    def test_rest_to_rest_matches_independent_integrator(self):
        rng = random.Random(407)
        for _ in range(40):
            d, v = 10**rng.uniform(-2.9, 2.69), 10**rng.uniform(-1.8, 2.8)
            a, j = 10**rng.uniform(-1, 4.5), 10**rng.uniform(-1, 6)
            job = preview(f"G1X{d:.10f}F{60 * v:.10f}")
            for row in sweep(job, a, j)["rows"]:
                reference = compare_junctions([job["distance_mm"]], [row["max_request_mm_s"]], a, j)
                top = reference["segments"][0]["peak_mm_s"]
                self.assertTrue(math.isclose(row["lookahead_s"], reference["seconds"], rel_tol=1e-9))
                self.assertTrue(math.isclose(row["peak_mm_s"], top, rel_tol=1e-9))
                # On the two symmetric ramps, mean speed is half of peak.
                cruise = 2 * job["distance_mm"] - top * reference["seconds"]
                self.assertAlmostEqual(row["cruise_mm"], cruise, delta=1e-8)

    def test_refuse_partial_relative_arcs_bad_receipts_and_inconsistent_records(self):
        job = preview("M4G1F600X1S10")
        for bad in (None, [], analyze_preview("G1X1F100"), preview("G0X5"),
                    preview("G91G1X1F100"), preview("G2X10I5F100"),
                    preview("G1F100X0.0001"), preview("G1X1F60001")):
            with self.assertRaises(ValueError):
                sweep(bad, 600, 6000)
        for edits in (dict(errors=["x"]), dict(segment_count=2), dict(arc_chords=1),
                      dict(segment_count=True), dict(segment_count=MAX_SEGMENTS+1),
                      dict(revision=True), dict(preview_origin="bottom_left"),
                      dict(source="GRBL preview"), dict(stream_outcome="cancelled"),
                      dict(stream_outcome="received"), dict(rates_mm_min=[]), dict(laser_modes=[5]),
                      dict(laser_modes=[4.0]), dict(rates_mm_min=[None]), dict(segments=[None]),
                      dict(segments=[[0, 0, 1, 0]]), dict(segments=[[1, 0, 2, 0, 10]]),
                      dict(segments=[[0, 0, 1, 0, 1001]]), dict(start_xy=[1, 0]), dict(end_xy=[2, 0])):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                sweep(dict(job, **edits), 600, 6000)
        for bad in (True, False, 0, .001, 10**400, math.inf, math.nan, "10", None):
            for record, a, j in ((job, bad, 1), (job, 1, bad), (dict(job, rates_mm_min=[bad]), 1, 1)):
                with self.assertRaises(ValueError):
                    sweep(record, a, j)
        for bad in (True, False, -1, 10**400, math.inf, math.nan, "10", None):
            with self.assertRaises(ValueError):
                sweep(dict(job, segments=[[0, 0, 1, 0, bad]]), 1, 1)

    def test_resource_bounds_and_extreme_limits(self):
        job = preview("G1F6000X1")
        job.update(segments=[[i % 2, 0, 1 - i % 2, 0, 0] for i in range(MAX_SEGMENTS)],
                   rates_mm_min=[6000] * MAX_SEGMENTS, laser_modes=[5] * MAX_SEGMENTS,
                   segment_count=MAX_SEGMENTS, end_xy=[0, 0])
        result = sweep(job, .01, 10000000)
        self.assertEqual(result["feed_runs"], MAX_SEGMENTS)
        self.assertLess(len(json.dumps(result, allow_nan=False)), 5000)
        alternating = preview("G1\n" + "\n".join(f"X{i / 1000:.3f}F{100 + i % 2}"
                                                  for i in range(1, 4099)))
        with self.assertRaisesRegex(ValueError, "4,096"):
            sweep(alternating, 100000, .01)
        extreme = sweep(preview("G1X.001F.6\nX500Y300F60000"), 100000, .01)
        json.dumps(extreme, allow_nan=False)
