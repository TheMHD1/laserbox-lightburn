"""What the original Laserbox MLP reports about itself, and what it does not.

Monitor merges two sources into one dict: the 8081 event stream and a slow read
of a few HTTP routes. It never sends anything on the stream after the handshake.
The machine counts any received byte, even a pong or a close frame, as a new
controlling program: it beeps, changes the button light and wakes from sleep.
A silent listener gets the same events and disturbs nobody.

Absence of a fault message is not proof of health, so components that have never
been reported stay unknown. The machine sends the lid state only when it
changes. This is information for a person, not an interlock.

While the machine is idle it also reads the machine's own log once a minute, for
water, fan and purifier readings that exist nowhere else. See "machine log" below.

Evidence, limits and the attended tests are in analysis/live/sensors.md and exhaust.md.
"""
from __future__ import annotations

import base64
from collections import deque
import hashlib
import http.client
import json
import math
import os
import re
import threading
import time
from typing import NamedTuple

from .connect.device import Offline, connect, identity, open_http, request
from .live_job import HEIGHT, MAX_THICKNESS, WIDTH

FRESH = 4.0              # the machine sends a heartbeat every second
WARNING_AGE = 60.0       # repeating warnings end when they stop repeating
FAULT_CLEAR = 10.0       # and two later normal states, see _http_state
MAX_FRAME = 65535

# Limits compiled into the packaged service. It raises a fault itself beyond the
# water limits and a warning above the CPU limit. Not invented here.
WATER_MIN, WATER_MAX, CPU_MAX = 4.0, 45.0, 57.0

IDLE = ("P_IDLE", "P_FINISH")
READY = "P_ONLINE_READY_WORK"
FAULT_STATES = ("P_ERROR", "P_RESET")
RUNNING = ("P_WORKING", "P_AUTOWORKING", "P_HUNG")
STATES = {
    "P_IDLE": "Idle.",
    "P_FINISH": "The last job ended.",
    READY: "Ready. Waiting for the button. Opening the lid cancels the job.",
    "P_OFFLINE_READY_WORK": "Ready to run a stored job.",
    "P_OFFLINE_BEGIN": "Preparing a stored job.",
    "P_WORKING": "Working.",
    "P_AUTOWORKING": "Working on a stored job.",
    "P_HUNG": "Paused.",
    "P_FOCUS": "Measuring the material.",
    "P_PICTURE_BEGIN": "Taking a picture.",
    "P_SLEEP": "Asleep. Opening the lid wakes it.",
    "P_ERROR": "Fault. The machine leaves this state only when switched off and on.",
    "P_RESET": "Fault or reset.",
    "P_NONE": "The machine reports no state.",
    "P_EXIT_ERROR": "The fault state ended.",
    "P_EXIT_SLEEP": "Woke up.",
}

# Exact event text -> (component, reading, plain English).
FAULTS = {
    "Qx01 0": ("water_c", None, "The cooling water is too cold (below 4 C)."),
    "Qx01 1": ("water_c", None, "The cooling water is too hot (above 45 C)."),
    "Qx01 2": ("water_c", None, "The water temperature sensor is not working."),
    "Qx02 0": ("air_pump", "fault", "The air pump is not working."),
    "Qx03 0": ("water_level", "fault", "The cooling water level or flow is too low."),
    "Qx04": ("water_level", "fault", "Water leak reported."),
    "Qx06 0": ("light_board", "fault", "The light and button board does not answer."),
    "Qx08 0": ("water_pump", "fault", "The water pump is not working."),
    "Qx09 0": ("exhaust_fan", "fault", "Both exhaust fans are not working."),
    "Qx09 1": ("exhaust_fan", "fault", "One exhaust fan is not working."),
    "Qx13 1": (None, None, "The second Y motor board reports a fault."),
    "Qx14 1": (None, None, "The X axis hit its limit."),
    "Qx14 2": (None, None, "The Y axis hit its limit."),
    "Qx14 3": (None, None, "The Z axis hit its limit."),
    "Qx19 1": (None, None, "The motion board reports alarm S134."),
}
WARNINGS = {
    "Qx05 0": ("purifier", "airflow_low", "Purifier airflow is low. Check or change the filter."),
    "Qx05 2": ("purifier", "not_connected", "The purifier is not connected."),
    "Qx07 0": ("camera", "fault", "The camera is not working."),
    "Qx16": (None, None, "The machine's computer is too hot (above 57 C)."),
    "cpu temperature warning": (None, None, "The machine's computer is too hot (above 57 C)."),
    "Qx17": ("camera", "fault", "The camera is not working."),
    "can not find usbcamera !!!": ("camera", "fault", "The camera is not working."),
    "v4l2 error!": ("camera", "fault", "The camera is not working."),
    "111": ("camera", "fault", "The camera did not deliver a picture in time."),
    "Qx10 0": (None, None, "A motion board firmware update has started."),
    "Qx10 2": (None, None, "A motion board firmware update failed."),
    "Qx11 0": (None, None, "A light board firmware update has started."),
    "Qx11 2": (None, None, "A light board firmware update failed."),
    "Wx12": ("drawer", "open", "The drawer is open."),
    "Wx12 1": ("drawer", "open", "The drawer is open."),
    "Wx13": (None, None, "Cleaning reminder: six hours of laser time since the last one."),
}
# The vendor app knows these. This firmware build does not appear to send them.
CLEARS = {
    "Qx01 3": ("Qx01", "water_c", None), "Qx02 1": ("Qx02", "air_pump", "ok"),
    "Qx03 1": ("Qx03", "water_level", "ok"), "Qx05 1": ("Qx05", "purifier", "ok"),
    "Qx06 1": ("Qx06", "light_board", "ok"), "Qx08 1": ("Qx08", "water_pump", "ok"),
    "Qx09 2": ("Qx09", "exhaust_fan", "ok"), "Qx10 1": ("Qx10", None, None),
    "Qx11 1": ("Qx11", None, None), "Qx13 0": ("Qx13", None, None),
    "Qx14 0": ("Qx14", None, None), "Wx12 0": ("Wx12", "drawer", "closed"),
}
NOTES = {
    "Wx03": "A stored job started.",
    "Wx04": "Started or resumed.",
    "Wx05": "Paused, by the button or because the lid was opened.",
    "Wx06": "The job was stopped before its end.",
    "Wx07": "The machine went to sleep.",
    "Wx08": "The machine woke up.",
    "Wx09 0": "The measurement or job ended.",
    "Wx09 1": "The job ended abnormally.",
    "Wx10 0": "Measuring the material.",
    "Wx10 1": "Material measured.",
    "Wx10 2": "The material measurement failed.",
}
SENSORS = ("state", "lid", "drawer", "filter", "purifier", "water_c", "cpu_c", "water_level",
           "water_pump", "air_pump", "exhaust_fan", "light_board", "camera", "head", "laser_hours",
           "jobs_finished", "jobs_unfinished", "other_programs", "drawer_check", "filter_check",
           "purifier_check", "purifier_run_on_s", "uptime_h")
UNREPORTED = {
    "lid": "Reported only when it changes. Open and close the lid once.",
    "drawer": "This model does not report the drawer.",
    "filter": "Only an airflow warning exists. No filter state or life is reported.",
    "purifier": "Only problems are reported. The status text 'normal' is fixed in the firmware.",
    "uptime_h": "Not read: every read makes the machine rewrite a settings file.",
}
for _name in ("water_level", "water_pump", "air_pump", "exhaust_fan", "light_board", "camera"):
    UNREPORTED[_name] = "Only problems are reported."


# ------------------------------------------------------------------- stream

class StreamError(RuntimeError):
    pass


class Frames:
    """Server to client WebSocket frames, fed in pieces of any size."""

    def __init__(self):
        self.buffer, self.parts = bytearray(), None

    def feed(self, data):
        self.buffer += data
        found = []
        while len(self.buffer) >= 2:
            first, size, at = self.buffer[0], self.buffer[1], 2
            kind = first & 15
            if first & 0x70 or size & 0x80 or kind not in (0, 1, 2, 8, 9, 10):
                raise StreamError("unexpected WebSocket frame")
            if size == 126:
                if len(self.buffer) < 4:
                    break
                size, at = int.from_bytes(self.buffer[2:4], "big"), 4
            elif size == 127:
                raise StreamError("oversize WebSocket frame")
            if len(self.buffer) < at + size:
                break
            body = bytes(self.buffer[at:at + size])
            del self.buffer[:at + size]
            if kind == 8:
                raise StreamError("closed by the Laserbox")
            if kind > 8:
                continue                     # a ping gets no answer, on purpose
            if (kind == 0) == (self.parts is None):
                raise StreamError("broken WebSocket fragments")
            self.parts = (self.parts or b"") + body
            if len(self.parts) > MAX_FRAME:
                raise StreamError("oversize WebSocket message")
            if first & 0x80:
                found.append(self.parts)
                self.parts = None
        return found


def decode(message):
    """(main, sub, text) from one service message, or ValueError.

    Ten byte header, little endian: 0, 0, u32 payload length, u16 main, u16 sub.
    """
    if len(message) < 10 or int.from_bytes(message[2:6], "little") != len(message) - 10:
        raise ValueError("bad service header")
    return (int.from_bytes(message[6:8], "little"), int.from_bytes(message[8:10], "little"),
            message[10:].decode("utf-8", "replace").strip("\0 \r\n\t"))


def open_stream(host, port, source=None, timeout=4.0):
    """Connect and shake hands. Returns (socket, bytes already received after it)."""
    key = base64.b64encode(os.urandom(16)).decode()
    link = connect(host, port, source, timeout)
    try:
        link.sendall((f"GET / HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
                      f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                      "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        data, until = b"", time.monotonic() + timeout
        while b"\r\n\r\n" not in data:
            piece = link.recv(4096)
            data += piece
            if not piece or len(data) > 16384 or time.monotonic() > until:
                raise StreamError("no WebSocket answer")
        head, _, rest = data.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        fields = {k.strip().lower(): v.strip() for k, _, v in (x.partition(":") for x in lines[1:])}
        accept = base64.b64encode(hashlib.sha1(
            (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        if lines[0].split()[1:2] != ["101"] or fields.get("sec-websocket-accept") != accept:
            raise StreamError("not a WebSocket answer")
        return link, rest
    except BaseException:
        link.close()
        raise


# ------------------------------------------------------------------ monitor

def _number(value, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        value = float(value)
    except ValueError:
        return None
    return value if math.isfinite(value) and low <= value <= high else None


def _whole(value, high):
    value = _number(value, 0, high)
    return int(value) if value is not None and value == int(value) else None


class Monitor:
    """start(), stop(), snapshot() and events(since). Reads only."""

    def __init__(self, machine, *, ws_host=None, ws_port=8081, poll=3.0, slow=60.0, rare=600.0,
                 backoff=(2.0, 30.0), clock=time.monotonic, wall=time.time):
        self.machine = machine
        self.ws_host, self.ws_port = ws_host, ws_port
        self.poll, self.slow, self.rare, self.backoff = poll, slow, rare, backoff
        self.clock, self.wall = clock, wall
        self.lock = threading.RLock()
        self.quit = threading.Event()
        self.threads = []
        self.link = False
        self.last = self.last_wall = None    # last good frame
        self.was_up = False
        self.reason = "Not started"
        self.frames = self.malformed = self.connects = 0
        self.readings = {}                   # name -> [value, clock, lifetime]
        self.lid_unbroken = False
        self.water = None                    # last believable water temperature
        self.normal_states = 0
        self.http_ok = None                  # start of the last answered request
        self.trouble = {}                    # event text -> dict
        self.versions = {}
        self.log = deque(maxlen=300)
        self.next_id = 1
        # Set by the driver: true while nothing may keep port 8080 busy, not even for a second.
        self.hold = lambda: False
        # Seconds between two reads of the machine's log, or None for never, at least 60. Leave it
        # off during a job, see exhaust.md. One read after each job is made in any case.
        self.idle_log_every, self.job_log_every = 60.0, None
        self.log_tried = self.log_read = None    # (clock, wall) of the last attempt and success
        self.water_now = None                # from the last log
        self.job = None                      # the present or latest job: start, end, summary of its log

    # -- control

    def start(self):
        with self.lock:
            if any(t.is_alive() for t in self.threads) and not self.quit.is_set():
                return self
            self.quit = threading.Event()
            self.threads = [threading.Thread(target=work, args=(self.quit,), name=name, daemon=True)
                            for work, name in ((self._stream, "Laserbox events"),
                                               (self._polls, "Laserbox sensors"))]
            for thread in self.threads:
                thread.start()
        return self

    def stop(self, timeout=6.0):
        self.quit.set()
        until = time.monotonic() + timeout
        for thread in self.threads:
            thread.join(max(0, until - time.monotonic()))
        self._down("Stopped")

    # -- records, all under the lock

    def _say(self, level, code, text):
        self.log.append({"id": self.next_id, "unix": round(self.wall(), 3), "level": level,
                         "code": re.sub(r"[^A-Za-z0-9_]", "_", code)[:48] or "event", "text": text})
        self.next_id += 1

    def _set(self, name, value, lifetime, at=None):
        self.readings[name] = [value, self.clock() if at is None else at, lifetime]

    def _age(self):
        """Seconds since the last frame. Wall time too: a sleeping computer stops the other clock."""
        if self.last is None:
            return None
        return max(0.0, self.clock() - self.last, self.wall() - self.last_wall)

    def _state(self, state, at):
        old = self.readings.get("state")
        if old and old[1] > at:
            return                           # a newer report already arrived
        self._follow_job(state, bool(old))
        self._set("state", state, 3 * self.poll + 3, at)
        if not old or old[0] != state:
            level = "fault" if state in FAULT_STATES else "info"
            self._say(level, state, STATES.get(state, f"Unlisted machine state {state}."))

    def _follow_job(self, state, watched):
        now, job = (self.clock(), self.wall()), self.job
        if state in RUNNING:
            if job is None or job["closed"] or job["ended"] and self._since(job["ended"], now)[0] > 5:
                self.job = {"started": now, "ended": None, "closed": False, "watched": watched,
                            "read": None, "log": "waiting", "summary": None}
            else:
                job["ended"] = None
        elif state in IDLE and job and not job["ended"]:
            job["ended"] = now
        elif job and state in (READY, "P_OFFLINE_READY_WORK", "P_OFFLINE_BEGIN"):
            job["closed"] = True             # the next one waits, even if the end was missed
        elif state in FAULT_STATES:
            self.job = None                  # it needs a power cycle, which starts a new log

    @staticmethod
    def _since(then, now):
        """Seconds between two (clock, wall) marks: the shorter and the longer answer.
        They differ when the computer slept or its time was set."""
        return tuple(sorted((now[0] - then[0], now[1] - then[1])))

    def _http_state(self, state, at):
        """A fault ends on a clear message, or on two normal states read well after it."""
        self._state(state, at)
        self.normal_states = 0 if state in FAULT_STATES else self.normal_states + 1
        if self.normal_states >= 2:
            for text, item in list(self.trouble.items()):
                if item["level"] == "fault" and at - item["at"] >= FAULT_CLEAR:
                    self._end(text, text)

    def _end(self, text, code):
        """Forget one report. Its component goes back to unknown, not to healthy."""
        item = self.trouble.pop(text)
        if item["component"] != "water_c":
            self.readings.pop(item["component"], None)
        self._say("info", code, "No longer reported: " + item["text"])

    def _trouble(self, text, level, component, reading, english):
        now, known = self.clock(), self.trouble.get(text)
        if not known or now - known["at"] > WARNING_AGE:
            self._say(level, text, english)
        self.trouble[text] = {"level": level, "text": english, "at": now,
                              "component": component}
        if level == "fault":
            self.normal_states = 0
        if component and reading:
            self._set(component, reading, WARNING_AGE if level == "warning" else math.inf)

    # -- event stream

    def _frame(self, message):
        try:
            main, sub, text = decode(message)
        except ValueError:
            with self.lock:
                self.malformed += 1
                self.lid_unbroken = False    # the unreadable message may have been the lid
            return
        with self.lock:
            gap = self._age()
            if gap is not None and gap > FRESH:
                self.lid_unbroken = False    # something may have been missed
            self.last, self.last_wall = self.clock(), self.wall()
            self.frames += 1
            if not self.was_up:
                self.was_up = True
                if self.connects > 1:
                    self._say("info", "sensors_back", "The Laserbox is reporting events again.")
            if (main, sub) != (10, 20) and text:
                self._event(text)

    def _event(self, text):
        now = self.clock()
        if text in ("Wx01", "Wx02"):
            value = "open" if text == "Wx01" else "closed"
            self._set("lid", value, math.inf)
            self.lid_unbroken = True
            self._say("info", text, f"Lid {'opened' if value == 'open' else 'closed'}.")
        elif text.startswith("{") or re.fullmatch(r"P_[A-Z_0-9]{1,45}", text):
            if text.startswith("{"):
                try:
                    text = json.loads(text)["STATUS"]
                except (ValueError, KeyError, TypeError):
                    text = ""
            if isinstance(text, str) and re.fullmatch(r"P_[A-Z_0-9]{1,45}", text):
                self._state(text, now)
        elif text in FAULTS:
            self._trouble(text, "fault", *FAULTS[text])
        elif text in WARNINGS:
            self._trouble(text, "warning", *WARNINGS[text])
        elif text in CLEARS:
            family, component, reading = CLEARS[text]
            for known in [k for k in self.trouble if k.split()[0] == family]:
                self._end(known, text)
            if component and reading:
                self._set(component, reading, WARNING_AGE)
        elif text in NOTES:
            self._say("info", text, NOTES[text])
        elif text.startswith("Wx11"):
            self._trouble("Wx11", "warning", None, None,
                          "Another program has taken over the Laserbox. Check which job it holds.")
        elif re.fullmatch(r"M23 ?S\d{1,4}", text):
            self._trouble(text, "fault", None, None,
                          f"The motion board reports alarm {text.split('S')[-1]}.")
        else:
            clean = re.sub(r"[^A-Za-z0-9 _.:-]", "?", text)[:40]
            # An unlisted Qx code may be a fault. Treat it as one until shown otherwise.
            level = "fault" if text.startswith("Qx") else "warning"
            if clean in self.trouble or len(self.trouble) < 40:
                self._trouble(clean, level, None, None, f"Unlisted message from the Laserbox: {clean}")

    def _down(self, reason):
        with self.lock:
            self.link, self.lid_unbroken, self.reason = False, False, reason
            if self.was_up:
                self.was_up = False
                self._say("warning", "sensors_lost",
                          "Lost the Laserbox event connection. The lid state is now unknown.")

    def _verify(self):
        check = getattr(self.machine, "verify", None)
        return check() if check else identity(self.machine._call("GET", "/system?action=version_v2"))

    def _stream(self, quit):
        wait = self.backoff[0]
        while not quit.is_set():
            link, frames = None, self.frames
            try:
                self._keep_identity(self._verify())
                link, data = open_stream(self.ws_host or self.machine.host, self.ws_port, self.machine.source)
                with self.lock:
                    self.link, self.reason = True, "Connected"
                    self.connects += 1
                    self.last = self.last_wall = None
                link.settimeout(.25)
                reader, heard = Frames(), self.clock()
                while not quit.is_set():
                    if data:
                        heard = self.clock()
                        for message in reader.feed(data):
                            self._frame(message)
                    elif self.clock() - heard > 2 * FRESH:
                        raise StreamError("no heartbeat")
                    try:
                        data = link.recv(8192)
                    except TimeoutError:
                        data = b""
                        continue
                    if not data:
                        raise StreamError("connection ended")
            except Exception as exc:         # a dead thread would never recover
                self._down(str(exc)[:120] or type(exc).__name__)
            finally:
                if link:
                    link.close()             # plain TCP close. No WebSocket close frame.
            wait = self.backoff[0] if self.frames > frames else min(wait * 2, self.backoff[1])
            quit.wait(wait)

    # -- slow reads

    def _keep_identity(self, found):
        if isinstance(found, dict):
            with self.lock:
                self.versions = {k: found[k] for k in ("package", "variant", "versions") if k in found}

    def _polls(self, quit):
        due = {"slow": -math.inf, "rare": -math.inf}
        failures = 0
        while not quit.is_set():
            try:
                self._read_status()
                failures = 0
                with self.lock:
                    state = self.readings["state"][0]
                if state in IDLE:            # leave the machine alone during a job
                    for name, every, work in (("slow", self.slow, self._read_slow),
                                              ("rare", self.rare, self._read_rare)):
                        if self.clock() - due[name] >= every and not quit.is_set():
                            due[name] = self.clock()
                            work()
                if self._log_due(state) and not quit.is_set():
                    self._read_log()
            except Exception:                # values age and turn unknown
                failures += 1
            quit.wait(self.poll if failures < 3 else max(self.poll, min(10.0, 4 * self.poll)))

    def _read_status(self):
        at = self.clock()
        state, sample = self.machine.status()
        with self.lock:
            self.http_ok = at
            self._http_state(state, at)
            life = 3 * self.poll + 3
            self._set("cpu_c", _number(sample.get("CPU_TEMP"), -20, 120), life, at)
            water = _number(sample.get("WATER_TEMP"), -20, 100)
            if water == 0:
                water = None                 # the firmware treats 0 as a failed sensor
            if water == 25.0 and self.water is not None and abs(self.water - 25) > 2:
                water = None                 # its stand-in while it confirms an extreme reading
            self.water = self.water if water is None else water
            self._set("water_c", water, life, at)

    def _json(self, path):
        try:
            value = json.loads(self.machine._call("GET", path))
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    def _text(self, path):
        return self.machine._call("GET", path).decode("ascii", "replace").strip("\0 \r\n\t")

    def _read(self, name, lifetime, work):
        """One optional route. A refusal leaves that value unknown, not the others."""
        try:
            value = work()
        except (Offline, ValueError):
            return                           # the old value ages and turns stale
        with self.lock:
            self._set(name, value, lifetime)

    def _read_slow(self):
        life = 3 * self.slow
        for name, path in (("drawer_check", "/getdrawercheck"), ("filter_check", "/getfiltercheck"),
                           ("purifier_check", "/getpurifiercheck")):
            self._read(name, life, lambda: {"enable": "on", "disable": "off"}.get(
                str(self._json(path).get("result"))))
        self._read("purifier_run_on_s", life,
                   lambda: _whole(self._json("/getpurifiercontinue").get("result"), 3600))
        self._read("head", life, lambda: {"normal": "normal", "homing": "homing"}.get(
            self._text("/peripherystatus?action=laserhead")))
        # Programs that have sent something on 8081. This listener has not, so it is not counted.
        self._read("other_programs", life, lambda: _whole(self._text("/system?action=get_conn_num"), 1000))

    def _read_rare(self):
        life = 3 * self.rare

        def hours():
            seconds = _number(self._text("/peripherystatus?action=laserworktime"), 0, 4e9)
            return None if seconds is None else round(seconds / 3600, 2)
        self._read("laser_hours", life, hours)
        try:
            jobs = self._json("/system?action=get_task_number")
        except Offline:
            return
        with self.lock:
            for name, kind in (("jobs_finished", "finished"), ("jobs_unfinished", "unfinished")):
                counts = [_whole(jobs.get(f"{line}_{kind}_number"), 10**9) for line in ("online", "offline")]
                self._set(name, None if None in counts else sum(counts), life)

    # -- the machine's log

    def _held(self):
        try:
            return bool(self.quit.is_set() or self.hold())
        except Exception:                    # no answer is no permission
            return True

    def _log_due(self, state):
        with self.lock:
            job, now = self.job, (self.clock(), self.wall())
            rested = math.inf if self.log_tried is None else self._since(self.log_tried, now)[1]
            if state == "P_WORKING":
                every = self.job_log_every
            elif state not in IDLE:
                every = None
            else:
                every = self.idle_log_every
                if job and job["ended"] and job["log"] == "waiting":
                    item, age = self.readings.get("purifier_run_on_s"), self._since(job["ended"], now)[1]
                    run_on = 20 if not item or item[0] is None else item[0]
                    if age > LOG_GIVE_UP:
                        job["log"] = "missing"
                    elif age < min(run_on, 40) + 5:
                        every = None         # the purifier still runs, and its last readings tell most
                    else:
                        every = 60.0
                        if rested > age:     # no attempt since the job ended
                            rested = math.inf
            due = every is not None and rested >= max(60.0, every)
        return due and not self._held()

    def _read_log(self):
        """One request. It is repeated a minute later at the earliest."""
        with self.lock:
            job, ended = self.job, self.job and self.job["ended"]
        try:
            readings, at = read_board_log(self.machine, self._held, lambda: (self.clock(), self.wall()))
        except Held:
            return                           # the driver needed the port. Try again soon
        except (Offline, ValueError):
            with self.lock:
                self.log_tried = self.clock(), self.wall()
            return
        with self.lock:
            self.log_tried = self.log_read = at
            self.water_now = _water(readings)
            if (not job or self.job is not job or job["ended"] != ended     # another job came in between
                    or ended and job["log"] != "waiting"):
                return
            summary = summarise(readings, self._since(job["started"], at)[0],
                                self._since(ended, at)[1] if ended else 0.0)
            job["read"], job["summary"] = at, summary
            if summary:
                summary["whole"] = summary["whole"] and job["watched"]
            if ended:
                job["log"] = "ready" if summary else "missing"
                if summary:
                    found = _job_readings(summary)
                    self._say("warning" if found["state"] in ("low", "not_connected") else "info",
                              "exhaust_readings", found["text"])

    # -- results

    def snapshot(self):
        with self.lock:
            now, age = self.clock(), self._age()
            fresh = self.link and age is not None and age <= FRESH
            sensors = {}
            for name in SENSORS:
                value, at, life = self.readings.get(name, (None, None, 0))
                old = None if at is None else max(0.0, now - at)
                stale = old is not None and old > life
                if name == "lid":
                    stale = value is not None and not (fresh and self.lid_unbroken)
                known = value is not None and not stale
                sensors[name] = {"value": value, "known": known, "stale": stale,
                                 "age_s": None if value is None else round(old, 2)}
                if not known and name in UNREPORTED:
                    sensors[name]["note"] = UNREPORTED[name]
            active = [(k, v) for k, v in self.trouble.items()
                      if v["level"] == "fault" or now - v["at"] <= WARNING_AGE]
            detail = {level: [{"code": re.sub(r"[^A-Za-z0-9_]", "_", k), "text": v["text"],
                               "age_s": round(now - v["at"], 2)} for k, v in active if v["level"] == level]
                      for level in ("fault", "warning")}
            job, water = self.job, self.water_now
            if water:
                water = {k: water[k] for k in ("on", "sensed", "level", "c")} | {
                    "age_s": round(water["age"] + self._since(self.log_read, (now, self.wall()))[1], 1)}
            state = sensors["state"]
            if state["value"] in FAULT_STATES and not detail["fault"]:
                detail["fault"].append({"code": state["value"], "text": STATES[state["value"]],
                                        "age_s": state["age_s"]})
            return {
                "unix": round(self.wall(), 3),
                "online": state["known"],
                "fresh": fresh,
                "age": None if age is None else round(age, 2),
                "state": state["value"] if state["known"] else None,
                "lid": sensors["lid"]["value"],
                "lid_confirmed": sensors["lid"]["known"],
                "faults": [item["text"].rstrip(".") for item in detail["fault"]],
                "fault_details": detail["fault"],
                "warnings": detail["warning"],
                "sensors": sensors,
                "versions": dict(self.versions),
                "water": water,
                "job_log": None if not job else {
                    "state": job["log"] if job["ended"] else "running", "summary": job["summary"],
                    "age_s": round(self._since(job["read"], (now, self.wall()))[1], 2) if job["read"] else None},
                "connection": {"stream": self.link, "reason": self.reason, "frames": self.frames,
                               "malformed": self.malformed, "connects": self.connects,
                               "http_age_s": None if self.http_ok is None
                               else round(now - self.http_ok, 2)},
            }

    def events(self, since=0):
        """Events with an id above since, oldest first. The last 300 are kept."""
        with self.lock:
            return [dict(item) for item in self.log if item["id"] > since]


# -------------------------------------------------------------- machine log
#
# The service writes every line it hears from its boards to a log, and returns the
# newest log file whole. It holds other programs' requests and network details too,
# so only the six kinds of line below are ever looked at, and nothing else is kept.
#
# One thread serves all of port 8080. While it sends the log, a Stop, a pause or an
# upload has to wait. So: one read a minute at most, only while the machine is idle, a
# short time limit, and `held` ends it.

LOG_PATH = "/system?action=log"
LOG_MAX = 1_300_000      # the service begins a new file at 1 MiB
LOG_SECONDS = 8.0        # for the whole answer
LOG_GIVE_UP = 300.0      # seconds after a job. Later the log may no longer reach back to it
LOG_GAP = 10             # the boards write every second. A longer gap is a clock that was set
LEAD, TAIL = 5.0, 10.0   # how far this program's view of a job may lag behind the machine

# Rules in the packaged firmware, and seen in a real job except for the two alarms.
BASE_RPM, NEAR = 5000, 50    # the purifier starts at this speed and calls +-50 reached
NO_POWER = (10, 20)          # W, readings in a row: the service then says "not connected"
PUMP_LOW = 1.50              # ten in a row at or below it, pump on, are a pump fault

_BOARD_LINE = re.compile(
    rb"\[[a-z]{1,8}\] \[([01]\d|2[0-3]):([0-5]\d):([0-5]\d)\] \[uartservice/UartController\.cpp ?\+\d{1,5}\] "
    rb"Motion Frame say cmd:\[\d{1,3}\] \[([FSAWT][^\[\]\r\n]{2,30})\]\r?")
# Fans and water pump: the input pin first, then the output that switches them.
_READINGS = (
    ("fans", re.compile(rb"F1:([01]) ([01]) F2:([01]) ([01])"), int),       # input, on; twice
    ("purifier", re.compile(rb"S=(\d{1,5}),W=(\d{1,4}),A=([01])"), int),    # rpm, W, blocked
    ("air", re.compile(rb"A:(\d{1,3}\.\d{1,2}) ([01])"), float),            # current, flag "pump on"
    ("water", re.compile(rb"W:([01]) ([01])"), int),                        # input, on
    ("level", re.compile(rb"S:(\d)"), int),                                 # 1 is good
    ("water_c", re.compile(rb"T:(-?\d{1,3}\.\d{1,2})"), float),
)


class Held(Exception):
    """The driver needs the port more than this reading does."""


def board_line(line):
    """(second of the day, kind, values) for one sensor line, otherwise None. Never raises."""
    found = _BOARD_LINE.fullmatch(line) if isinstance(line, bytes) and len(line) < 200 else None
    for kind, shape, number in _READINGS if found else ():
        values = shape.fullmatch(found[4])
        if values:
            hour, minute, second = (int(found[n]) for n in (1, 2, 3))
            return 3600 * hour + 60 * minute + second, kind, tuple(number(v) for v in values.groups())
    return None


def read_board_log(machine, held=lambda: False, clock=time.monotonic):
    """GET the newest log once. Returns (readings, clock() when the file had been read).

    The text itself is dropped piece by piece and never leaves this function.
    """
    if held():
        raise Held
    until, readings, rest = time.monotonic() + LOG_SECONDS, [], b""
    link = open_http(machine.host, machine.port, machine.source, 4.0)
    try:
        link.request("GET", LOG_PATH)
        reply = link.getresponse()           # sent only after the machine has read the whole file
        at = clock()
        if reply.status != 200:
            raise Offline(f"The Laserbox answered HTTP {reply.status}.")
        if reply.length is None or reply.length > LOG_MAX:
            raise Offline("The log has an unexpected size.")
        while piece := reply.read1(65536):
            if held():
                raise Held
            if time.monotonic() > until:
                raise Offline("The log took too long.")
            *lines, rest = (rest + piece).split(b"\n")
            readings += filter(None, map(board_line, lines))
            rest = rest[-4096:]              # no line of interest is that long
        if reply.length:
            raise Offline("The log was cut off.")
    except (OSError, http.client.HTTPException) as exc:
        raise Offline(f"No log from the Laserbox ({type(exc).__name__}).") from exc
    finally:
        link.close()                         # also ends an unfinished answer on the machine
    return readings, at


def _with_ages(readings):
    """[(seconds before the newest line, kind, values)], oldest first.

    The machine's time of day may be wrong and is used only for differences. The
    list ends where they stop making sense, because the clock was set there.
    """
    found, age, newer = [], 0, None
    for second, kind, values in reversed(readings):
        if newer is not None:
            step = newer - second
            if step < -43200:
                step += 86400                # midnight
            if not 0 <= step <= LOG_GAP:
                break
            age += step
        newer = second
        found.append((age, kind, values))
    return found[::-1]


def _longest(flags):
    best = run = 0
    for flag in flags:
        run = run + 1 if flag else 0
        best = max(best, run)
    return best


def summarise(readings, started, ended):
    """What the boards said during a job, or None if the job is not to be found.

    `started` and `ended` are ages in seconds on this computer's clocks. The newest
    log line is as old as the answer itself, so ages in the log compare with them.
    As a check, a fan, the pump or the purifier must be on where the job ended.
    """
    lines = _with_ages(readings)
    if not lines or started <= ended:
        return None
    on = [age for age, kind, values in lines if kind == "purifier" or kind == "air" and values[1]
          or kind == "fans" and (values[1] or values[3])]
    if not any(ended - LEAD <= age <= ended + TAIL for age in on):
        return None
    reach = lines[0][0]
    within = [(kind, values) for age, kind, values in lines if age <= started + LEAD]
    during = [(kind, values) for age, kind, values in lines if ended - LEAD <= age <= started + LEAD]
    fans = [values for kind, values in during if kind == "fans" and (values[1] or values[3])]
    motor = [values for kind, values in within if kind == "purifier"]     # its run-on tells as much
    pump = [value for kind, (value, *flag) in during if kind == "air" and flag[0]]
    result = {"job_s": round(started - ended, 1), "covered_s": round(min(started, reach) - ended, 1),
              "whole": reach >= started, "fans": None, "purifier": None, "air_pump": None}
    if fans:
        result["fans"] = [{"readings": len(states), "input_zero": states.count(0)} for states in (
            [v[0] for v in fans if v[1]], [v[2] for v in fans if v[3]])]
    if motor:
        fast = [(rpm, watts) for rpm, watts, _ in motor if rpm >= BASE_RPM - NEAR]
        speeds, last = [rpm for rpm, _ in fast], motor[-1]
        result["purifier"] = {
            "readings": len(motor), "blocked": any(v[2] for v in motor),
            "no_power": _longest(watts <= NO_POWER[0] for _, watts, _ in motor) >= NO_POWER[1],
            "first": fast[0] if fast else None, "last": last[:2] if fast else None,
            "highest_rpm": max(speeds, default=None), "highest_w": max(v[1] for v in motor),
            "rising": len(speeds) > 10 and speeds[-1] - speeds[-11] > NEAR}
    if pump:
        result["air_pump"] = {"readings": len(pump), "lowest": min(pump), "highest": max(pump),
                              "low": sum(v <= PUMP_LOW for v in pump),
                              "low_in_a_row": _longest(v <= PUMP_LOW for v in pump)}
    return result


def _water(readings):
    """The newest cooling values, with their age when the log was read."""
    found = {}
    for age, kind, values in _with_ages(readings):
        if kind in ("water", "level", "water_c") and age <= 3 * 6:           # each comes every 5 or 6 s
            found[kind] = values, age
    if len(found) < 3:
        return None
    (sensed, on), level, warm = (found[kind][0] for kind in ("water", "level", "water_c"))
    return {"on": on == 1, "sensed": sensed == 1, "level": level[0] == 1, "c": warm[0],
            "age": max(age for _, age in found.values())}


COOLING_FRESH = 150.0    # seconds, so one missed reading does not matter


def cooling(snapshot):
    """What the machine's own water signals say, as {"state", "text"}.

    Takes Monitor.snapshot(). `state` is failed, problem, running, off or unknown.
    The pump input and the level input are single yes or no pins, so "running" is
    what the board reports, not a measured flow.
    """
    data = snapshot if isinstance(snapshot, dict) else {}
    for item in data.get("fault_details") or ():
        if isinstance(item, dict) and str(item.get("code")).startswith(("Qx01", "Qx03", "Qx08")):
            return {"state": "failed", "text": str(item.get("text"))}
    water = data.get("water") if isinstance(data.get("water"), dict) else None
    if data.get("online") is not True:
        return {"state": "unknown", "text": "Water pump unknown. The Laserbox is not answering."}
    if not water or water["age_s"] > COOLING_FRESH:
        text = "Water pump unknown."
        if data.get("fresh") is True and data.get("state") in RUNNING:
            text += " It is not read during a job. The Laserbox reports no water fault."
        elif water:
            text += f" The last reading is {water['age_s'] / 60:.0f} min old."
        return {"state": "unknown", "text": text}
    end = f"{water['c']:.1f} C. Read {water['age_s']:.0f} s ago."
    if water["on"] != water["sensed"]:
        text = "is switched on but its signal is missing" if water["on"] else "is switched off but still gives a signal"
        return {"state": "problem", "text": f"The water pump {text}, {end}"}
    if not water["level"]:
        return {"state": "problem", "text": f"The water level or flow signal is missing, {end}"}
    if not WATER_MIN <= water["c"] <= WATER_MAX:
        return {"state": "problem", "text": f"The cooling water is too {'cold' if water['c'] < WATER_MIN else 'hot'}, {end}"}
    if not water["on"]:
        return {"state": "off", "text": f"Water pump off, level or flow signal good, {end}"}
    return {"state": "running", "text": f"Water pump on, level or flow signal good, {end}"}


# ------------------------------------------------------------------ exhaust

EXHAUST_WATCH = 30.0     # seconds of running before silence says anything
JOB_LOG_FRESH = 150.0    # how long a reading during a job is shown


def _job_readings(summary, live=False):
    """The readings of one job as {"state", "text"}. The words claim no airflow."""
    fans, motor = summary.get("fans"), summary.get("purifier")
    on = [n for n, fan in enumerate(fans or (), 1) if fan["readings"]]
    zero = [n for n in on if fans[n - 1]["input_zero"]]
    are, now = ("are", "runs") if live else ("were", "ran")
    text = (f"both fans {are} switched on" if len(on) == 2 else
            f"only fan {on[0]} {'is' if live else 'was'} switched on" if on else "there is no fan reading")
    if zero:
        text += f" (sensor input 0 on fan {' and '.join(map(str, zero))})"
    state, advice = "no_problem" if live else "idle", ""
    if not motor:
        text += " and there is no purifier reading"
    elif motor["no_power"]:
        state = "not_connected"
        text += " but the purifier motor drew no power. Check its plug"
    elif motor["blocked"]:
        state = "low"
        text += " but the purifier reported low airflow at full speed. Check the hose and the filter"
    elif not motor["last"]:
        text += " and the purifier had not reached its speed yet"
    else:
        speed = 10 * round(motor["last"][0] / 10)
        if speed > BASE_RPM + NEAR:
            text += f" and the purifier {'has ' if live else ''}sped up to {speed} rpm"
            text += ", still rising" if motor["rising"] else ""
            advice = " A filling filter or a blocked hose can cause this."
        else:
            text += f" and the purifier {now} at {speed} rpm"
    lead = "" if live else "During the last job " if summary.get("whole") else "At the end of the last job "
    text = lead + text + "." + advice
    return {"state": state, "text": text[0].upper() + text[1:]}


def exhaust(snapshot, running_s=None):
    """What the machine's own fan and purifier signals say: {"state", "text"}.

    running_s is how long the present job has been running, or None. The machine
    sends a message only for a problem, so the best result is "no_problem". It
    never means that smoke is leaving the room: a loose hose may look the same.
    Between jobs it tells what the log said about the last one.
    """
    data = snapshot if isinstance(snapshot, dict) else {}
    sensors = data.get("sensors") if isinstance(data.get("sensors"), dict) else {}

    def value(name):
        item = sensors.get(name)
        return item.get("value") if isinstance(item, dict) and item.get("known") is True else None

    codes = {item.get("code") for group in ("fault_details", "warnings") for item in data.get(group) or ()
             if isinstance(item, dict)}
    if codes & {"Qx09_0", "Qx09_1"}:
        return {"state": "failed", "text": "An exhaust fan is not working. Stop and check it."}
    if "Qx05_2" in codes:
        return {"state": "not_connected", "text": "The purifier is not connected."}
    if "Qx05_0" in codes:
        return {"state": "low", "text": "Airflow is low. Check the hose and change the filter."}
    if data.get("fresh") is not True:
        return {"state": "unknown", "text": "Exhaust unknown. The Laserbox sensors are not reporting."}
    log = data.get("job_log") if isinstance(data.get("job_log"), dict) else {}
    summary, ended = log.get("summary"), log.get("state") in ("waiting", "ready", "missing")
    if running_s is None:
        if summary and ended:
            return _job_readings(summary)
        if log.get("state") == "missing":
            return {"state": "unknown", "text": "The fan and purifier readings of the last job are not available."}
        return {"state": "idle", "text": "Exhaust is checked while a job runs."}
    if running_s < EXHAUST_WATCH:
        return {"state": "checking", "text": "Checking the exhaust."}
    if summary and not ended and (log.get("age_s") or 0) < JOB_LOG_FRESH:
        return _job_readings(summary, live=True)
    if value("purifier_check") != "on":
        return {"state": "no_problem", "text": "No fan problem reported. The purifier check is off or unknown."}
    return {"state": "no_problem", "text": "No fan or airflow problem reported by the Laserbox."}


# ---------------------------------------------------------------- preflight

def preflight(snapshot):
    """Reasons to refuse a job, and things to tell the owner. Changes nothing.

    Blocks only where the firmware or the machine itself supplies the reason.
    Anything unknown that cannot be proven dangerous becomes a warning, so an
    empty block list never means the machine was found safe.
    """
    data = snapshot if isinstance(snapshot, dict) else {}
    sensors = data.get("sensors") if isinstance(data.get("sensors"), dict) else {}

    def value(name):
        item = sensors.get(name)
        if not isinstance(item, dict) or item.get("known") is not True:
            return None
        return item.get("value")

    block, warn = [], []
    state = data.get("state") if data.get("online") is True else None
    if state is None:
        block.append("The Laserbox is not answering, so its state is unknown.")
    elif state in FAULT_STATES:
        block.append(f"The Laserbox reports a fault ({state}).")
    elif state == "P_SLEEP":
        block.append("The Laserbox is asleep. Open and close the lid to wake it.")
    elif state not in IDLE:
        block.append(f"The Laserbox is not idle ({state}).")
    faults = data.get("faults")
    if isinstance(faults, (list, tuple)):
        block += [f"Active fault: {name}." for name in faults]
    else:
        block.append("The fault state is unknown.")

    lid = data.get("lid")
    if lid == "open":
        block.append("The lid is open.")
    elif lid != "closed" or data.get("lid_confirmed") is not True:
        warn.append("The lid state is unknown. It is reported only when it changes.")
    if data.get("fresh") is not True:
        warn.append("The event connection is down, so new faults would not be seen.")

    water = _number(value("water_c"), -100, 200)
    if water is None:
        warn.append("The water temperature is unknown.")
    elif water < WATER_MIN:
        block.append(f"The cooling water is too cold ({water:g} C, limit {WATER_MIN:g} C).")
    elif water > WATER_MAX:
        block.append(f"The cooling water is too hot ({water:g} C, limit {WATER_MAX:g} C).")
    cpu = _number(value("cpu_c"), -100, 200)
    if cpu is not None and cpu > CPU_MAX:
        warn.append(f"The machine's computer is hot ({cpu:g} C, firmware warns above {CPU_MAX:g} C).")

    if value("purifier") == "not_connected":
        text = "The purifier is not connected."
        if value("purifier_check") == "off":
            warn.append(text)
        else:                                # the firmware stops a running job for this
            block.append(text + " The Laserbox would stop the job.")
    if value("purifier_check") == "off":
        warn.append("The purifier check is switched off on the Laserbox.")
    others = value("other_programs")
    if others:
        warn.append("Another program is connected to the Laserbox. It can replace or stop a job.")
    for item in data.get("warnings") or ():
        if isinstance(item, dict) and item.get("code") != "Qx05_2" and item.get("text"):
            warn.append(str(item["text"]))
    return {"block": block, "warn": warn}


# ------------------------------------------------------------ measurement

class Measurement(NamedTuple):
    mm: float | None         # set only for a plausible, completed measurement
    reason: str | None       # why there is no value
    raw: str | None = None   # what the machine answered
    moving: bool = False     # True when the head may still be moving


_measuring = threading.Lock()


def cancel_measure(machine):
    """Ask for a cancel. Moves already queued still run, so this is not a stop."""
    machine._call("GET", "/system?action=cancelautofocus")


def _camera_get(machine, host, port, path, timeout):
    try:
        return request(host, port, "GET", path, source=machine.source, timeout=timeout, limit=4096)
    except Offline as exc:
        raise Offline(f"The measuring service did not answer properly. {exc}") from exc


def measure_thickness(machine, x, y, width, height, *, snapshot=None, camera_host=None,
                      camera_port=8329, timeout=30.0, settle=15.0, poll=.5):
    """Run the machine's own material measurement. IT MOVES THE HEAD.

    Call only for an explicit request from someone at the machine. The area is
    in bed millimetres and its centre is measured. The head travels to up to
    three places, a red pointer lights for about six seconds at each, then the
    head homes. The firmware path has no CO2 laser command.
    """
    def no(reason, raw=None, moving=False):
        return Measurement(None, reason, raw, moving)

    area = [_number(v, 0, max(WIDTH, HEIGHT)) for v in (x, y, width, height)]
    if None in area or not area[2] or not area[3] or area[0] + area[2] > WIDTH or area[1] + area[3] > HEIGHT:
        return no("The area to measure is not inside the bed.")
    if snapshot is not None:
        if snapshot.get("lid") == "open":
            return no("The lid is open.")
        if snapshot.get("faults"):
            return no("The Laserbox reports a fault.")
    if not _measuring.acquire(blocking=False):
        return no("A measurement is already running.")
    try:
        try:
            state, _ = machine.status()
            head = machine._call("GET", "/peripherystatus?action=laserhead").strip(b"\0 \r\n\t")
        except Offline as exc:
            return no(str(exc))
        if state not in IDLE:
            return no(f"The Laserbox is not idle ({state}).")
        if head != b"normal":
            return no("The head is moving or its state is unknown.")
        path = "/camera?focus=" + ",".join(f"{v:.2f}" for v in area)
        try:
            data = _camera_get(machine, camera_host or machine.host, camera_port, path, timeout)
        except Offline as exc:
            try:
                cancel_measure(machine)
            except Offline:
                pass
            return no(f"{exc} The head may still be moving.", moving=True)
        raw = data.decode("utf-8", "replace").strip("\0 \r\n\t")[:200]
        idle = _wait_idle(machine, settle, poll)
        try:
            reply = json.loads(raw)
        except ValueError:
            reply = None
        if not isinstance(reply, dict) or "measure" not in reply:
            error = str(reply.get("error") or "")[:80] if isinstance(reply, dict) else ""
            if "open" in error:
                text = "The lid is open."
            elif error == "arg error":
                text = "The Laserbox refused the area."
            else:                            # it gives no reason, also not for an open lid
                text = "The Laserbox could not measure the material. Check that the lid is closed."
            return no(text, raw, not idle)
        mm = _number(reply["measure"], -100, 1000)
        if mm is None or not 0 < mm <= MAX_THICKNESS:
            return no(f"The measured value is not plausible ({str(reply['measure'])[:20]} mm).", raw, not idle)
        if not idle:
            return no(f"Measured {mm:g} mm, but the Laserbox did not return to idle.", raw, True)
        return Measurement(mm, None, raw)
    finally:
        _measuring.release()


def _wait_idle(machine, settle, poll):
    until = time.monotonic() + settle
    while True:
        try:
            if (machine.status()[0] in IDLE and machine._call(
                    "GET", "/peripherystatus?action=laserhead").strip(b"\0 \r\n\t") == b"normal"):
                return True
        except Offline:
            pass
        if time.monotonic() >= until:
            return False
        time.sleep(poll)


# ------------------------------------------------------------------- lights

def set_bed_light(machine, on):
    """The ring light inside the lid, fully on or off. Not saved by the machine.

    These are the two exact commands the firmware sends around its own
    measurement. It switches the light back on at every idle, job start and wake.
    """
    state, _ = machine.status()
    if state not in IDLE:
        raise Offline(f"The light can only be changed while the Laserbox is idle ({state}).")
    level = 255 if on else 0
    data = machine._call("POST", f"/cnc/cmd?cmd=M13%20S{level}%20S{level}")
    try:
        if json.loads(data).get("result") == "ok":
            return
    except (ValueError, AttributeError):
        pass
    raise Offline(f"The Laserbox refused the light command: {data[:80]!r}")
