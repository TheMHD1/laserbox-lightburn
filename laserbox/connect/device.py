"""Reading from one Laserbox, over USB or the network. The only place that opens connections.

Every connection leaves from a chosen address of this computer and must end at the
expected address. There are no proxies, no redirects, a size limit and a time limit
for the whole answer. Works the same on macOS, Windows and Linux.
"""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import socket
import socketserver
import threading
import time

from ..grid_camera import GridCamera
from ..profiles import profile_for
from ..status_ws import STATE_MAP

DEVICE = "201.234.3.1"                  # the Laserbox on its own USB network, the same on every machine
USB_NET = ipaddress.ip_network("201.234.3.0/24")
PORTS = (8080, 8081, 8329)              # commands, events, camera
ROUTES = {
    "version": (8080, "/system?action=version_v2"),
    "status": (8080, "/cnc/status"),
    "progress": (8080, "/cnc/data?query=progress"),
    "head": (8080, "/peripherystatus?action=laserhead"),
    "tube": (8080, "/peripherystatus?action=laserworktime"),
    # Not systemworktime: every read makes the machine rewrite /config/systemworktime.
    "drawer": (8080, "/getdrawercheck"),
    "filter": (8080, "/getfiltercheck"),
    "purifier": (8080, "/getpurifiercheck"),
    "run_on": (8080, "/getpurifiercontinue"),
    "points": (8080, "/file?action=download&filename=points.json"),
    "camera": (8329, "/snap?stream=0"),
    **{"backup/" + name: (8080, "/file?action=download&filename=" + name)
       for name in ("laser_calibration.txt", "global_calib.json", "otherSetting.json", "cam_calibration.zip")},
}


class Offline(RuntimeError):
    pass


class WrongMachine(Offline):
    """Something answered, but it is not the Laserbox this computer belongs to."""


class Refused(Offline):
    """The Laserbox answered, and said no."""


# ------------------------------------------------------------- connections

def simulator():
    """The first port of a simulated Laserbox (laserbox.fake), or None.

    With LASERBOX_SIMULATOR=20100 every connection of this program goes to ports
    20100 to 20102 on this computer, whatever address was asked for.
    """
    text = os.environ.get("LASERBOX_SIMULATOR", "")
    return int(text) if re.fullmatch("[0-9]{4,5}", text) and 1024 <= int(text) <= 65533 else None


def reach(host, port):
    base = simulator()
    return (host, port) if base is None or port not in PORTS else ("127.0.0.1", base + PORTS.index(port))


def local_address(target):
    """The address of this computer that leads to `target`, or None. Sends nothing."""
    if simulator() is not None:
        return "127.0.0.1"
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect((target, 9))      # only looks up the way. A datagram socket has no handshake
            return probe.getsockname()[0]
    except OSError:
        return None


def usb_address(local=local_address):
    """This computer's address on the Laserbox's USB network. Raises Offline."""
    if simulator() is not None:
        return "127.0.0.1"
    found = local(DEVICE)
    if not found or ipaddress.ip_address(found) not in USB_NET:
        raise Offline("No Laserbox on USB. Check its power and the cable.")
    return found


def connect(host, port, source=None, timeout=4.0):
    """An open socket to exactly this address."""
    host, port = reach(host, port)
    link = socket.create_connection((host, port), timeout, (source, 0) if source else None)
    try:
        if link.getpeername()[0] != host or source and link.getsockname()[0] != source:
            raise OSError("unexpected address")
        link.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return link
    except BaseException:
        link.close()
        raise


class _Http(http.client.HTTPConnection):
    source = None

    def connect(self):
        self.sock = connect(self.host, self.port, self.source, self.timeout)


def open_http(host, port, source=None, timeout=5.0):
    link = _Http(host, port, timeout=timeout)
    link.source = source
    return link


def request(host, port, method, path, body=None, *, source=None, timeout=5.0, limit=65536):
    """The body of a complete 200 answer. Raises Offline for anything else.

    `timeout` covers the whole exchange, so an answer that trickles in cannot hold up
    a Stop. An upload gets it for each piece it sends, and again for the answer.
    """
    link = open_http(host, port, source, timeout)
    until = time.monotonic() + timeout
    try:
        link.request(method, path, body, {} if body is None else {"Content-Type": "application/octet-stream"})
        if body is not None:
            until = time.monotonic() + timeout
        channel = link.sock                  # the connection object may let go of it below
        reply = link.getresponse()
        data = b""
        while len(data) <= limit and reply.length != 0 and not reply.isclosed():
            left = until - time.monotonic()
            if left <= 0:
                raise TimeoutError("the answer took too long")
            channel.settimeout(left)
            piece = reply.read1(65536)
            if not piece:
                break
            data += piece
        if reply.length and len(data) <= limit:
            raise OSError("the answer was cut off")
    except (OSError, http.client.HTTPException) as exc:
        raise Offline(f"No answer from the Laserbox ({(str(exc) or type(exc).__name__)[:120]}).") from exc
    finally:
        link.close()
    if reply.status != 200:
        raise Refused(f"The Laserbox answered HTTP {reply.status}.")
    if len(data) > limit:
        raise Offline("The answer of the Laserbox is too large.")
    return data


class OwnPort:
    """For servers: one program per port.

    On Windows SO_REUSEADDR would let a second program share a port that is in use, so
    it is asked for exclusively there. The name lookup of http.server is left out, since
    it can take many seconds on some computers.
    """
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class Transport:
    """Reads the fixed ROUTES over USB, or with a link.Finder also over the network."""

    def __init__(self, find=None, local=local_address):
        self.find, self.local = find, local

    def way(self):
        """(address of the Laserbox, own address, name of the connection)"""
        if self.find:
            link = self.find()
            return link.device, link.host, link.interface if link.usb else f"{link.interface}@{link.device}"
        return DEVICE, usb_address(self.local), "usb"

    def interface(self):
        return self.way()[2]

    def read(self, key, interface):
        port, route = ROUTES[key]
        device, host, name = self.way()
        if name != interface:
            raise Offline("The connection to the Laserbox changed during a request.")
        data = request(device, port, "GET", route, source=host, timeout=3.5,
                       limit=12 * 1024 * 1024 if key in ("camera", "backup/cam_calibration.zip") else 128 * 1024)
        if not data:
            raise Offline("The Laserbox sent an empty answer.")
        return data


# ----------------------------------------------------------------- answers

def _object(data):
    def unique(pairs):
        d = dict(pairs)
        if len(d) != len(pairs):
            raise Offline("Duplicate telemetry fields.")
        return d
    try:
        value = json.loads(data, object_pairs_hook=unique)
    except (ValueError, UnicodeError) as exc:
        raise Offline("Invalid machine response.") from exc
    if not isinstance(value, dict):
        raise Offline("Expected machine data.")
    return value


def _number(value):
    if type(value) not in (int, float, str):
        return None
    try:
        n = float(value)
    except (ValueError, OverflowError):
        return None
    return n if math.isfinite(n) else None


def identity(raw):
    """Who answered: fingerprint of the serial number, variant and versions. Raises Offline
    for every machine this driver does not know (see profiles.py)."""
    obj = _object(raw)
    profile = profile_for(obj)
    if profile.status == "refused":
        raise WrongMachine(f"This machine is not supported ({profile.variant}). {profile.reason}")
    return {"serial_sha256": hashlib.sha256(obj["machine_type"].encode()).hexdigest(), "family": obj["machine_type"][:3],
            "variant": obj["sub_version"], "package": obj.get("package_version"), "versions": obj.get("version")}


def difference(found, bound):
    """Why `found` is not the machine that was set up, as a sentence, or None. Both are from identity().

    The versions of the small boards are left out: a board that is off or slow may report none.
    """
    def main(item):
        versions = item.get("versions") if isinstance(item.get("versions"), dict) else {}
        return [versions.get(k) for k in ("master_h3_laserservice", "motion_st407_app", "motion_gd407_app")]
    if found["serial_sha256"] != bound.get("serial_sha256"):
        return "This is another Laserbox than the one this computer was set up for."
    if found["variant"] != bound.get("variant") or main(found) != main(bound):
        return "The software of this Laserbox changed since it was set up. Run: laserbox setup"
    return None


def jpeg_size(data):
    if not (data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9")):
        raise Offline("Incomplete camera frame.")
    i = 2
    while i + 4 < len(data) and data[i] == 255:
        marker = data[i+1]
        size = int.from_bytes(data[i+2:i+4], "big")
        if size < 2 or i + 2 + size > len(data):
            break
        if marker in (0xc0, 0xc1, 0xc2) and size >= 8:
            return (int.from_bytes(data[i+7:i+9], "big"), int.from_bytes(data[i+5:i+7], "big"))
        if marker == 0xda:
            break
        i += 2 + size
    raise Offline("Camera did not report a usable JPEG resolution.")


class Device:
    """Share one short status lease and one in-memory camera frame between clients."""

    def __init__(self, pin, grid, transport=None, clock=time.monotonic):
        self.pin = pin
        self.grid = grid
        self.transport = transport or Transport()
        self.clock = clock
        self.lock = threading.RLock()
        self._reset()
        self.last_error = None
        self.retry_at = 0.0

    @classmethod
    def load(cls, folder: Path, **kwargs):
        """From the files of binding.bind(). A machine without a readable camera grid has no grid."""
        pin = _object((folder / "device.json").read_bytes())
        if pin.get("points_sha256") is None:
            return cls(pin, None, **kwargs)
        raw = (folder / "points.json").read_bytes()
        if hashlib.sha256(raw).hexdigest() != pin["points_sha256"]:
            raise Offline("The saved camera grid has changed. Run: laserbox setup")
        return cls(pin, GridCamera.from_dict(_object(raw)), **kwargs)

    def no_camera(self):
        """Why there is no usable camera picture of the bed, or None."""
        if self.grid is None:
            return "This Laserbox has no usable camera grid, so its camera cannot be used here. " + str(
                self.pin.get("points_note") or "")
        return None

    def _reset(self):
        self.meta, self.cached, self.frame = None, None, None
        self.checked_at = self.sampled_at = self.frame_at = float("-inf")

    def _failed(self, exc):
        self._reset()
        self.last_error = str(exc)
        self.retry_at = self.clock() + 2

    def _ensure(self, now):
        if self.last_error and now < self.retry_at:
            raise Offline(self.last_error)
        if self.meta and 0 <= now - self.checked_at < 45:
            return self.meta["interface"]
        interface = self.transport.interface()
        read = lambda name: self.transport.read(name, interface)
        device = identity(read("version"))
        why = difference(device, self.pin["identity"])
        if why:
            raise WrongMachine(why)
        if self.grid is not None and hashlib.sha256(read("points")).hexdigest() != self.pin["points_sha256"]:
            raise Offline("The camera grid in the Laserbox changed since setup. Run: laserbox setup")
        checks = {}
        for key in ("drawer", "purifier", "filter"):
            val = _object(read(key)).get("result")
            checks[key] = val if val in ("enable", "disable") else "unknown"
        head = read("head").strip()
        try:
            duration = _object(read("run_on")).get("result")
        except Offline:
            duration = None
        seconds = (int(duration) if type(duration) is str and re.fullmatch(r"[0-9]{1,3}",duration)
                   and 5 <= int(duration) <= 120 else None)
        value = read("tube").strip()
        hours = round(int(value)/3600, 1) if value.isdigit() and len(value) <= 12 else None
        self.meta = {"hours": {"tube": hours}, "variant": device["variant"], "package": device["package"],
                     "versions": device["versions"], "interface": interface, "checks": checks,
                     "head": {b"normal":"normal",b"homing":"homing"}.get(head,"unknown"),
                     "run_on_seconds":seconds, "grid": self.grid.grid_id if self.grid else None}
        self.checked_at = self.clock()
        self.last_error = None
        return interface

    def status(self, force=False):
        with self.lock:
            now = self.clock()
            if not force and self.cached and 0 <= now - self.sampled_at < 1.5:
                return self.cached.copy()
            try:
                interface = self._ensure(now)
                sample = _object(self.transport.read("status", interface))
                state = sample.get("STATUS")
                if not isinstance(state, str) or not re.fullmatch("P_[A-Z_0-9]{1,45}", state):
                    raise Offline("Unknown machine status.")
                progress = None
                if state in {"P_WORKING", "P_AUTOWORKING", "P_HUNG"}:
                    value = _number(_object(self.transport.read("progress", interface)).get("progress"))
                    if value is not None and 0 <= value <= 1:
                        progress = round(100 * value, 2)
                self.sampled_at = self.clock()
                if state != "P_IDLE":
                    self.frame = None
                    self.frame_at = float("-inf")
                self.cached = {**self.meta, "online": True, "state": state, "grbl": STATE_MAP.get(state, "Alarm"),
                               "cpu": _number(sample.get("CPU_TEMP")), "water": _number(sample.get("WATER_TEMP")),
                               "progress": progress, "sampled_unix": time.time()}
                return self.cached.copy()
            except Offline as exc:
                if self.meta is not None or self.clock() >= self.retry_at:
                    self._failed(exc)
                return {"online": False, "state": "OFFLINE", "grbl": "Alarm", "message": str(exc)}

    def invalidate_frame(self):
        with self.lock:
            self.frame = None
            self.frame_at = float("-inf")

    def image(self):
        if self.grid is None:
            raise Offline(self.no_camera())
        with self.lock:
            state = self.status()
            if not state["online"]:
                raise Offline(state["message"])
            if state["state"] != "P_IDLE":
                raise Offline("Camera paused while the machine is asleep, busy or faulted.")
            now = self.clock()
            if self.frame is not None and 0 <= now - self.frame_at < 0.46:
                return self.frame
            self.frame = None
            raw = self.transport.read("camera", self.meta["interface"]).rstrip(b"\0")
            if jpeg_size(raw) != self.grid.image_size:
                raise Offline("Frame and calibration dimensions differ.")
            self.frame_at, self.frame = self.clock(), raw
            return raw
