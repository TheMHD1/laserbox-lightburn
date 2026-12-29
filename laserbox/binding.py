"""Which Laserbox belongs to this computer, and how far it is trusted.

Everything here only reads from the machine. It keeps two private files:

    private/device.json   fingerprint of the serial number, software versions and "trust"
    private/points.json   the camera grid measured in the factory for this one machine

"trust" is "tested" for the model that was tried, and "frame-only" for the others: the
driver then takes only jobs in which every power is 0. It becomes "unlocked" when the
owner has run a frame, looked at the result and confirmed it with `laserbox unlock`.
"""
from __future__ import annotations

from hashlib import sha256
import json
import shutil
import time

from . import paths
from .connect.device import (DEVICE, ROUTES, Offline, difference, identity, request, usb_address, _object)
from .connect.link import FILE, Finder, own_address, usable
from .camera import CameraError
from .grid_camera import GridCamera
from .profiles import firmware_note, profile_for

NAMES = ("device.json", "points.json", FILE)


class BindError(RuntimeError):
    """Nothing was changed. The text says why and what to do."""


def profile_of(who):
    """The profile for an identity()."""
    return profile_for({"machine_type": who.get("family") or "MLP", "sub_version": who.get("variant")})


def trust_of(who, saved):
    """"tested", "unlocked" or "frame-only" for the machine that just answered.

    `saved` is the content of device.json or None. Only the owner's own confirmation for
    this very machine and software counts. Anything unclear is "frame-only".
    """
    if profile_of(who).status == "tested":
        return "tested"
    if (isinstance(saved, dict) and saved.get("trust") == "unlocked" and isinstance(saved.get("identity"), dict)
            and difference(who, saved["identity"]) is None):
        return "unlocked"
    return "frame-only"


def load_binding(folder=None):
    """The content of device.json as a dict, or None when no Laserbox was set up."""
    try:
        found = json.loads(((folder or paths.private()) / "device.json").read_bytes())
        found["identity"]["serial_sha256"], found["identity"]["variant"]
        return found
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _save(folder, saved):
    paths.write_private(folder / "device.json", json.dumps(saved, indent=1))


def _changed(folder, change):
    """Change device.json. Two programs can do this: the driver and the command line."""
    with paths.file_lock(folder / ".device.lock"):
        saved = load_binding(folder)
        if saved is None:
            raise BindError("This computer does not know a Laserbox yet. Run: laserbox setup")
        change(saved)
        _save(folder, saved)
        return saved


def _read_grid(host, source):
    """(bytes, None) or (None, why not)."""
    port, route = ROUTES["points"]
    try:
        raw = request(host, port, "GET", route, source=source, limit=128 * 1024)
        GridCamera.from_dict(_object(raw))
        return raw, None
    except Offline as exc:
        return None, f"The camera grid could not be read. {exc}"
    except (CameraError, ValueError, TypeError) as exc:
        return None, f"The camera grid is not one this program understands ({exc})."


def bind(found, replace=False, allow_untested=False):
    """Make the machine `found` (from discover) the one this computer works with.

    Returns the new content of device.json. Its "notes" is a list of sentences for the
    owner. Raises BindError when that is not allowed and Offline when it does not answer.
    """
    folder = paths.private()
    source = usb_address() if found.via == "usb" else own_address(found.host)
    who = identity(request(found.host, 8080, "GET", ROUTES["version"][1], source=source))
    if who["serial_sha256"] != found.serial_hash:
        raise BindError("Another machine answers now than a moment ago. Try again.")
    profile, old = profile_of(who), load_binding(folder)
    if profile.status != "tested" and not allow_untested:
        raise BindError(f"{profile.name} was never tried with this driver. {profile.reason} "
                        "To try it at your own risk: laserbox setup --try-untested-model")
    another = old is not None and old["identity"]["serial_sha256"] != who["serial_sha256"]
    if another and not replace:
        raise BindError("This computer is set up for another Laserbox. To change to this one: laserbox setup --replace")
    raw, note = _read_grid(found.host, source)
    if raw is None and old is not None and not another and old.get("points_sha256"):
        raise Offline(f"{note} The one saved before was kept. Try again.")
    saved = {"identity": who, "points_sha256": sha256(raw).hexdigest() if raw else None, "points_note": note,
             "trust": trust_of(who, old), "bound_unix": int(time.time())}
    if old is not None and not another and difference(who, old["identity"]) is None and "frame_unix" in old:
        saved["frame_unix"] = old["frame_unix"]
    with paths.file_lock(folder / ".device.lock"):
        if another:
            backup = paths.private_folder(folder / time.strftime("before-%Y%m%d-%H%M%S"))
            for name in NAMES:
                if (folder / name).is_file():
                    shutil.copy2(folder / name, backup / name)
            (folder / FILE).unlink(missing_ok=True)      # addresses of the other machine
        if raw:
            paths.write_private(folder / "points.json", raw)
        else:
            (folder / "points.json").unlink(missing_ok=True)
        _save(folder, saved)                 # last, so that a half-done run is seen as none
    remember(found)
    notes = [note] if note else []
    if saved["trust"] == "frame-only":
        notes.append("Only Frame works for now, with the laser off. When a frame was right: laserbox unlock")
    if text := firmware_note(who):
        notes.append(text)
    return {**saved, "notes": notes}


def remember(found):
    """Keep the network address of our own machine, also after it changed. True if that was new."""
    saved = load_binding()
    if (found.via != "network" or not usable(found.host) or saved is None
            or saved["identity"]["serial_sha256"] != found.serial_hash):
        return False
    finder = Finder(paths.private())
    return finder.save(([found.host] + [a for a in finder.settings()[0] if a != found.host])[:4])


def frame_done(folder=None):
    """Called by the driver when a job without laser has ended on a model that was never tried."""
    return _changed(folder or paths.private(), lambda saved: saved.update(frame_unix=int(time.time())))


def unlock():
    """Allow jobs with the laser on a model that was never tried. Ask the owner first.

    Returns the content of device.json. Raises BindError before a frame was run.
    """
    def change(saved):
        if profile_of(saved["identity"]).status == "tested":
            return
        if not saved.get("frame_unix"):
            raise BindError("Run a frame first: press Frame in LightBurn, then the button on the Laserbox, and watch "
                            "whether the head follows the outline of your drawing.")
        saved.update(trust="unlocked", unlocked_unix=int(time.time()))
    return _changed(paths.private(), change)
