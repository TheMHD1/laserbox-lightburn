"""The device "Laserbox LIVE" for LightBurn.

LightBurn keeps its devices in one settings file. Its format was checked only in
LightBurn 2.2 on macOS, so only there the device is added directly. Everywhere else
this writes a device file that you import in LightBurn yourself. The other devices
in LightBurn are never changed, and the old settings file is always kept as a copy.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys

from . import paths

GUID, NAME, PORT = "LXlive5Bz7", "Laserbox LIVE", 20005
PREVIEW_GUID, PREVIEW_NAME, PREVIEW_PORT = "LXb40Prvw2", "Laserbox USB • Preview", 20003
FILE = "Laserbox-LIVE.lbdev"
MAX_PREFS = 32 * 1024 * 1024
IMPORT_HELP = """\
  1. Open LightBurn. In the Laser window, press Devices.
  2. Press Import and choose this file:
     {path}
  3. Press OK, then choose "Laserbox LIVE" in the list in the Laser window."""

# LightBurn 2.x stores macros as a device level list (seen in 2.0.03 to 2.2.00
# exports). The numbered Macro0_Label keys inside Settings are from 1.x.
MACROS = [
    {"Label": "Material 3 mm", "Content": "$T=3\n"},
    {"Label": "Material 5 mm", "Content": "$T=5\n"},
    {"Label": "Measure thickness", "Content": "$M\n"},
    {"Label": "Show thickness", "Content": "$T\n"},
    {"Label": "Machine status", "Content": "$LB\n"},
    {"Label": "Allow moves (bed clear)", "Content": "$MOVE\n"},
    {"Label": "Allow start (15 min)", "Content": "$ARM\n"},
    {"Label": "Air: per layer", "Content": "$AIR=AUTO\n"},
    {"Label": "Air: always on", "Content": "$AIR=ON\n"},
    {"Label": "Air: always off", "Content": "$AIR=OFF\n"},
]

# Values the owner may change in LightBurn. An update leaves them alone.
FREE = {"DisplayName", "GUID", "Macros", "Settings", "JogContinuous", "DefaultCutList",
        "DefaultToolCutList", "PositionTimerEnable", "RestAppApiEnabled", "RestAppApiPort"}
FREE_SETTINGS = {"LastExportExt", "DockState_Console", "DockState_Camera", "DockState_Cameras",
                 "DockState_Macros", "DockState_Move", "Units", "DisableStart"}


class ProfileError(ValueError):
    """Why LightBurn was not changed, for the owner."""


class NeedsImport(ProfileError):
    """This LightBurn cannot be changed directly. The device file must be imported by hand."""


# ----------------------------------------------------------------- the device

def device():
    return {
        "GUID": GUID, "DisplayName": NAME, "ProfilePath": "GRBL", "Name": "GRBL", "Type": "TCP",
        "Info": "127.0.0.1", "Width": 490, "Height": 290,       # the original editor's bed
        "MirrorX": False, "MirrorY": True,                      # origin top left
        "HomeOnStartup": False,                                 # connecting must never move the machine
        "JogContinuous": False, "EnableLaser2Offset": False,
        "EnableProcessOffset": False, "DefaultCutList": [], "DefaultToolCutList": [],
        "PositionTimerEnable": True, "RestAppApiEnabled": True, "RestAppApiPort": 19520,
        "RestPendantEnabled": False, "Settings": {
            "NetworkPort": PORT, "NetworkTimeout": 4000, "EnableBoundsCheck": True, "FrameBoundsCheck": True,
            "EnableDTR": False,
            # $J states the distance in one line, so the driver can answer or refuse
            # it. Plain G0 jogs would look like the start of a job.
            "EnableGrblJCommand": True, "EnableZ": False, "EnableU": False,
            # Fire and laser-on framing are for visible diode beams. LightBurn's
            # manual warns against them on CO2. Off also disables Shift + Frame.
            "LaserFire_Enable": False, "LaserFire_Power": 0, "LaserFrame_Enable": False,
            "S_Scale": 1000, "StartGCode": "G21 G90 G94\n", "EndGCode": "M5\n",
            # M8 for air assist. The job header of this machine controls its own air.
            "AirAssistM7": False, "EnableLaser2": False, "NegativeZ": False, "RelativeZOnly": False,
            # Each frame is an uploaded job. Repeating it would upload without end.
            "ContinuousFrame": False, "UseG0ForOverscan": False, "LastExportExt": "gcode",
            "DockState_Console": True, "DockState_Camera": True, "DockState_Cameras": True,
            "ForceSValueOutput": True, "Units": 0, "TransferMode": 0, "DisableStart": False,
            "DockState_Macros": True, "DockState_Move": True,
        },
        "Macros": [dict(m) for m in MACROS],
    }


def preview_device():
    """A device that only draws in the dashboard. It never reaches the laser."""
    found = device()
    found.update(GUID=PREVIEW_GUID, DisplayName=PREVIEW_NAME, Width=500, Height=300)
    del found["Macros"]
    found["Settings"].update(NetworkPort=PREVIEW_PORT, EnableGrblJCommand=False)
    for key in ("DockState_Macros", "DockState_Move"):
        del found["Settings"][key]
    return found


def file_text(which=device):
    return json.dumps({"DeviceList": [which()]}, indent=4, ensure_ascii=False) + "\n"


def write_file(folder=None, *, preview=False):
    """Write the file that LightBurn imports. Returns its path."""
    folder = Path(folder) if folder else paths.support() / "lightburn"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / ("Laserbox-preview.lbdev" if preview else FILE)
    path.write_text(file_text(preview_device if preview else device), "utf-8")
    return path


# ------------------------------------------------------- LightBurn on this computer

def prefs_path():
    if sys.platform == "darwin":
        return Path.home() / "Library/Preferences/LightBurn/prefs.ini"
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "LightBurn/prefs.ini"
    return Path.home() / ".config/LightBurn/prefs.ini"


def installed():
    """(True, False or None for not known, version or "")."""
    if sys.platform == "darwin":
        for folder in (Path("/Applications"), Path.home() / "Applications"):
            try:
                info = plistlib.loads((folder / "LightBurn.app/Contents/Info.plist").read_bytes())
                return True, str(info.get("CFBundleShortVersionString") or "")
            except (OSError, ValueError, plistlib.InvalidFileException):
                continue
        return (True if prefs_path().is_file() else None), ""
    if os.name == "nt":
        for name in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
            if os.environ.get(name) and (Path(os.environ[name]) / "LightBurn/LightBurn.exe").is_file():
                return True, ""
    return (True if prefs_path().is_file() else None), ""


def running():
    """True, False, or None when that cannot be found out."""
    try:
        if os.name == "nt":
            found = subprocess.run(["tasklist", "/FI", "IMAGENAME eq LightBurn.exe", "/NH", "/FO", "CSV"],
                                   capture_output=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
            return b"lightburn.exe" in found.stdout.lower() if found.returncode == 0 else None
        found = subprocess.run(["pgrep", "-x", "LightBurn"], capture_output=True, timeout=20)
        return {0: True, 1: False}.get(found.returncode)
    except (OSError, subprocess.SubprocessError):
        return None


def require_closed():
    now = running()
    if now is not False:
        raise ProfileError("LightBurn is open. Save your work, quit LightBurn, then try again." if now else
                           "Could not find out whether LightBurn is open.")


# ------------------------------------------------------------ editing its settings

def _devices(prefs):
    devices, active = prefs.get("DeviceList"), prefs.get("DefaultDevice")
    if (not isinstance(devices, list) or type(active) is not int or not (0 <= active < len(devices))
            or any(not isinstance(d, dict) or not isinstance(d.get("GUID"), str) or not d["GUID"] for d in devices)
            or len({d["GUID"] for d in devices}) != len(devices)):
        raise NeedsImport("LightBurn's settings file looks different from the one this program knows.")
    return devices, active


def _find(devices):
    # A copy imported by hand may have the name but another ID.
    found = [i for i, d in enumerate(devices) if d["GUID"] == GUID or d.get("DisplayName") == NAME]
    if len(found) > 1:
        raise ProfileError(f"LightBurn has two {NAME} devices. Delete one of them under Devices first.")
    if not found:
        return None
    seen, settings = devices[found[0]], devices[found[0]].get("Settings")
    if not isinstance(settings, dict) or (seen.get("Name"), seen.get("Type"), seen.get("Info"),
                                          settings.get("NetworkPort")) != ("GRBL", "TCP", "127.0.0.1", PORT):
        raise ProfileError(f"LightBurn already has another device with the name or ID of {NAME}. "
                           "Rename or delete it under Devices first.")
    return found[0]


def edit(prefs, action, previous=None):
    """Add or update ("install"), or remove, our device. Every other device stays as it is."""
    devices, active = _devices(prefs)
    index, wanted = _find(devices), device()
    if action == "install" and index is None:
        if prefs.get("RestAllowNetwork", True) is not False:
            # LightBurn's own programming interface may be open to the network here. Do not add to that.
            wanted["RestAppApiEnabled"] = False
        devices.append(wanted)
    elif action == "install":
        present = devices[index]
        for key, value in wanted.items():
            if key not in FREE:
                present[key] = value
            elif key not in ("Macros", "Settings", "RestAppApiEnabled"):
                present.setdefault(key, value)
        for key, value in wanted["Settings"].items():
            if key in FREE_SETTINGS:
                present["Settings"].setdefault(key, value)
            else:
                present["Settings"][key] = value
        # Add missing buttons. Keep the owner's own buttons, names and shortcuts.
        macros = present.get("Macros")
        macros = macros if isinstance(macros, list) else []
        contents = {str(m.get("Content", "")).strip().upper() for m in macros if isinstance(m, dict)}
        present["Macros"] = macros + [m for m in wanted["Macros"] if m["Content"].strip() not in contents]
    elif action == "remove":
        if index is None:
            raise ProfileError(f"LightBurn has no device {NAME}.")
        guids = [d["GUID"] for d in devices]
        chosen = guids[active] if active != index else previous
        rest = [d for i, d in enumerate(devices) if i != index]
        if chosen not in [d["GUID"] for d in rest]:
            raise ProfileError("Choose another device in LightBurn, quit it and try again.")
        prefs["DeviceList"] = rest
        prefs["DefaultDevice"] = [d["GUID"] for d in rest].index(chosen)
    else:
        raise ValueError(action)


def _read(path):
    try:
        info = path.lstat()
        if not path.is_file() or path.is_symlink() or info.st_nlink != 1 or info.st_size > MAX_PREFS:
            raise NeedsImport("LightBurn's settings file is not an ordinary file.")
        data = path.read_bytes()
        prefs = json.loads(data)
    except FileNotFoundError:
        raise NeedsImport("LightBurn's settings file was not found. LightBurn makes it when it is opened "
                          "for the first time.") from None
    except (OSError, ValueError, RecursionError) as exc:
        if isinstance(exc, ProfileError):
            raise
        raise NeedsImport("LightBurn's settings file could not be read.") from None
    if not isinstance(prefs, dict):
        raise NeedsImport("LightBurn's settings file looks different from the one this program knows.")
    return data, prefs


def state(path=None):
    """"installed", "absent" or "unknown". Only reads."""
    try:
        _, prefs = _read(path or prefs_path())
        return "absent" if _find(_devices(prefs)[0]) is None else "installed"
    except ProfileError:
        return "unknown"


def change(action, path=None, backups=None):
    """Edit LightBurn's settings. Returns one sentence. Raises NeedsImport or ProfileError."""
    if path is None:
        version = installed()[1]
        if sys.platform != "darwin" or version and not version.startswith("2."):
            raise NeedsImport("On this system or with this LightBurn version, the device is added by hand.")
        path = prefs_path()
    path, backups = Path(path), Path(backups or paths.support() / "backups")
    require_closed()
    before, prefs = _read(path)
    note = backups / "lightburn-device-before.json"
    previous = json.loads(note.read_bytes()) if action == "remove" and note.is_file() else None
    devices, active = _devices(prefs)
    old, had = devices[active]["GUID"], _find(devices) is not None
    edit(prefs, action, previous)
    if prefs == json.loads(before):
        return f"LightBurn already has the device {NAME}."
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    paths.write_private(backups / f"lightburn-prefs-{stamp}.json", before)
    if action == "install" and not had:
        paths.write_private(note, json.dumps(old))
    fresh = path.with_name(".laserbox-" + path.name)
    try:
        paths.write_private(fresh, json.dumps(prefs, ensure_ascii=False, allow_nan=False, indent=4) + "\n")
        require_closed()
        if path.read_bytes() != before:
            raise ProfileError("LightBurn changed its settings at the same moment. Try again.")
        paths.replace(fresh, path)
    finally:
        fresh.unlink(missing_ok=True)
    if action == "remove":
        return f"The device {NAME} was removed from LightBurn."
    return f"The device {NAME} was {'updated in' if had else 'added to'} LightBurn. The old settings are in {backups}."
