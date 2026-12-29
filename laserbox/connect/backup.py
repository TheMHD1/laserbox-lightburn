"""Local, read-only snapshot of settings and calibration from a paired, idle Laserbox."""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import tempfile
import zipfile

from .. import paths
from ..live_api import LiveDown
from .device import Offline, difference, identity

CONFIG = ("points.json", "laser_calibration.txt", "global_calib.json",
          "otherSetting.json", "cam_calibration.zip")
NAME = re.compile(r"machine-[0-9]{8}-[0-9]{6}-[0-9]{6}")


def summary(app):
    if app.support is None or app.live is None:
        return {"available": False, "saved": [], "lighting": False}
    folder = app.support / "backups"
    saved = sorted((p.name for p in folder.glob("machine-*")
                    if NAME.fullmatch(p.name) and p.is_dir() and (p / "manifest.json").is_file()), reverse=True)
    return {"available": True, "saved": saved[:20],
            "lighting": (app.support / "private/reference.sha256").is_file()
                        and (app.support / "reference/camera-white.zip").is_file()}


def _idle(app):
    if app.live is None:
        raise ValueError("Start the local bridge before backing up.")
    try:
        code, state = app.live.json("GET", "/state", timeout=2)
    except LiveDown as exc:
        raise ValueError("The live driver is unavailable.") from exc
    if (code != 200 or not isinstance(state, dict) or state.get("job", True) is not None
            or (state.get("head") or {}).get("moving") is not False):
        raise ValueError("Wait for the job and head movement to finish.")
    status = app.device.status(force=True)
    if not status.get("online") or status.get("state") != "P_IDLE":
        raise ValueError("Backups require a connected, idle Laserbox.")
    return status


def _white_reference(support, values):
    """Copy only a validated calibration reference, never unpack vendor archive paths."""
    from PIL import Image
    calibration = values.get("cam_calibration.zip")
    if not calibration:
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(calibration)) as source:
            info = source.getinfo("light.jpg")
            if info.file_size > 12 * 1024 * 1024 or info.flag_bits & 1:
                return False
            raw = source.read(info)
        with Image.open(io.BytesIO(raw), formats=("JPEG",)) as photo:
            if photo.size != (2592, 1944):
                return False
            photo.verify()
    except (OSError, ValueError, KeyError, RuntimeError, zipfile.BadZipFile, Image.DecompressionBombError):
        return False
    cleaned, outer = io.BytesIO(), io.BytesIO()
    with zipfile.ZipFile(cleaned, "w") as archive:
        archive.writestr("light.jpg", raw)
    with zipfile.ZipFile(outer, "w") as archive:
        archive.writestr("config/points.json", values["points.json"])
        archive.writestr("config/cam_calibration.zip", cleaned.getvalue())
    paths.write_private(support / "reference/camera-white.zip", outer.getvalue())
    paths.write_private(support / "private/reference.sha256", sha256(outer.getvalue()).hexdigest())
    return True


def save(app):
    if app.support is None:
        raise ValueError("This dashboard has no local support folder.")
    base = _idle(app)
    via, device = base["interface"], app.device
    def read(name):
        return device.transport.read(name, via)
    def check():
        if difference(identity(read("version")), device.pin["identity"]):
            raise ValueError("Machine identity changed. No backup was kept.")
    check()
    grid = read("points")
    if sha256(grid).hexdigest() != device.pin.get("points_sha256"):
        raise ValueError("Camera calibration does not match this machine. Run setup again.")
    values = {"points.json": grid}
    for name in CONFIG[1:]:
        _idle(app)
        try:
            raw = read("backup/" + name)
        except Offline:
            continue
        if raw.lstrip().startswith(b"{"):
            try:
                if json.loads(raw).get("result") == "failed":
                    continue
            except (ValueError, AttributeError):
                continue
        if raw:
            values[name] = raw
    _idle(app)
    check()
    settings = {k: base.get(k) for k in ("variant", "package", "versions", "checks", "run_on_seconds")}
    values["settings.json"] = json.dumps(settings, sort_keys=True, indent=2).encode()
    root = paths.private_folder(app.support / "backups")
    stamp = datetime.now(timezone.utc)
    name = stamp.strftime("machine-%Y%m%d-%H%M%S-%f")
    manifest = {"schema": 1, "created_utc": stamp.isoformat(), "read_only": True,
                "files": {k: {"sha256": sha256(v).hexdigest(), "size": len(v)} for k, v in values.items()},
                "missing": [item for item in CONFIG if item not in values]}
    with tempfile.TemporaryDirectory(dir=root, prefix=".snapshot-") as temp:
        work = paths.private_folder(Path(temp) / "snapshot")
        for key, raw in values.items():
            paths.write_private(work / key, raw)
        paths.write_private(work / "manifest.json", json.dumps(manifest, indent=2))
        work.rename(root / name)
    try:
        lighting = _white_reference(app.support, values)
    except OSError:
        lighting = False
    if lighting:
        app.cameras.field.cache_clear()
    return {"name": name, "saved": len(values), "missing": manifest["missing"], "lighting": lighting}
