"""Unmodified download samples and Windows setup against loopback devices."""
import hashlib
import io
import zipfile
import json
from pathlib import Path
import re
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from laserbox import binding, cli, desktop, lightburn_profile, paths
from laserbox.connect import backup, device, link
from laserbox.fake import Fake
from laserbox.live_job import convert, laser_off
from laserbox.viewer import READS, WRITES
from tests.test_live import Rig
from tests.test_live_job import job_strokes, moves, source_strokes

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
DARK = (EXAMPLES / "01-Motion-and-Air-ZERO-POWER.gcode").read_text("ascii")
MARK = (EXAMPLES / "02-POWERED-10pct-8mms.gcode").read_text("ascii")


class TestLightBurnFiles(Rig):
    def test_gcode_air_layers_are_in_order_and_never_mark(self):
        self.send("$AIR=AUTO\n")
        self.until("ok")
        self.begin(DARK)
        self.assertEqual(self.actions(), ["upload"])
        self.assertTrue(laser_off(self.fake.jobs[0]))
        self.assertEqual(re.findall(r"M15 S[01]", self.fake.jobs[0]), ["M15 S0", "M15 S1"])
        self.assertEqual(self.driver.record["air"], "mixed")
        self.send("\x18")
        self.phase(None)
        self.assertNotIn("start", self.actions())

    def test_gcode_mark_waits_for_confirmation_and_keeps_air_on(self):
        self.begin(MARK)
        self.assertEqual(self.actions(), ["upload"])
        self.assertEqual(self.driver.record["peak_power_pct"], 10)
        self.assertEqual(self.driver.record["peak_speed_mm_s"], 8)
        self.assertEqual(self.driver.record["air"], "on")
        self.assertFalse(laser_off(self.fake.jobs[0]))
        self.assertNotIn("M15 S0", self.fake.jobs[0])
        self.assertEqual(job_strokes(self.fake.jobs[0]), source_strokes(MARK))
        self.send("\x18")
        self.phase(None)
        self.assertNotIn("start", self.actions())


def test_sample_mark_bounds_and_working_speed():
    for height in (0, 3, 20):
        job = convert(MARK, height, air_per_layer=True)
        assert job.fires and job.marked == (241, 141, 249, 149)
        actual = [move for move in moves(job.gcode) if move[3]]
        assert len(actual) == 7
        assert {(m[0], m[3], m[4], m[5]) for m in actual} == {("G1", 100, 480, 4)}
        assert MARK.rstrip().endswith("G1 S0\nM5\nM2")
    assert lightburn_profile.device()["Settings"]["S_Scale"] == 1000


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("LASERBOX_HOME", str(tmp_path / "owner"))
    monkeypatch.delenv("LASERBOX_SIMULATOR", raising=False)
    monkeypatch.delenv("LASERBOX_PORTS", raising=False)
    return paths.support()


def test_launcher_exports_profiles_without_starting_a_bridge(isolated):
    state = desktop.handle("state", {})
    assert not state["bound"] and not state["active"]
    folder = Path(desktop.handle("files", {})["folder"])
    for name in ["Laserbox-LIVE.lbdev", "Laserbox-preview.lbdev", "Laserbox-materials.clb"]:
        assert (folder/name).is_file()
    camera = Path(desktop.handle("camera", {})["folder"])
    assert len(list(camera.glob("*.lbcm"))) == 3
    assert not (paths.private() / "device.json").exists()


def test_launcher_refuses_identity_change_between_selection_and_pairing(isolated, monkeypatch):
    with Fake() as fake:
        monkeypatch.setenv("LASERBOX_SIMULATOR", str(fake.base))
        with pytest.raises(ValueError, match="simulation"):
            desktop.handle("find", {})
        monkeypatch.setattr(desktop, "simulator", lambda: None)
        choice = desktop.handle("find", {})
        assert choice["variant"] == "V_low_ST407"
        assert fake.serial not in str(choice)
        fake.serial = "MLP-other-simulated"
        with pytest.raises(ValueError, match="changed"):
            desktop.handle("pair", choice)
        assert binding.load_binding() is None
        confirmed = desktop.handle("find", {})
        result = desktop.handle("pair", confirmed)
        assert Path(result["folder"]).is_dir()
        assert binding.load_binding()["identity"]["serial_sha256"] == confirmed["identity"]
        assert not fake.log


def test_launcher_rejects_outside_address_and_unrecognized_models(isolated, monkeypatch):
    with pytest.raises(ValueError, match="private IPv4"):
        desktop.handle("find", {"ip":"127.0.0.1"})
    with pytest.raises(ValueError, match="private IPv4"):
        desktop.handle("find", {"ip":"example.org"})
    with Fake(variant="V_unknown") as fake:
        monkeypatch.setenv("LASERBOX_SIMULATOR", str(fake.base))
        monkeypatch.setattr(desktop, "simulator", lambda: None)
        with pytest.raises(ValueError, match="other models"):
            desktop.handle("find", {})
        assert not fake.log


def fake_app():
    dev = device.Device.load(paths.private(), transport=device.Transport(link.Finder(paths.private())))
    live = Mock()
    live.json.return_value = 200, {"job": None, "head": {"moving": False}}
    return SimpleNamespace(device=dev, support=paths.support(), live=live, cameras=Mock())


def test_local_snapshot_is_read_only_and_omits_missing_files(isolated):
    with cli.simulation() as fake:
        app = fake_app()
        result = backup.save(app)
        folder = app.support / "backups" / result["name"]
        manifest = json.loads((folder / "manifest.json").read_bytes())
        assert manifest["read_only"]
        assert manifest["files"]["points.json"]["sha256"] == hashlib.sha256(fake.points).hexdigest()
        assert "cam_calibration.zip" in result["missing"]
        assert backup.summary(app)["saved"] == [result["name"]]
        assert not fake.jobs and not fake.log
        assert not result["lighting"]
        app.live.json.return_value = 200, {"job": {"phase": "waiting"}, "head": {"moving": False}}
        with pytest.raises(ValueError, match="finish"):
            backup.save(app)
        app.live.json.return_value = 200, {"job": None, "head": {"moving": False}}
        fake.serial = "MLP-test-mismatch"
        with pytest.raises(ValueError):
            backup.save(app)
        assert backup.summary(app)["saved"] == [result["name"]]


def test_local_backup_and_logging_never_pass_the_network_gateway():
    for url in ("/api/live/backup", "/api/observation", "/device-live.lbdev", "/device-preview.lbdev"):
        assert not READS.fullmatch(url)
        assert not WRITES.fullmatch(url)


def test_desktop_rejects_update_while_running(isolated, monkeypatch):
    monkeypatch.setattr(desktop.runner, "running", lambda: {"active": True})
    for name in ("install-check", "unregister", "find"):
        with pytest.raises(ValueError):
            desktop.handle(name, {})


def test_camera_reference_backup_uses_only_the_paired_calibration(isolated):
    from PIL import Image
    from laserbox.connect.cameras import CameraFeeds
    with cli.simulation() as fake:
        app = fake_app()
        reference = io.BytesIO()
        Image.new("RGB", (2592, 1944), (128, 128, 128)).save(reference, "JPEG")
        calibration = io.BytesIO()
        with zipfile.ZipFile(calibration, "w") as archive:
            archive.writestr("light.jpg", reference.getvalue())
            archive.writestr("unused.txt", "not exported to lighting reference")
        original = app.device.transport.read

        def read(name, interface):
            if name == "backup/cam_calibration.zip":
                return calibration.getvalue()
            return original(name, interface)

        app.device.transport.read = read
        result = backup.save(app)
        assert result["lighting"] is True
        assert backup.summary(app)["lighting"]
        cache = CameraFeeds(app.device, app.support)
        assert cache.field(30).size == (1960, 1160)
        assert not fake.log and not fake.jobs
        with zipfile.ZipFile(app.support / "reference/camera-white.zip") as archive:
            with zipfile.ZipFile(io.BytesIO(archive.read("config/cam_calibration.zip"))) as inside:
                assert inside.namelist() == ["light.jpg"]


def test_uncalibrated_camera_does_not_publish_a_reference(isolated):
    assert not backup._white_reference(isolated, {"cam_calibration.zip": b"not a camera archive"})
    assert not (isolated / "reference/camera-white.zip").exists()
