"""Public package checks. All requests go to disposable local fakes."""
import json

import pytest

from laserbox import __version__, binding, cli, discover, lightburn_profile, paths, runner, wizard
from laserbox.connect import device
from laserbox.fake import Fake


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("LASERBOX_HOME", str(tmp_path / "support"))
    monkeypatch.delenv("LASERBOX_SIMULATOR", raising=False)
    monkeypatch.delenv("LASERBOX_PORTS", raising=False)
    return paths.support()


def test_version_and_package_data(isolated, capsys):
    assert cli.main(["version"]) == 0
    assert capsys.readouterr().out.strip() == __version__
    assert cli.main(["_check"]) == 0
    assert not isolated.exists()


def test_profile_files_do_not_enable_homing(isolated):
    for command in ("file", "preview"):
        assert cli.main(["lightburn", command]) == 0
    profiles = [json.loads(p.read_bytes())["DeviceList"][0] for p in (isolated/"lightburn").glob("*.lbdev")]
    assert len(profiles) == 2
    assert {p["Settings"]["NetworkPort"] for p in profiles} == {20003, 20005}
    assert all(p["Info"] == "127.0.0.1" and not p["HomeOnStartup"] for p in profiles)
    assert cli.main(["lightburn", "camera", "--height", "3"]) == 0
    files = list((isolated/"lightburn/camera").glob("*.lbcm"))
    assert len(files) == 3
    assert all("CameraURL" not in json.loads(p.read_bytes()) for p in files)


def test_demo_stays_local_and_temporary(isolated, capsys):
    with cli.simulation() as fake:
        demo = paths.support()
        assert demo != isolated
        assert device.simulator() == fake.base
        assert all(device.reach("192.0.2.10", port)[0] == "127.0.0.1" for port in device.PORTS)
        assert runner.ports()["driver"] != lightburn_profile.PORT
        assert runner.dashboard_url() == "http://127.0.0.1:21004"
        assert not runner.network_page_on()
        assert cli.main(["network-page", "on"]) == 1
        assert cli.main(["setup", "--yes"]) == 1
        assert cli.main(["find"]) == 0
        assert fake.serial not in capsys.readouterr().out
        assert binding.load_binding()["trust"] == "tested"
        assert not fake.jobs
    assert not demo.exists()
    assert paths.support() == isolated and not isolated.exists()
    assert device.simulator() is None
    assert runner.ports()["driver"] == lightburn_profile.PORT


def test_find_and_pair_without_leaking_identity(isolated, monkeypatch, capsys):
    with Fake() as laser:
        monkeypatch.setenv("LASERBOX_SIMULATOR", str(laser.base))
        found, = wizard.find()
        output = capsys.readouterr().out
        assert found.variant in output
        assert found.serial_hash not in output and laser.serial not in output
        assert binding.bind(found)["trust"] == "tested"
        laser.serial = "MLP-FICTIONAL-REPLACEMENT"
        with pytest.raises(binding.BindError):
            binding.bind(found)
        replacement, = discover.discover()
        with pytest.raises(binding.BindError):
            binding.bind(replacement)
        assert binding.load_binding()["identity"]["serial_sha256"] == found.serial_hash
        assert not laser.jobs


def test_other_variant_cannot_skip_frame(isolated, monkeypatch):
    with Fake(variant="V_low_GD407") as laser:
        monkeypatch.setenv("LASERBOX_SIMULATOR", str(laser.base))
        found, = discover.discover()
        with pytest.raises(binding.BindError):
            binding.bind(found)
        assert binding.bind(found, allow_untested=True)["trust"] == "frame-only"
        assert cli.main(["unlock"]) == 1
        assert binding.load_binding()["trust"] == "frame-only"
        assert not laser.jobs


def test_refused_variant_is_never_bound(isolated, monkeypatch):
    with Fake(variant="V_unknown") as laser:
        monkeypatch.setenv("LASERBOX_SIMULATOR", str(laser.base))
        found, = discover.discover()
        assert found.profile.status == "refused"
        with pytest.raises(device.WrongMachine):
            binding.bind(found, allow_untested=True)
        assert binding.load_binding() is None


def test_confirmation_defaults_to_no(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *_: "")
    assert not wizard.confirm("Continue?")
    assert cli.main(["uninstall"]) != 0
