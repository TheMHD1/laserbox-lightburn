import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from laserbox.tools.snapshot_manifest import build_manifest, restore_plan


class SnapshotManifestTests(unittest.TestCase):
    def make_snapshot(self, *, corrupt=False):
        temp = tempfile.TemporaryDirectory()
        root = Path(temp.name)
        (root / "config").mkdir()
        (root / "responses").mkdir()
        (root / "config" / "machinetype.txt").write_text("MLP")
        (root / "config" / "machine_desc.conf").write_text(json.dumps({"hardware": {"describe": "Low power air purifier"}}))
        (root / "config" / "points.json").write_bytes(b'{"points": []}')
        (root / "responses" / "version_v2.bin").write_bytes(b'40.15.019.00')
        (root / "responses" / "mac.bin").write_bytes(b'AA:BB:CC:DD:EE:FF')
        point_bytes = (root / "config" / "points.json").read_bytes()
        version_bytes = (root / "responses" / "version_v2.bin").read_bytes()
        source = {
            "schema": 1,
            "read_only": True,
            "base_url": "http://201.234.3.1:8080",
            "captured_utc": "2026-12-22T00:00:00+00:00",
            "endpoints": {
                "version_v2": {"path": "/system?action=version_v2", "http_status": 200, "size": len(version_bytes), "sha256": hashlib.sha256(version_bytes).hexdigest()},
                "mac": {"path": "/system?action=mac", "http_status": 200, "size": 17, "sha256": hashlib.sha256(b'AA:BB:CC:DD:EE:FF').hexdigest()},
            },
            "files": {
                "points.json": {"path": "/file", "http_status": 200, "present": True, "size": len(point_bytes), "sha256": hashlib.sha256(point_bytes).hexdigest()},
                "global_calib.json": {"path": "/file", "http_status": 200, "present": False, "size": 20, "sha256": "deadbeef"},
            },
        }
        (root / "snapshot.json").write_text(json.dumps(source))
        if corrupt:
            (root / "config" / "points.json").write_bytes(b"changed")
        return temp, root

    def test_manifest_hashes_identity_and_calibration(self):
        temp, root = self.make_snapshot()
        with temp:
            result = build_manifest(root)
        self.assertTrue(result["integrity"]["valid"])
        self.assertEqual(result["identity"]["mac"], "aa:bb:cc:dd:ee:ff")
        self.assertEqual(result["identity"]["classification"]["classification"], "original_low")
        self.assertTrue(result["calibration"]["points.json"]["present"])
        self.assertEqual(result["versions"]["version_v2"]["text"], "40.15.019.00")
        self.assertEqual(len(result["canonical_sha256"]), 64)

    def test_manifest_detects_changed_file(self):
        temp, root = self.make_snapshot(corrupt=True)
        with temp:
            result = build_manifest(root)
        self.assertFalse(result["integrity"]["valid"])
        self.assertTrue(result["errors"])

    def test_restore_plan_lists_planned_actions(self):
        temp, root = self.make_snapshot()
        with temp:
            plan = restore_plan(build_manifest(root))
        self.assertEqual(plan["mode"], "restore-plan")
        self.assertTrue(all(action["status"] == "planned" for action in plan["actions"]))
