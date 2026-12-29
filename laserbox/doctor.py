"""laserbox doctor: finds out why something does not work, and says what to do.

It only looks. Nothing here starts, moves or changes the machine. It sends the machine
the same few questions as the driver, and none at all while a job is active, because one
slow answer could delay a Stop. It does not open LightBurn's port 20005 either: the driver
would take that for LightBurn, and cancels a waiting job when LightBurn goes away.
"""
from __future__ import annotations

import argparse
from collections import Counter
import errno
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
from typing import NamedTuple

from . import __version__, lightburn_profile, live_api, messages, paths, runner, service
from .binding import load_binding
from .connect import device, link
from .grid_camera import GridCamera
from .live_sensors import FAULT_STATES, READY, SENSORS, STATES
from .profiles import PROFILES, firmware_note

DEVICE_NAME = lightburn_profile.NAME
OLDEST = 1798000000          # late December 2026. A clock before this is wrong
AT_REST = ("P_IDLE", "P_FINISH", "P_SLEEP", *FAULT_STATES)
COPYING = ("P_OFFLINE_BEGIN", "P_OFFLINE_READY_WORK", "P_AUTOWORKING")
DAY = 86400
EVENTS_LOST, EVENTS_BACK = "Lost the Laserbox event connection", "is reporting events again"      # live_sensors.py
WAITS = "Not checked. First solve:"
RESTART = "Stop laserbox run and start it again. If it starts at login: laserbox autostart off, then on."
SETUP = "Connect the Laserbox by USB, switch it on and run: laserbox setup"


class Check(NamedTuple):
    id: str
    title: str
    state: str               # "ok", "warn", "fail" or "skip"
    message: str
    fix: str = ""


class Checks(list):
    """The Check objects, and in `facts` what report() needs."""
    facts: dict


# id, title, and the checks that must not have failed for this one to make sense
ORDER = (
    ("python", "Python", ()),
    ("pillow", "Picture library", ()),
    ("folder", "Program folder", ()),
    ("disk", "Free disk space", ()),
    ("clock", "Clock", ()),
    ("driver", "Driver", ()),
    ("version", "Driver version", ("driver",)),
    ("ports", "Ports on this computer", ()),
    ("dashboard", "Dashboard", ()),
    ("autostart", "Start at login", ()),
    ("vendor_app", "Original Laserbox app", ()),
    ("binding", "Your Laserbox is known", ("folder",)),
    ("model", "Model and machine software", ("binding",)),
    ("usb", "USB connection", ()),
    ("network", "Saved network address", ("binding",)),
    ("route", "Way through the network", ("binding",)),
    ("commands", "Laserbox port 8080, commands", ("binding",)),
    ("permission", "macOS Local Network permission", ()),
    ("serial", "The right Laserbox", ("binding", "commands")),
    ("events", "Laserbox port 8081, events", ("commands",)),
    ("camera_port", "Laserbox port 8329, camera", ("commands",)),
    ("state", "Machine state", ("commands",)),
    ("faults", "Machine faults", ("driver", "commands")),
    ("lid", "Lid", ("driver", "commands")),
    ("water", "Cooling water", ("driver", "commands")),
    ("exhaust", "Exhaust fans and purifier", ("driver", "commands")),
    ("air", "Air pump", ("driver", "commands")),
    ("others", "Other programs on the Laserbox", ("driver", "commands")),
    ("thickness", "Material thickness", ("driver",)),
    ("guard", "Copier guard", ()),
    ("camera", "Camera picture", ("binding", "camera_port")),
    ("match", "Camera match", ("binding",)),
    ("lightburn", "LightBurn", ()),
    ("device", "LightBurn device", ("lightburn",)),
    ("log", "Problems in the log", ("folder",)),
)
TITLES = {name: title for name, title, _ in ORDER}


# ---------------------------------------------------------- this computer

def run(*command):
    """The output of a system program, or "" when there is none."""
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=10, errors="replace",
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def programs():
    """Paths of the running programs, as far as the system tells. They never leave this module."""
    if os.name == "nt":
        text = run("powershell", "-NoProfile", "-Command", "Get-Process | ForEach-Object { $_.Path }")
    else:
        text = run("ps", "-axo", "comm=")
    return [line.strip().replace("\\", "/") for line in text.splitlines() if line.strip()]


def is_vendor_app(path):
    """The original app. This program's own command is also called laserbox."""
    if "/Laserbox.app/" in path:
        return True
    return path.lower().endswith("/laserbox.exe") and "/scripts/" not in path.lower()


def log_lines(limit=200_000):
    """[(time or None, text)] from the newest log files, oldest first."""
    found = []
    try:
        files = sorted(paths.logs().glob("*.log"), key=lambda p: p.stat().st_mtime)[-3:]
    except OSError:
        return []
    for path in files:
        try:
            with open(path, "rb") as source:
                source.seek(max(0, path.stat().st_size - limit))
                text = source.read(limit).decode("utf-8", "replace")
        except OSError:
            continue
        at = None                            # a line without a time belongs to the one before
        for line in text.splitlines():
            stamp = re.match(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) ", line)
            if stamp:
                try:
                    at, line = time.mktime(time.strptime(stamp[1], "%Y-%m-%d %H:%M:%S")), line[stamp.end():]
                except (ValueError, OverflowError):
                    pass
            if line.strip():
                found.append((at, line))
    return found


def port_used(port):
    """True when a program listens there. Nothing is sent to it."""
    return not runner.port_free(port)


def health(port):
    """The name an own program gives on GET /health, or None."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request("GET", "/health")
        found = json.loads(connection.getresponse().read(4096))
        return found.get("app") if isinstance(found, dict) else None
    except (OSError, http.client.HTTPException, ValueError):
        return None
    finally:
        connection.close()


def os_error(exc):
    """The number of the system error behind an Offline, or None."""
    while exc is not None:
        if isinstance(exc, OSError) and exc.errno:
            return exc.errno
        exc = exc.__cause__
    return None


# ----------------------------------------------------------------- checks

class Doctor:
    """One method for each check. It returns (state, message) or (state, message, fix)."""

    def __init__(self):
        self.private, self.ports = paths.private(), runner.ports()
        self.answers = {}                    # id -> state
        self.lines = log_lines()
        self.facts = {"log": self.lines}
        self.programs = programs()
        self.binding = load_binding()
        self.way = None                      # (address, own address, "usb" or "network") that answers
        self.machine_state = self.busy = None
        self.failures = []                   # system errors met on the way to the machine
        self.live, self.live_error = None, ""
        try:
            status, found = live_api.LiveClient(self.private, self.ports["api"]).json("GET", "/state")
            if status == 200:
                self.live = found
            else:
                self.live_error = "refused"
        except live_api.LiveDown as exc:
            self.live_error = str(exc)
        if self.live and self.live.get("job"):
            self.busy = "A job is active, so the doctor leaves the machine alone. Try again when it has ended."

    def __call__(self, progress=None):
        found = Checks()
        for name, title, needs in ORDER:
            blocked = next((n for n in needs if self.answers.get(n) in ("fail", "skip")), None)
            if blocked:
                result = "skip", f"Not checked. First solve: {TITLES[blocked]}."
            else:
                try:
                    result = getattr(self, "check_" + name)()
                except Exception as exc:     # one broken check must not hide the others
                    result = ("warn", f"This check did not work ({type(exc).__name__}).",
                              "Mention this when you open an issue.")
            check = Check(name, title, *result)
            self.answers[name] = check.state
            found.append(check)
            if progress:
                progress(check)
        self.facts.update(live=self.live, state=self.machine_state, way=self.way and self.way[2],
                          binding=self.binding)
        found.facts = self.facts
        return found

    # -- this computer

    def check_python(self):
        now = platform.python_version()
        if sys.version_info < (3, 11):
            return "fail", f"Python {now} is too old.", "Install Python 3.11 or newer from python.org and install again."
        return "ok", f"Version {now}."

    def check_pillow(self):
        try:
            import PIL
            from PIL import Image  # noqa: F401
        except ImportError:
            return "fail", "Pillow is missing, so the dashboard cannot show pictures.", "Run the installer again."
        self.facts["pillow"] = PIL.__version__
        return "ok", f"Pillow is there, version {PIL.__version__}."

    def check_folder(self):
        place = paths.support()
        if not place.is_dir():
            return "fail", f"The folder {place} does not exist yet.", "Run: laserbox setup"
        if not os.access(place, os.R_OK | os.W_OK | os.X_OK):
            return "fail", f"This user may not write to {place}.", "Give the folder back to your user, or install again."
        if os.name != "nt":
            loose = [p for p in (self.private, *self.private.glob("*")) if p.exists()
                     and (p.lstat().st_mode & 0o077 or p.lstat().st_uid != os.getuid())]
            if loose:
                return ("warn", f"Other users of this computer may be able to read {len(loose)} private files.",
                        f"Run: chmod -R go-rwx '{self.private}'")
        return "ok", f"The folder is {place}"

    def check_disk(self):
        place = paths.support()
        while not place.exists() and place != place.parent:
            place = place.parent
        free = shutil.disk_usage(place).free // 1_000_000
        if free < 50:
            return "fail", f"Only {free} MB are free.", "Free some space. Jobs and settings cannot be saved."
        if free < 500:
            return "warn", f"Only {free} MB are free.", "Free some space soon."
        return "ok", "Enough."

    def check_clock(self):
        if time.time() < OLDEST:
            return "fail", "The date of this computer is wrong.", "Set the date and time to automatic."
        if (paths.private() / "device.json").exists():
            bound = (paths.private() / "device.json").stat().st_mtime
            if bound > time.time() + DAY:
                return "warn", "The program's files come from the future.", "Check the date of this computer."
        return "ok", "The date looks right."

    def check_driver(self):
        if self.live:
            return "ok", "Running."
        api = self.ports["api"]
        who = health(api)
        if who == "Laserbox Live":
            return ("fail", "A driver runs, but it belongs to another user or another installation.",
                    "Stop it there. Then run: laserbox run")
        if who or port_used(api):
            return "fail", f"Another program uses port {api}.", "Quit that program. Then run: laserbox run"
        return ("fail", "Not running, so LightBurn stays disconnected.",
                "Run: laserbox run. To start it at login: laserbox autostart on")

    def check_version(self):
        started = (runner.running() or {}).get("version", __version__)
        if started != __version__ or self.live.get("version") != live_api.release_version():
            return "warn", f"Version {__version__} is installed, but another one is still running.", RESTART
        return "ok", f"{__version__}, the same as installed."

    def check_ports(self):
        driver, dashboard = self.ports["driver"], self.ports[runner.DASHBOARD]
        if self.live and not port_used(driver):
            return "fail", f"The driver runs, but nothing listens on port {driver}.", RESTART
        taken = [driver] if not self.live and port_used(driver) else []
        if port_used(dashboard) and health(dashboard) != "Laserbox Connect":
            taken.append(dashboard)
        if taken:
            return ("fail", f"Another program or a second driver uses port {taken[0]}.",
                    "Quit it. If you do not know which one it is, restart the computer.")
        return "ok", "Not taken by another program."

    def check_dashboard(self):
        if health(self.ports[runner.DASHBOARD]) == "Laserbox Connect":
            return "ok", f"Running at {runner.dashboard_url()}"
        return ("warn", "Not running. LightBurn works without it, but its camera picture does not.",
                "Run: laserbox run")

    def check_autostart(self):
        if service.enabled():
            return "ok", "On."
        return "warn", "Off. After a restart you have to start the driver yourself.", "Run: laserbox autostart on"

    def check_vendor_app(self):
        if any(map(is_vendor_app, self.programs)):
            return ("warn", "The original Laserbox app is open. Both programs can replace or stop each other's job.",
                    "Quit the original app while you use LightBurn.")
        return "ok", "Not open on this computer."

    # -- the machine this computer belongs to

    def check_binding(self):
        if self.binding is None:
            return "fail", "This computer does not know a Laserbox yet.", SETUP
        points, wanted = self.private / "points.json", self.binding.get("points_sha256")
        if wanted:
            try:
                good = hashlib.sha256(points.read_bytes()).hexdigest() == wanted
            except OSError:
                good = False
            if not good:
                return "fail", "The saved camera grid is missing or damaged.", SETUP
        return "ok", "It was set up on this computer."

    def check_model(self):
        who = self.binding["identity"]
        profile, trust = PROFILES.get(who["variant"]), self.binding.get("trust")
        if profile is None or profile.status == "refused":
            return "fail", "This model is not supported.", "See the README for the models that are."
        if trust == "frame-only":
            return ("warn", f"{who['variant']} was never tried with this driver. Only Frame works, with the laser off.",
                    "Run a frame and watch it. If it was right: laserbox unlock")
        if trust == "unlocked":
            return "warn", f"{who['variant']} was never tried with this driver. You unlocked it.", "Stay at the machine."
        note = firmware_note(who)
        return ("warn", note, "Test on scrap first.") if note else ("ok", f"{who['variant']}, the tested model.")

    # -- the way to it

    def check_usb(self):
        try:
            self.usb_source = device.usb_address()
            return "ok", "The cable is in and the Laserbox gave this computer an address."
        except device.Offline:
            self.usb_source = None
        if link.Finder(self.private).settings()[0]:
            return "ok", "Not connected. The network is used instead."
        return ("warn", "No Laserbox on USB.",
                "Switch the Laserbox on, wait one minute, and use a USB cable that carries data.")

    def check_network(self):
        self.addresses, first = link.Finder(self.private).settings()
        if not self.addresses:
            return "ok", "None saved. Only USB is used."
        return "ok", f"Saved: {', '.join(self.addresses)}.{' It is used before USB.' if first else ''}"

    def check_route(self):
        if not self.addresses or device.simulator() is not None:
            return "skip", "Only USB is used."
        for address in self.addresses:
            source = device.local_address(address)
            if source is None:
                return "warn", "This computer is on no network.", "Connect it to the same network as the Laserbox."
            if ipaddress.ip_address(source) not in ipaddress.ip_network(address + "/24", strict=False):
                return ("warn", f"The way to {address} starts at {source}, which is another network.",
                        "Switch off the VPN, and connect both to the same network. Or use the USB cable.")
        return "ok", "This computer and the Laserbox are on the same network."

    def check_commands(self):
        """Finds the way that answers. The state is read first: during a job nothing else is asked."""
        if self.busy:
            return ("ok", self.busy) if self._live("machine", "online") else (
                "fail", "A job is active, but the Laserbox does not answer the driver.",
                "Go to the machine. The job may still run. Open the lid if anything looks wrong.")
        ways = [(device.DEVICE, self.usb_source, "usb")] if self.usb_source else []
        for address in self.addresses:
            try:
                ways.append((address, link.own_address(address), "network"))
            except device.Offline:
                pass
        if not ways:
            return "fail", "There is no way to the Laserbox: no USB and no network address.", SETUP
        silent = []
        for way in ways:
            try:
                raw = device.request(way[0], 8080, "GET", device.ROUTES["status"][1], source=way[1], timeout=4)
                state = json.loads(raw)["STATUS"]
                if not messages.CODE.fullmatch(state):
                    raise ValueError
                self.way, self.machine_state = way, state
                break
            except (device.Offline, ValueError, KeyError, TypeError) as exc:
                self.failures.append(os_error(exc))
                silent.append(way[2])
        if not self.way:
            return ("fail", self._why(silent), "Switch the Laserbox off and on and wait one minute. Check the cable. "
                    "If its network address changed: laserbox find --scan")
        if self.machine_state not in AT_REST:
            self.busy = "The Laserbox is busy, so the doctor leaves it alone. Try again when it is idle."
        if silent:
            return ("warn", f"It answers, but not by {'USB' if silent[0] == 'usb' else 'every saved address'}.",
                    "Plug the USB cable in again." if silent[0] == "usb" else "Leave USB in for ten minutes. "
                    "The driver then learns the new address.")
        return "ok", f"Answers by {'USB' if self.way[2] == 'usb' else 'network'}."

    def _why(self, tried):
        number = self.failures[-1]
        if number == errno.ECONNREFUSED:
            return "Something is there, but it is not a running Laserbox. The connection was refused."
        if number in (errno.EACCES, errno.EPERM, 10013):
            return "A firewall on this computer blocked the connection."
        return f"No answer by {' or '.join('USB' if t == 'usb' else 'network' for t in dict.fromkeys(tried))}."

    def check_permission(self):
        if sys.platform != "darwin":
            return "skip", "Only macOS has this setting."
        steps = ("Open System Settings, Privacy & Security, Local Network. Switch on Terminal, Python and everything "
                 "named Laserbox. Then restart the driver.")
        if errno.EHOSTUNREACH in self.failures:
            return ("fail", "macOS says: No route to host. If other devices on the network answer, the permission is "
                    "missing.", steps)
        told = str(self._live("machine", "message") or "")
        if self.way and self.live and self._live("machine", "online") is False and "No route to host" in told:
            return "fail", "The Laserbox answers here, but macOS does not let the driver reach it.", steps
        if self.way or self.busy:
            return "ok", "Not blocked."
        return "skip", "Cannot be told while the Laserbox does not answer."

    def check_serial(self):
        if self.busy:
            return "skip", self.busy
        try:
            found = device.identity(device.request(self.way[0], 8080, "GET", device.ROUTES["version"][1],
                                                   source=self.way[1], timeout=4))
        except device.WrongMachine:
            return "fail", "This model is not supported.", "See the README for the models that are."
        except device.Offline:
            return "warn", "The Laserbox did not say who it is.", "Run laserbox doctor again."
        why = device.difference(found, self.binding["identity"])
        if why and found["serial_sha256"] != self.binding["identity"]["serial_sha256"]:
            return "fail", why, "Connect the right one. To change to this one: laserbox setup --replace"
        if why:
            return "fail", why, "Run: laserbox setup"
        return "ok", "It is the one that was set up."

    def _open(self, port):
        """Connect and close again. Nothing is sent: the machine beeps at any byte on port 8081."""
        try:
            device.connect(self.way[0], port, self.way[1], 3).close()
            return True
        except OSError as exc:
            self.failures.append(exc.errno)
            return False

    def check_events(self):
        if self.busy:
            return "skip", self.busy
        if self._open(8081):
            return "ok", "Open."
        return ("fail", "Closed. The driver would not learn when the lid opens.",
                "Switch the Laserbox off and on. Allow this program in the firewall.")

    def check_camera_port(self):
        if self.busy:
            return "skip", self.busy
        if self._open(8329):
            return "ok", "Open."
        return "warn", "Closed. There will be no picture. Jobs work without it.", "Switch the Laserbox off and on."

    # -- what the machine says

    def _live(self, part, name):
        """One value from the driver, or None."""
        found = (self.live or {}).get(part)
        return found.get(name) if isinstance(found, dict) else None

    def _sensor(self, name):
        """The reading of a sensor, or None when unknown or old."""
        found = self._live("sensors", name)
        return found.get("value") if isinstance(found, dict) and found.get("stale") is False else None

    def check_state(self):
        state = self.machine_state or self._live("machine", "state")
        self.machine_state = state
        if state == "P_SLEEP":
            return "warn", "Asleep. No job can start.", "Open and close the lid."
        if state in FAULT_STATES:
            return "fail", f"The Laserbox reports a fault ({state}).", "Look at it. Then switch it off, wait, and on."
        if state in COPYING:
            return ("fail", "The Laserbox runs its own copy job.",
                    "Open the lid now. Never press the button when no job is waiting.")
        if state == READY:
            return "ok", "A job waits for the button."
        return "ok", STATES.get(state, f"It reports {state}.")

    def check_faults(self):
        found = [f["text"] for f in self.live.get("faults") or () if isinstance(f, dict) and f.get("text")]
        if found:
            return "fail", found[0], "Look at the machine. Most faults end only when it is switched off and on."
        return "ok", "None reported."

    def check_lid(self):
        lid = self._sensor("lid")
        if lid == "closed":
            return "ok", "Closed."
        if lid == "open":
            return "warn", "Open. No job can start.", "Close it."
        return ("warn", "Unknown. The Laserbox reports the lid only when it moves.",
                "Open and close the lid once while the driver runs.")

    def _reading(self, part, good, bad, fix):
        state, text = self._live(part, "state"), str(self._live(part, "text") or "Unknown.")
        if state in good:
            return "ok", text
        if state in bad:
            return "fail", text, fix
        return "warn", text, "Wait two minutes while the Laserbox is idle. Then run laserbox doctor again."

    def check_water(self):
        return self._reading("cooling", ("running",), ("failed", "problem"),
                             "Do not start a job. Check the water level, the hoses and the temperature.")

    def check_exhaust(self):
        found = self._reading("exhaust", ("no_problem", "idle", "checking"), ("failed", "not_connected", "low"),
                              "Check the fan, the hose, the filter and the purifier's plug.")
        return found if found[0] != "ok" else (*found, "Check by hand that air leaves the hose. "
                                               "The machine cannot measure that.")

    def check_air(self):
        if self._sensor("air_pump") == "fault":
            return "fail", "The Laserbox reports that the air pump is not working.", "Check the pump and its hose."
        return "ok", "No problem reported."

    def check_others(self):
        if self._sensor("other_programs"):
            return ("warn", "Another program is connected to the Laserbox. It can replace or stop your job.",
                    "Quit the original app and any driver on other computers.")
        return "ok", "None seen."

    def check_thickness(self):
        mm = self._live("thickness", "mm")
        if mm is None:
            return ("warn", "Not set. The driver refuses jobs until it is.",
                    "Type $T=3 in LightBurn's Console for 3 mm, or set it on the dashboard.")
        return "ok", f"{mm:g} mm. Set it again whenever the material changes."

    def check_guard(self):
        care = "Do not press the button when no job is waiting. The Laserbox would copy and burn the lines it sees."
        if not self.live:
            return "warn", "Off, because the driver does not run.", care
        if self._live("machine", "online") is not True:
            return "warn", "It cannot work, because the driver does not reach the Laserbox.", care
        heard = next((text for _, text in reversed(self.lines) if EVENTS_LOST in text or EVENTS_BACK in text), "")
        if self.answers.get("events") == "fail" or EVENTS_LOST in heard:
            return "warn", "It cannot work, because the driver does not hear the Laserbox's events.", care
        return "ok", "The driver runs and reaches the Laserbox, so it can stop an accidental copy job."

    def check_camera(self):
        if self.busy:
            return "skip", self.busy
        if self.machine_state != "P_IDLE":
            return "skip", "The camera is only read while the Laserbox is awake and idle."
        if not self.binding.get("points_sha256"):
            return ("warn", "This Laserbox has no usable camera grid. Jobs work, but the camera cannot be used.",
                    "Run laserbox setup again to read it once more.")
        try:
            grid = GridCamera.from_dict(json.loads((self.private / "points.json").read_bytes()))
        except (OSError, ValueError, TypeError):
            return "warn", "The saved camera grid cannot be read.", "Run: laserbox setup"
        try:
            size = device.jpeg_size(device.request(self.way[0], 8329, "GET", device.ROUTES["camera"][1],
                                                   source=self.way[1], timeout=6, limit=12 * 1024 * 1024).rstrip(b"\0"))
        except device.Offline:
            return "warn", "No usable picture arrived.", "Switch the Laserbox off and on. Jobs work without the camera."
        if size != tuple(grid.image_size):
            return ("warn", f"The picture is {size[0]} x {size[1]}, but the camera grid is for another size.",
                    "Run: laserbox setup")
        return "ok", "The picture arrives and fits the saved grid."

    def check_match(self):
        from .shop.align import BeamMap
        try:
            grid = GridCamera.from_dict(json.loads((self.private / "points.json").read_bytes())).grid_id
        except (OSError, ValueError, TypeError):
            return "skip", "There is no camera grid."
        beam = BeamMap.open(paths.support() / "shop/beam.json", grid)
        if not beam.calibrated:
            return ("warn", "The picture was never matched to the laser. It can be several mm off.",
                    "On the dashboard open Shop, Camera matching. It burns small crosses on a sheet.")
        return "ok", "Done."

    # -- LightBurn and the log

    def check_lightburn(self):
        there, version = lightburn_profile.installed()
        self.facts["lightburn"] = version
        if (self.live or {}).get("lightburn_connected"):
            return "ok", "Open and connected to the driver."
        runs = lightburn_profile.running()
        if runs and self.live:
            return ("warn", "Open, but not connected to the driver.",
                    f"Choose {DEVICE_NAME} in LightBurn's Laser window. If it is chosen, right-click Devices to connect "
                    "again.")
        if runs or there:
            return "ok", "Open." if runs else "Installed, not open."
        return "warn", "Not found in the usual places.", "Install LightBurn, or ignore this if it is somewhere else."

    def check_device(self):
        there = lightburn_profile.state()
        if there == "installed":
            return "ok", f"LightBurn has it. Choose {DEVICE_NAME} before you press Start."
        if there == "absent":
            return ("fail", "LightBurn does not have the device for this driver.",
                    "Quit LightBurn and run: laserbox lightburn install")
        return ("warn", "LightBurn's settings could not be checked.",
                f"Look in LightBurn for the device {DEVICE_NAME}. If it is missing: laserbox lightburn install")

    def check_log(self):
        if not self.lines:
            return "ok", "There is no log yet."
        now, found = time.time(), Counter()
        for at, text in self.lines:
            meaning = messages.explain(text) if at is None or now - at < DAY else None
            if meaning:
                found[meaning] += 1
        if not found:
            return "ok", "None in the last 24 hours."
        (text, step), times = found.most_common(1)[0]
        more = f" There are {len(found) - 1} other kinds." if len(found) > 1 else ""
        return "warn", f"{text} Seen {times} times in 24 hours.{more}", step


def run_checks(progress=None) -> Checks:
    """All checks, in order. `progress` is called with each Check as it is done."""
    return Doctor()(progress)


# ----------------------------------------------------------------- output

WORDS = {"ok": "OK", "warn": "CHECK", "fail": "PROBLEM", "skip": "SKIPPED"}


def line(check):
    """One check for the screen. A second line says what to do."""
    text = f"{WORDS[check.state]:<8} {check.title}: {check.message}"
    return text + (f"\n{'':8} -> {check.fix}" if check.fix else "")


def summary(checks):
    count = Counter(check.state for check in checks)
    if not count["fail"] and not count["warn"]:
        text = "Everything the doctor can see is in order."
    else:
        text = f"Problems: {count['fail']}. To check: {count['warn']}. In order: {count['ok']}."
        first = next((c for c in checks if c.state == "fail"), None)
        if first:
            text += f" Begin with: {first.title}."
    return text + (f" Not checked: {count['skip']}." if count["skip"] else "")


def exit_code(checks):
    return int(any(check.state == "fail" for check in checks))


def as_json(checks):
    """For other programs on this computer. Not for posting: messages can hold addresses and folders."""
    return json.dumps({"ok": not exit_code(checks), "checks": [check._asdict() for check in checks]}, indent=1)


# ----------------------------------------------------------------- report

# Sensors that may appear in a report, with the only words they may show. Numbers are always allowed.
SENSOR_WORDS = ("open", "closed", "normal", "homing", "on", "off", "ok", "fault", "airflow_low", "not_connected")
BOARDS = ("master_h3_img", "master_h3_laserservice", "motion_st407_app", "motion_gd407_app", "rgb_gd330_app",
          "device_st103_app")
SHOWN_LINES = 80
INTRO = """Laserbox doctor report

This file is made to be posted in public. It holds versions, check results and known messages only.
Serial numbers, addresses, names, folders, keys, the PIN, job names, jobs and pictures are never put
into it. Text that this program does not know is replaced by its length."""


def _version(text):
    """A plain version number such as 14.6.1, or a remark."""
    found = re.match(r"\d{1,4}(\.\d{1,5}){0,3}", str(text or ""))
    return found[0] if found else "unknown"


def _release(text):
    return text if isinstance(text, str) and re.fullmatch(r"dev|(release-)?[0-9a-f]{12}|v?\d{1,3}(\.\d{1,3}){1,2}"
                                                          r"((a|b|rc|\.dev)\d{1,3})?", text) else "unknown"


def _number(value, low, high):
    return value if type(value) in (int, float) and low <= value <= high else None


def _report_facts(facts):
    """(name, value) pairs. Every value is a number, a word from a list or has a fixed shape."""
    live = facts.get("live") or {}
    who = (facts.get("binding") or {}).get("identity") or {}
    variant, versions = who.get("variant"), who.get("versions")
    versions = versions if isinstance(versions, dict) else {}
    yield "Program", _release(live_api.release_version())
    yield "Running driver", _release(live.get("version")) if live else "not running"
    yield "Python", _version(platform.python_version())
    yield "Pillow", _version(facts.get("pillow")) if facts.get("pillow") else "missing"
    system = {"darwin": "macOS", "win32": "Windows", "linux": "Linux"}.get(sys.platform, "another system")
    yield "System", f"{system} {_version(platform.mac_ver()[0] if system == 'macOS' else platform.release())}"
    machine = platform.machine().lower()
    yield "Processor", machine if machine in ("arm64", "aarch64", "x86_64", "amd64") else "another one"
    yield "LightBurn", _version(facts.get("lightburn"))
    if not who:
        yield "Laserbox", "none set up"
    else:
        yield "Laserbox", variant if isinstance(variant, str) and messages.VARIANT.fullmatch(variant) else "unknown model"
        trust = (facts.get("binding") or {}).get("trust")
        yield "Model status", trust if trust in ("tested", "frame-only", "unlocked") else "unknown"
        for board in BOARDS:
            if versions.get(board):
                yield board, messages.firmware(versions[board]) or "unusual version"
    yield "Connection", {"usb": "USB", "network": "private network"}.get(facts.get("way"), "none")
    state = facts.get("state")
    yield "Machine state", state if isinstance(state, str) and messages.CODE.fullmatch(state) else "unknown"
    thickness = live.get("thickness") if isinstance(live.get("thickness"), dict) else {}
    if live:
        yield "Material thickness set", "yes" if _number(thickness.get("mm"), 0, 21) is not None else "no"
        yield "LightBurn connected", "yes" if live.get("lightburn_connected") is True else "no"
        job = live.get("job") if isinstance(live.get("job"), dict) else {}
        yield "Job", job.get("phase") if job.get("phase") in live_api.PHASES else "none"
        last = live.get("last_job") if isinstance(live.get("last_job"), dict) else {}
        yield "Last job", last.get("outcome") if last.get("outcome") in live_api.OUTCOMES else "none"
    readings = live.get("sensors") if isinstance(live.get("sensors"), dict) else {}
    for name in SENSORS:
        reading = readings.get(name) if isinstance(readings.get(name), dict) else {}
        value = reading.get("value")
        if value is None or name == "state":
            continue
        shown = value if value in SENSOR_WORDS else _number(value, -100, 1_000_000)
        yield name, "not shown" if shown is None else f"{shown}{' (old)' if reading.get('stale') is not False else ''}"


def report_text(checks):
    out = [INTRO, "", "== Versions and state"]
    out += [f"{name}: {value}" for name, value in _report_facts(checks.facts)]
    out += ["", "== Checks", summary(checks)]
    for check in checks:
        out.append(f"{WORDS[check.state]:<8} {TITLES[check.id]}: {messages.public(check.message)}")
    lines = checks.facts["log"]
    known = Counter(meaning[0] for _, text in lines if (meaning := messages.explain(text)))
    out += ["", f"== Log, {len(lines)} lines read"]
    out += [f"{times} x {meaning}" for meaning, times in known.most_common()]
    out += ["", f"== Last {min(SHOWN_LINES, len(lines))} log lines"]
    for at, text in lines[-SHOWN_LINES:]:
        out.append(f"{time.strftime('%H:%M:%S', time.localtime(at)) if at else '--:--:--'} {messages.public(text)}")
    return "\n".join(out) + "\n"


def report(path, checks=None) -> Path:
    """Write a text file that is safe to post in a public issue. Returns its path."""
    path = Path(path).expanduser()
    if path.is_dir():
        path /= "laserbox-report.txt"
    path.write_text(report_text(run_checks() if checks is None else checks), "utf-8")
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(prog="laserbox doctor", description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="for other programs. Not for posting in public")
    parser.add_argument("--report", metavar="FILE", help="also write a report that is safe to post in public")
    args = parser.parse_args(argv)
    # A check that waits for another one has nothing new to say. The summary counts it.
    checks = run_checks(None if args.json else lambda check: check.message.startswith(WAITS) or print(
        line(check), flush=True))
    print(as_json(checks) if args.json else "\n" + summary(checks))
    if args.report:
        try:
            written = report(args.report, checks)
        except OSError as exc:
            print(f"The report could not be written: {exc.strerror}.", file=sys.stderr)
            return 1
        print(f"Report written: {written}", file=sys.stderr)
    return exit_code(checks)


if __name__ == "__main__":
    raise SystemExit(main())
