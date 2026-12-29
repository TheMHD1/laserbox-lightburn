"""Optional receive-only events from the machine's status WebSocket.

Keep this separate from the HTTP lease. A heartbeat establishes transport
activity only.
"""
from __future__ import annotations

from collections import deque
import re
import threading
import time

from .device import Offline
from ..live_sensors import Frames, StreamError, open_stream
from ..status_ws import parse_status_frame

MAX_AGE = 4.0
PORT = 8081


# 1.1.9 devicesStatusHandle. Report the actual event and its age rather
# than carrying a stale positive observation into the next session.
PERIPHERALS = {
    "Qx01": ("Water temperature", {"0","1","2"}, {"3"}),
    "Qx02": ("Air pump", {"0"}, {"1"}),
    "Qx03": ("Water level", {"0"}, {"1"}),
    "Qx05": ("Air pressure", {"0", "2"}, {"1"}),
    "Qx06": ("Lighting", {"0"}, {"1"}),
    "Qx07": ("Camera", {"0"}, set()),
    "Qx08": ("Water pump", {"0"}, {"1"}),
    "Qx09": ("Exhaust fan", {"0", "1"}, {"2"}),
    "Qx13": ("Y1 board", {"1"}, {"0"}),
    "Qx14": ("Travel limit", {"1", "2", "3"}, {"0"}),
    "Qx18": ("Travel limit", {"1", "2", "3"}, set()),
    "Qx20": ("Rotary motor", {"1"}, set()),
    "Wx12": ("Drawer", {"","1"}, {"0"}),
}

EVENT_NAMES = {
    "Wx01": "Lid open", "Wx02": "Lid closed", "Wx03": "Offline start",
    "Wx04": "Resume", "Wx05": "Pause", "Wx06": "Reset", "Wx07": "Sleep",
    "Wx08": "Wake", "Wx09 0": "End, outcome unknown", "Wx09 1": "Abnormal end",
    "Wx10 0": "Focusing", "Wx10 1": "Focus report", "Wx10 2": "Focus failed",
    "Wx13": "Maintenance",
}


def peripheral_event(payload):
    if payload == "Qx04":
        return "Water leak", True
    if payload in ("Wx01","Wx02"):
        return "Lid open", payload == "Wx01"
    if payload in ("Qx16", "cpu temperature warning"):
        return "CPU temperature", True
    if payload in ("Qx17", "can not find usbcamera !!!"):
        return "Camera", True
    code, _, value = payload.partition(" ")
    if code not in PERIPHERALS:
        return None
    name, bad, good = PERIPHERALS[code]
    if value in bad | good:
        return name, value in bad
    return None


class EventJournal:
    def __init__(self, clock=time.monotonic, *, observation=None, player=None):
        self.clock = clock
        self.observation = observation
        self.player = player
        self.lock = threading.Lock()
        self.link = False
        self.heartbeats = self.frame_count = 0
        self.recent = deque(maxlen=12)
        self.observations = {}
        self.last = self.last_heartbeat = None
        self.reason = "Waiting"
        self.last_lid = self.lid_time = None
        self.lid_continuous = False
        self.lid_changes = 0
        self.interruptions = 0

    def _lose_continuity(self):
        # A stream gap invalidates a previous close. A previous open remains
        # unresolved until a fresh, explicit close arrives.
        self.lid_continuous = False
        self.interruptions += 1
        if self.player is not None:
            self.player.pause()

    def _lid(self, now):
        continuous = (self.lid_continuous and self.link and self.last is not None
                      and 0 <= now-self.last <= MAX_AGE)
        return {"last_event":self.last_lid, "continuous":continuous,
                "age":round(now-self.lid_time,2) if self.lid_time is not None else None,
                "changes":self.lid_changes, "unresolved_open":self.last_lid=="open"}

    def lid_alert(self):
        """Only report an explicit event or an unresolved prior one."""
        with self.lock:
            lid = self._lid(self.clock())
            if lid["unresolved_open"]:
                return "Door:1" if lid["continuous"] else "Alarm"
            return None

    def disconnect(self, reason):
        with self.lock:
            if self.observation is not None and self.link:
                self.observation.disconnect()
            if self.link:
                self._lose_continuity()
            self.link = False
            self.last = self.last_heartbeat = None
            self.reason = reason

    def record(self, raw):
        frame = parse_status_frame(raw)
        # Only keep a recognized event label, never the raw payload, host
        # identifier or a guessed description of a sensor state.
        code = frame.state
        event = None
        if not code and not frame.heartbeat:
            found = re.match(r"^(?:Wx|Qx)[0-9]{2}\b", frame.text.strip())
            code = found.group() if found else "Other"
            payload=frame.text.strip("\x00 \r\n\t")
            event = peripheral_event(payload)
            if payload in EVENT_NAMES:
                code = payload+" "+EVENT_NAMES[payload]
            elif event:
                code = event[0] + (" warning" if event[1] else " clear")
            elif code == "Wx06":
                code = "Wx06 reset"
            elif code == "Wx11":
                code = "Wx11 ownership change"
        with self.lock:
            now = self.clock()
            if self.last is not None and not 0 <= now-self.last <= MAX_AGE:
                self._lose_continuity()
            self.last = now
            self.link = True
            self.frame_count += 1
            if frame.heartbeat:
                if self.observation is not None:
                    self.observation.heartbeat()
                self.last_heartbeat = now
                self.heartbeats += 1
            else:
                if code in ("Wx01 Lid open","Wx02 Lid closed"):
                    self.last_lid = "open" if code.startswith("Wx01") else "closed"
                    self.lid_time = now
                    self.lid_changes += 1
                    self.lid_continuous = True
                warning = bool(event and event[1]) or code in ("P_ERROR","P_RESET") or code.startswith(
                    ("Wx06","Wx11","Wx09 1","Wx10 2","Wx13"))
                if warning and self.player is not None:
                    self.player.pause()
                if self.observation is not None:
                    self.observation.event(code, warning)
                self.recent.append((now, code))
                if event:
                    self.observations[event[0]] = (now, event[1])

    def snapshot(self):
        with self.lock:
            now = self.clock()
            fresh = self.link and self.last is not None and 0 <= now - self.last <= MAX_AGE
            age = None if self.last_heartbeat is None else round(now - self.last_heartbeat, 2)
            return {"fresh": fresh, "frames": self.frame_count, "heartbeats": self.heartbeats,
                    "lid":self._lid(now), "interruptions":self.interruptions,
                    "age": age, "message": "Receiving" if fresh else ("Stale" if self.link else self.reason),
                    "observations": [{"name": name, "warning": value, "age": round(now-at,1)}
                                     for name, (at, value) in sorted(self.observations.items())],
                    "events": [{"age": round(now - at, 1), "code": code} for at, code in reversed(self.recent)]}


def _listen(device, journal, stop):
    """Listen without ever sending. The machine takes any byte after the handshake, even
    a WebSocket pong or close frame, as a new controlling program and beeps."""
    host, source, interface = device.transport.way()
    if device.status()["interface"] != interface:
        raise Offline("The connection changed")
    link, data = open_stream(host, PORT, source)
    with link:                           # leaves with a plain TCP close
        link.settimeout(1.25)
        reader = Frames()
        started = last = time.monotonic()
        while not stop.is_set():
            for message in reader.feed(data):
                journal.record(message)
                last = time.monotonic()
            now = time.monotonic()
            if now - last > MAX_AGE:
                raise Offline("Stream timed out")
            if now - started >= 12:
                sample = device.status()
                if not sample["online"] or sample["interface"] != interface:
                    raise Offline("Disconnected")
                started = time.monotonic()
            try:
                data = link.recv(8192)
            except TimeoutError:
                data = b""
            else:
                if not data:
                    raise Offline("Stream closed")


def observe(device, journal, stop):
    while not stop.is_set():
        try:
            if device.status().get("online"):
                _listen(device, journal, stop)
            journal.disconnect("Disconnected")
        except (Offline, KeyError, OSError, ValueError, TypeError, StreamError):
            journal.disconnect("Stream unavailable")
        stop.wait(8)
