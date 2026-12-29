import json
import tempfile
import unittest
from pathlib import Path

from laserbox.tools.classify_machine_snapshot import classify_snapshot


class ClassifyMachineSnapshotTests(unittest.TestCase):
    def make_snapshot(self, *, machine_type="", description=None, version=""):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        (root / "config").mkdir()
        (root / "responses").mkdir()
        (root / "config" / "machinetype.txt").write_text(machine_type)
        if description is not None:
            (root / "config" / "machine_desc.conf").write_text(json.dumps(description))
        if version:
            (root / "responses" / "version_v2.bin").write_text(version)
        return temp, root

    def test_original_high(self):
        temp, root = self.make_snapshot(machine_type="MLP", description={"hardware": {"describe": "High power air purifier"}}, version="40.15")
        with temp:
            result = classify_snapshot(root)
        self.assertEqual(result["classification"], "original_high")
        self.assertEqual(result["expected_roles"], ["motion_stm32", "rgb"])

    def test_original_low(self):
        temp, root = self.make_snapshot(machine_type="MLP", description={"hardware": {"describe": "Low power air purifier"}}, version="40.15")
        with temp:
            result = classify_snapshot(root)
        self.assertEqual(result["classification"], "original_low")
        self.assertIn("y1", result["expected_roles"])

    def test_mlm(self):
        temp, root = self.make_snapshot(machine_type="MLM", version="40.18")
        with temp:
            result = classify_snapshot(root)
        self.assertEqual(result["classification"], "mlm_mini")
        self.assertEqual(result["expected_roles"], ["motion_stm32", "motion_gd32"])

    def test_conflicting_signals_are_reported(self):
        temp, root = self.make_snapshot(machine_type="MLM", description={"hardware": {"describe": "High power air purifier"}}, version="40.18")
        with temp:
            result = classify_snapshot(root)
        self.assertEqual(result["classification"], "ambiguous")
        self.assertEqual(result["confidence"], "conflict")

    def test_missing_identity_is_incomplete(self):
        temp, root = self.make_snapshot()
        with temp:
            result = classify_snapshot(root)
        self.assertEqual(result["classification"], "unknown")
        self.assertEqual(result["confidence"], "incomplete")

    def test_live_st407_resolves_packaged_alternatives_and_trailing_nul(self):
        live = {"machine_type": "MLP123", "sub_version": "V_low_ST407",
                "version": {"motion_st407_app": "40.15.002.03.113"}}
        temp, root = self.make_snapshot(machine_type="MLP123\0",
            description={"hardware": {"describe": "Low power air purifier"}}, version=json.dumps(live))
        with temp:
            result = classify_snapshot(root)
            self.assertEqual(result["expected_roles"], ["motion_stm32", "rgb", "y1"])
            for patch in [{"machine_type": "MLP456"}, {"sub_version": "V_low_GD407"},
                          {"sub_version": "V_high"}, {"sub_version": "unknown"},
                          {"version": {"motion_gd407_app": "40.15.002.12.113"}}]:
                (root / "responses/version_v2.bin").write_text(json.dumps(dict(live, **patch)))
                self.assertIn(classify_snapshot(root)["confidence"], ("conflict", "incomplete"))
