"""Check continuous junction profiles independently of their plotting samples."""
import json
import math
import random
import unittest

from laserbox.motion_lab.curve import Curve
from laserbox.motion_lab.junctions import compare_junctions


def rest_time(length, cap, a, j):
    # Independent closed-form peak, solving the no-cruise distance equation
    # first for triangular acceleration and then its saturated counterpart.
    threshold = a*a/j
    peak = (length * math.sqrt(j) / 2)**(2/3)
    if peak > threshold:
        peak = 2*a*length / (math.sqrt(threshold**2 + 4*a*length) + threshold)
    peak = min(cap, peak)
    rise = 2*math.sqrt(peak/j) if peak <= threshold else peak/a + a/j
    return length/peak + rise


class JunctionTests(unittest.TestCase):
    def check_profile(self, report):
        joins = report["junctions"]
        self.assertEqual(joins[0], {"time_s": 0, "speed_mm_s": 0, "position_mm": 0})
        self.assertEqual(joins[-1]["speed_mm_s"], 0)
        self.assertEqual(joins[-1]["time_s"], report["seconds"])
        self.assertEqual(joins[-1]["position_mm"], report["total_mm"])
        self.assertEqual(len(joins), len(report["segments"]) + 1)
        for name, times in (("samples", joins), ("exact_stop_samples", report["exact_stop_junctions"])):
            points = report[name]
            self.assertTrue(all(a[0] < b[0] for a, b in zip(points, points[1:])))
            checkpoints = {t: v for t, v in points}
            for join in times:
                self.assertEqual(checkpoints[join["time_s"]], join["speed_mm_s"])
            for point, stop in zip(joins, report["exact_stop_junctions"], strict=True):
                self.assertEqual(stop["speed_mm_s"], 0)
                self.assertEqual(point["position_mm"], stop["position_mm"])

        # Velocity is quadratic within each constant-jerk phase. Simpson's rule
        # integrates it exactly and is independent of the planner's position law.
        for i, segment in enumerate(report["segments"]):
            u, w = joins[i], joins[i+1]
            length, cap = report["lengths_mm"][i], report["caps_mm_s"][i]
            self.assertAlmostEqual(w["position_mm"] - u["position_mm"], length, delta=1e-9)
            self.assertAlmostEqual(w["time_s"] - u["time_s"], segment["seconds"], delta=1e-8)
            self.assertLessEqual(max(u["speed_mm_s"], w["speed_mm_s"], segment["peak_mm_s"]), cap)
            self.assertTrue(1 <= len(segment["phases"]) <= 7)
            v = u["speed_mm_s"]
            elapsed = distance = a = 0.0
            peak = v
            for dt, j in segment["phases"]:
                self.assertGreater(dt, 0)
                self.assertLessEqual(abs(j), report["jerk_mm_s3"])
                end_a = a + j * dt
                self.assertLessEqual(abs(end_a), report["acceleration_mm_s2"] + 1e-8)
                mid_v = v + dt * (a + j * dt / 4) / 2
                end_v = v + dt * (a + end_a) / 2
                velocities = [v, mid_v, end_v]
                if j and 0 < -a / j < dt:
                    velocities.append(v - a*a / (2*j))
                self.assertGreaterEqual(min(velocities), -1e-9)
                self.assertLessEqual(max(velocities), cap + 1e-9)
                peak = max(peak, *velocities)
                distance += dt * (v + 4*mid_v + end_v) / 6
                elapsed += dt
                v, a = end_v, end_a
            self.assertAlmostEqual(distance, length, delta=1e-8)
            self.assertAlmostEqual(v, w["speed_mm_s"], delta=1e-9)
            self.assertAlmostEqual(a, 0, delta=1e-8)
            self.assertAlmostEqual(peak, segment["peak_mm_s"], delta=1e-9)
            self.assertAlmostEqual(elapsed, segment["seconds"], delta=1e-9)

    def test_early_braking_and_no_cap_carry(self):
        report = compare_junctions([5, 5], [250, 10], 800, 8000)
        self.check_profile(report)
        self.assertEqual(report["junctions"][1]["speed_mm_s"], 10)
        self.assertEqual(report["junctions"][1]["position_mm"], 5)
        self.assertGreater(report["segments"][0]["peak_mm_s"], 10)
        self.assertEqual(report["segments"][1]["peak_mm_s"], 10)
        self.assertAlmostEqual(report["seconds"], 0.7828067854679427)
        self.assertAlmostEqual(report["exact_stop_seconds"], 0.8421524397781454)
        self.assertTrue(all(v <= 10 for t, v in report["samples"]
                            if t >= report["junctions"][1]["time_s"]))

    def test_both_passes_reach_past_several_short_segments(self):
        lengths, caps = [10, 0.01, 0.01, 10], [250, 250, 250, 10]
        down = compare_junctions(lengths, caps, 800, 8000)
        up = compare_junctions(lengths[::-1], caps[::-1], 800, 8000)
        for result in (down, up):
            self.check_profile(result)
        speeds = [p["speed_mm_s"] for p in down["junctions"]]
        self.assertTrue(10.01 > speeds[1] > speeds[2] > speeds[3] == 10)
        self.assertEqual(speeds, [p["speed_mm_s"] for p in reversed(up["junctions"])])
        self.assertAlmostEqual(down["seconds"], up["seconds"])

    def test_cruise_only_middle_and_single_segment(self):
        report = compare_junctions((100, 10, 100), (20, 20, 20), 40, 200)
        self.check_profile(report)
        self.assertEqual(report["segments"][1]["phases"], [[0.5, 0]])
        single = compare_junctions([7], [50], 100, 1000)
        self.check_profile(single)
        self.assertEqual(single["samples"], single["exact_stop_samples"])
        self.assertAlmostEqual(single["seconds"], Curve(7, 50, 100, 1000).duration)

    def test_randomized_integral_endpoint_and_exact_stop_reference(self):
        rng = random.Random(407)
        for _ in range(100):
            count = rng.randint(1, 9)
            lengths = [10**rng.uniform(-3, 2.69) for _ in range(count)]
            caps = [10**rng.uniform(-2, 3) for _ in range(count)]
            a, j = 10**rng.uniform(0, 4), 10**rng.uniform(1, 6)
            result = compare_junctions(lengths, caps, a, j)
            self.check_profile(result)
            baseline = math.fsum(rest_time(d, c, a, j) for d, c in zip(lengths, caps))
            self.assertAlmostEqual(baseline, result["exact_stop_seconds"], delta=1e-8)
            self.assertLessEqual(result["seconds"], baseline + 1e-8)

    def test_resource_limits_and_extreme_valid_numbers(self):
        for a, j in ((0.01, 10000000), (100000, 0.01)):
            result = compare_junctions([500, 0.001] * 64, [0.01, 1000] * 64, a, j)
            self.check_profile(result)
            self.assertLessEqual(len(result["samples"]), 1 + 128*36)
            json.dumps(result, allow_nan=False)

    def test_invalid_inputs(self):
        for lengths, caps in [([], []), ([1], [2, 3]), ([1] * 129, [2] * 129),
                              ("1", [1]), ([1], None), ([501], [1]), ([1], [1001])]:
            with self.assertRaises(ValueError):
                compare_junctions(lengths, caps, 1, 1)
        for value in (True, False, math.nan, math.inf, None, "1", -1, 0, 10**400):
            for args in (([value], [1], 1, 1), ([1], [value], 1, 1),
                         ([1], [1], value, 1), ([1], [1], 1, value)):
                with self.assertRaises(ValueError):
                    compare_junctions(*args)
