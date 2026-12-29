import json
import unittest

from laserbox.quality_profiles import (
    QualityProfile,
    QualityProfileError,
    default_profile,
    deterministic_report,
    plan_job,
)


class QualityProfileTests(unittest.TestCase):
    def setUp(self):
        self.profile = default_profile("machine-1", "calibration-1")

    def test_default_profile_is_bound_to_identity_and_calibration(self):
        self.assertEqual(self.profile.width_mm, 500)
        self.assertEqual(self.profile.height_mm, 300)
        self.assertTrue(self.profile.mirror_y)
        self.assertFalse(self.profile.z_enabled)
        self.assertEqual(self.profile.mode, "vector")
        self.assertIn("frame", self.profile.capabilities)
        with self.assertRaises(QualityProfileError):
            plan_job(["G1 X1 Y1 S10"], self.profile, machine_identity_hash="other", calibration_hash="calibration-1")
        with self.assertRaises(QualityProfileError):
            plan_job(["G1 X1 Y1 S10"], self.profile, machine_identity_hash="machine-1", calibration_hash="other")

    def test_vector_plan_mirrors_y_and_is_deterministic(self):
        lines = ["G0 X10 Y20", "G1 X30 Y40 S250 F600", "M5"]
        first = plan_job(lines, self.profile, machine_identity_hash="machine-1", calibration_hash="calibration-1")
        second = plan_job(tuple(lines), self.profile, machine_identity_hash="machine-1", calibration_hash="calibration-1")
        self.assertEqual(first.planned_lines, ("G0 X10 Y280", "G1 X30 Y260 S250 F600", "M5"))
        self.assertEqual(deterministic_report(first), deterministic_report(second))
        self.assertEqual(first.envelope, (10.0, 260.0, 30.0, 280.0))
        self.assertEqual(first.positive_power_lines, 1)

    def test_vector_requires_explicit_power_and_rejects_z(self):
        with self.assertRaisesRegex(QualityProfileError, "explicit S"):
            plan_job(["G0 X0 Y0", "G1 X1 Y1"], self.profile, machine_identity_hash="machine-1", calibration_hash="calibration-1")
        with self.assertRaisesRegex(QualityProfileError, "disabled Z"):
            plan_job(["G1 X1 Y1 Z2 S10"], self.profile, machine_identity_hash="machine-1", calibration_hash="calibration-1")

    def test_bounds_margin_power_and_feed_are_checked(self):
        bounded = QualityProfile(
            name="bounded", machine_identity_hash="m", calibration_hash="c",
            margin_mm=2, max_power=100, max_feed=500,
        )
        with self.assertRaisesRegex(QualityProfileError, "bounds"):
            plan_job(["G1 X1 Y1 S10 F100"], bounded, machine_identity_hash="m", calibration_hash="c")
        with self.assertRaisesRegex(QualityProfileError, "power"):
            plan_job(["G1 X10 Y10 S101 F100"], bounded, machine_identity_hash="m", calibration_hash="c")
        with self.assertRaisesRegex(QualityProfileError, "feed"):
            plan_job(["G1 X10 Y10 S10 F501"], bounded, machine_identity_hash="m", calibration_hash="c")

    def test_overscan_requires_capability_and_is_bounded(self):
        with self.assertRaisesRegex(QualityProfileError, "overscan capability"):
            QualityProfile(name="bad", machine_identity_hash="m", calibration_hash="c", overscan_mm=1)
        profile = QualityProfile(
            name="scan", machine_identity_hash="m", calibration_hash="c",
            mode="raster", margin_mm=5, overscan_mm=5, capabilities=frozenset({"raster", "overscan"}),
        )
        for lines in (["G1 X-5 Y10 S0", "G1 X10 Y10 S10"], ["G1 X1 Y10 S10"],
                      ["G1 X2 Y10 S0", "G1 X10 Y10 S10"], ["G0 X2 Y10", "M3 S10"]):
            with self.assertRaises(QualityProfileError):
                plan_job(lines, profile, machine_identity_hash="m", calibration_hash="c")
        job = plan_job(["G1 X0 Y10 S0", "G1 X5 Y10 S0", "G1 X10 Y10 S10"], profile,
                       machine_identity_hash="m", calibration_hash="c")
        self.assertEqual(job.envelope, (0.0, 290.0, 10.0, 290.0))

    def test_raster_is_disabled_without_capability(self):
        profile = QualityProfile(name="scan", machine_identity_hash="m", calibration_hash="c", mode="raster")
        with self.assertRaisesRegex(QualityProfileError, "raster capability"):
            plan_job(["G1 X1 Y1 S10 F100"], profile, machine_identity_hash="m", calibration_hash="c")

    def test_frame_only_has_zero_power_and_no_raster_capability_requirement(self):
        profile = QualityProfile(name="frame", machine_identity_hash="m", calibration_hash="c", mode="raster")
        job = plan_job(["G0 X10 Y20", "G1 X30 Y40 S500 F100"], profile,
                       machine_identity_hash="m", calibration_hash="c", frame_only=True)
        self.assertEqual(job.mode, "frame")
        self.assertEqual(job.positive_power_lines, 0)
        self.assertEqual(job.planned_lines[0], "M5")
        self.assertEqual(job.planned_lines[-1], "M5")
        self.assertTrue(all("S0" in line or line == "M5" or line.startswith("G0") for line in job.planned_lines))

    def test_profile_json_round_trip_is_canonical(self):
        restored = QualityProfile.from_dict(json.loads(json.dumps(self.profile.to_dict())))
        self.assertEqual(restored.to_dict(), self.profile.to_dict())
        self.assertEqual(restored.digest, self.profile.digest)


if __name__ == "__main__":
    unittest.main()
