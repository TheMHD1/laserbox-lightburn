import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "laserbox" / "tools" / "plan_job.py"


class PlanJobToolTests(unittest.TestCase):
    def run_tool(self, profile, gcode, *extra):
        with tempfile.TemporaryDirectory(prefix="laserbox-plan-") as temp:
            directory = Path(temp)
            profile_path = directory / "profile.json"
            gcode_path = directory / "job.gcode"
            profile_path.write_text(json.dumps(profile), encoding="utf-8")
            gcode_path.write_text(gcode, encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(TOOL), "--profile", str(profile_path), "--input", str(gcode_path),
                 "--machine-identity-hash", "m", "--calibration-hash", "c", *extra],
                cwd=ROOT, text=True, capture_output=True, check=False,
            )

    def profile(self, **overrides):
        value = {
            "name": "vector-safe", "machine_identity_hash": "m", "calibration_hash": "c",
            "mode": "vector", "capabilities": ["vector", "frame"],
        }
        value.update(overrides)
        return value

    def test_cli_emits_stable_canonical_json(self):
        first = self.run_tool(self.profile(), "G1 X1 Y2 S10 F100\n")
        second = self.run_tool(self.profile(), "G1 X1 Y2 S10 F100\n")
        self.assertEqual(first.returncode, 0)
        self.assertEqual(first.stdout, second.stdout)
        report = json.loads(first.stdout)
        self.assertEqual(report["mode"], "vector")
        self.assertEqual(report["planned_lines"], ["G1 X1 Y298 S10 F100"])
        self.assertIn("report_sha256", report)
        self.assertNotIn("timestamp", report)

    def test_cli_frame_only_is_laser_disabled(self):
        result = self.run_tool(self.profile(), "G0 X1 Y2\nG1 X4 Y6 S900 F100\n", "--frame-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["mode"], "frame")
        self.assertEqual(report["positive_power_lines"], 0)
        self.assertTrue(all("S0" in line or line == "M5" or line.startswith("G0") for line in report["planned_lines"]))

    def test_cli_rejects_binding_and_validation_errors(self):
        mismatch = self.run_tool(self.profile(), "G1 X1 Y2 S10\n", "--frame-only")
        self.assertEqual(mismatch.returncode, 0)
        with tempfile.TemporaryDirectory(prefix="laserbox-plan-profile-") as temp:
            profile_path = Path(temp) / "profile.json"
            gcode_path = Path(temp) / "job.gcode"
            profile_path.write_text(json.dumps(self.profile()), encoding="utf-8")
            gcode_path.write_text("G1 X999 Y2 S10\n", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(TOOL), "--profile", str(profile_path), "--input", str(gcode_path),
                 "--machine-identity-hash", "other", "--calibration-hash", "c"],
                cwd=ROOT, text=True, capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("machine identity", result.stderr)


if __name__ == "__main__":
    unittest.main()
