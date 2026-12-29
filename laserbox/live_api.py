"""Loopback JSON interface of the live driver. The contract is docs/LIVE_API.md.

This module only speaks HTTP and checks shapes. The driver passes in a small
controller object and keeps every decision about the machine. Uploading never
starts a job. A start request is refused here unless the driver's own gate
reports that it is available, armed and unblocked, and the gate checks again.
"""
from __future__ import annotations

from collections import deque
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, urlsplit

from . import __version__, paths
from .connect.device import Offline, OwnPort
from .preview import MAX_BYTES

PORT = 20006
API = 1
TOKEN_HEADER = "X-Laserbox-Live-Token"
MAX_PHOTO = 12 * 1024 * 1024
MAX_SEGMENTS = 20_000
MAX_JOBS = 50
MAX_EVENTS = 200
TREND_EVERY = 60.0

PHASES = ("sending", "preparing", "waiting", "running", "paused")
OUTCOMES = ("ended", "stopped", "cancelled", "fault", "unknown")
EXHAUST = ("failed", "not_connected", "low", "unknown", "idle", "checking", "no_problem")
COOLING = ("failed", "problem", "running", "off", "unknown")
CONTROLLER_FEATURES = ("thickness", "measure", "home", "jog")
METHOD_FEATURES = ("jobs", "outline", "photo", "submit", "resend")
JOB_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_CODE = re.compile(r"[A-Za-z0-9_]{1,48}")
_SENSOR = re.compile(r"[a-z0-9_]{1,32}")
SETTINGS = {"notifications": True, "service_every_h": None, "service_done_h": None, "service_label": ""}
NOTICES = {
    "job_ready": ("Laserbox is ready", "The job is uploaded. Check the material and press the button on the machine."),
    "job_finished": ("Laserbox has finished", "The machine reports the job has ended."),
    "job_paused_lid": ("Laserbox paused", "The lid was opened. Close it and press the button on the machine."),
    "fault": ("Laserbox needs attention", "The machine reports a fault. Go to the machine."),
    "stop_unconfirmed": ("Laserbox stop NOT confirmed", "Open the lid or switch the machine off."),
}


class Refused(ValueError):
    """The driver declined. The message is shown to the owner."""

    def __init__(self, message, code="refused"):
        super().__init__(message)
        self.code = code


class Unsupported(Exception):
    """This driver has no such action."""


class _Reply(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code = status, code


# --------------------------------------------------------------- local files

def load_token(private: Path, *, create=False):
    """The per-install secret shared by the driver and the dashboard, or None."""
    path = private / "live-token"
    if create:
        with paths.file_lock(private / ".live-token.lock"):      # another process may just be making one
            if not path.is_symlink() and not path.exists():
                paths.write_private(path, secrets.token_hex(32))
    try:
        if not paths.private_file_ok(path.lstat()):
            raise ValueError("The live token file must be private.")
        token = path.read_text("ascii").strip()
    except FileNotFoundError:
        return None
    if not re.fullmatch("[0-9a-f]{64}", token):
        raise ValueError("The live token file is damaged.")
    return token


class Settings:
    """The few owner choices the driver process needs. In memory without a path."""

    def __init__(self, path=None):
        self.path, self.lock = path, threading.Lock()
        self.values = dict(SETTINGS)
        try:
            saved = json.loads(path.read_bytes()) if path else {}
            self.values.update(self.check({k: v for k, v in saved.items() if k in SETTINGS}))
        except (OSError, ValueError, AttributeError):
            pass                         # an unreadable file means the defaults

    @staticmethod
    def check(changes):
        if not isinstance(changes, dict) or not changes or not changes.keys() <= SETTINGS.keys():
            raise ValueError("Unknown setting.")
        for key, value in changes.items():
            if key == "notifications":
                good = type(value) is bool
            elif key == "service_label":
                good = isinstance(value, str) and value == (_text(value, 80) or "")
            else:
                low = 1 if key == "service_every_h" else 0
                good = value is None or _number(value, low, 100_000) is not None
            if not good:
                raise ValueError("Check the value for " + key.replace("_", " ") + ".")
        return changes

    def update(self, changes):
        with self.lock:
            merged = {**self.values, **self.check(changes)}
            if self.path:
                paths.write_private(self.path, json.dumps(merged))
            self.values = merged
            return dict(merged)


# --------------------------------------------- projection onto the contract

def _number(value, low=-1e12, high=1e12):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        return None
    return value


def _text(value, limit):
    if not isinstance(value, str):
        return None
    return "".join(c if c.isprintable() else " " for c in value).strip()[:limit] or None


def _choice(value, allowed):
    return value if isinstance(value, str) and value in allowed else None


def _boolean(value):
    return value if type(value) is bool else None


def _dict(value):
    return value if isinstance(value, dict) else {}


def _bounds(value):
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    found = [_number(v, -1, 500) for v in value]
    return None if None in found or found[0] > found[2] or found[1] > found[3] else found


def clean_job(raw):
    raw = _dict(raw)
    name = raw.get("id")
    if not isinstance(name, str) or not JOB_ID.fullmatch(name):
        return None
    return {
        "id": name, "name": _text(raw.get("name"), 120),
        "source": _choice(raw.get("source"), ("lightburn", "dashboard", "resend")),
        "phase": _choice(raw.get("phase"), PHASES), "stopping": raw.get("stopping") is True,
        "progress_pct": _number(raw.get("progress_pct"), 0, 100),
        "elapsed_s": _number(raw.get("elapsed_s"), 0), "bounds": _bounds(raw.get("bounds")),
        "kind": _choice(raw.get("kind"), ("cut", "engrave", "outline")),
        "thickness_mm": _number(raw.get("thickness_mm"), 0, 21),
        "air": _text(raw.get("air"), 40), "peak_power_pct": _number(raw.get("peak_power_pct"), 0, 100),
        "peak_speed_mm_s": _number(raw.get("peak_speed_mm_s"), 0, 1000),
        "sent_unix": _number(raw.get("sent_unix"), 0), "started_unix": _number(raw.get("started_unix"), 0),
        "duration_s": _number(raw.get("duration_s"), 0), "outcome": _choice(raw.get("outcome"), OUTCOMES),
        "message": _text(raw.get("message"), 300), "before_unix": _number(raw.get("before_unix"), 0),
        "after_unix": _number(raw.get("after_unix"), 0), "can_resend": raw.get("can_resend") is True,
    }


def _reading(raw):
    raw = _dict(raw)
    value = raw.get("value")
    value = value if type(value) is bool else _number(value) if type(value) in (int, float) else _text(value, 60)
    age = _number(raw.get("age_s"), 0)
    stale = raw.get("stale", age is None)
    return {"value": value, "age_s": age, "stale": stale is not False}


def _report(raw, states, unknown):
    """{"state", "text"} as the driver worded it. Anything missing or malformed is unknown."""
    raw = _dict(raw)
    state, text = _choice(raw.get("state"), states), _text(raw.get("text"), 300)
    return {"state": state, "text": text} if state and text else {"state": "unknown", "text": unknown}


def clean_state(raw, features=()):
    """Unknown, malformed and missing values all become null, and never permission."""
    raw = _dict(raw)
    machine, thickness, gate, head = (_dict(raw.get(k)) for k in ("machine", "thickness", "attended_start", "head"))
    sensors = {k: _reading(v) for k, v in list(_dict(raw.get("sensors")).items())[:40]
               if isinstance(k, str) and _SENSOR.fullmatch(k)}
    faults = raw.get("faults") if isinstance(raw.get("faults"), (list, tuple)) else ()
    offered = raw.get("can") if isinstance(raw.get("can"), (list, tuple, set)) else ()
    state = machine.get("state")
    available = gate.get("available") is True
    return {
        "machine": {"online": _boolean(machine.get("online")),
                    "state": state if isinstance(state, str) and _CODE.fullmatch(state) else None,
                    "message": _text(machine.get("message"), 300), "age_s": _number(machine.get("age_s"), 0)},
        "lightburn_connected": _boolean(raw.get("lightburn_connected")),
        "job": clean_job(raw.get("job")), "last_job": clean_job(raw.get("last_job")),
        "thickness": {"mm": _number(thickness.get("mm"), 0, 21),
                      "source": _choice(thickness.get("source"), ("set", "material", "measured")),
                      "age_s": _number(thickness.get("age_s"), 0),
                      "last_mm": _number(thickness.get("last_mm"), 0, 20)},
        "sensors": sensors, "exhaust": _report(raw.get("exhaust"), EXHAUST, "Exhaust unknown."),
        "cooling": _report(raw.get("cooling"), COOLING, "Water pump unknown."),
        "head": {"x": _number(head.get("x"), -1, 500), "y": _number(head.get("y"), -1, 500),
                 "moving": _boolean(head.get("moving")), "allowed": head.get("allowed") is True},
        "faults": [{"code": _text(_dict(f).get("code"), 48), "text": _text(_dict(f).get("text"), 300) or "Fault",
                    "age_s": _number(_dict(f).get("age_s"), 0)} for f in list(faults)[:20]],
        "attended_start": {"available": available, "armed": available and gate.get("armed") is True,
                           "expires_in_s": _number(gate.get("expires_in_s"), 0),
                           "countdown_s": _number(gate.get("countdown_s"), 0),
                           "blocked_reason": _text(gate.get("blocked_reason"), 200)},
        "can": ["pause", "stop"] + [f for f in CONTROLLER_FEATURES if f in offered] + list(features),
    }


def clean_events(raw, since):
    raw = _dict(raw)
    found = []
    for item in raw.get("events") or ():
        item = _dict(item)
        number, code = item.get("id"), item.get("code")
        if type(number) is not int or number <= since:
            continue
        found.append({"id": number, "unix": _number(item.get("unix"), 0),
                      "level": _choice(item.get("level"), ("info", "warning", "fault")) or "info",
                      "code": code if isinstance(code, str) and _CODE.fullmatch(code) else None,
                      "text": _text(item.get("text"), 300) or ""})
    found = sorted(found, key=lambda e: e["id"])[:MAX_EVENTS]
    return {"events": found, "next": found[-1]["id"] if found else since, "missed": raw.get("missed") is True}


def clean_outline(raw, job_id):
    """Turn live_job.Job.outline() polylines into bed-millimetre segments for drawing."""
    def segments(lines):
        found = []
        for line in lines or ():
            points = [tuple(_number(v, -1, 500) for v in point) for point in line]
            for start, end in zip(points, points[1:]):
                if len(start) == len(end) == 2 and None not in start + end:
                    found.append([*start, *end])
        return found
    powered = segments(raw.get("powered"))
    drawn = powered or segments(raw.get("travel"))
    bounds = [min(min(s[0], s[2]) for s in drawn), min(min(s[1], s[3]) for s in drawn),
              max(max(s[0], s[2]) for s in drawn), max(max(s[1], s[3]) for s in drawn)] if drawn else None
    return {"id": job_id, "bounds": bounds, "segments": drawn[:MAX_SEGMENTS], "fires": bool(powered),
            "truncated": len(drawn) > MAX_SEGMENTS}


# ------------------------------------------------------------------- actions

def check_action(body):
    """Return (name, params) for one exact request, or raise ValueError."""
    if not isinstance(body, dict) or not isinstance(body.get("action"), str):
        raise ValueError("Choose an action.")
    params = dict(body)
    name = params.pop("action")
    plain = ("pause", "stop", "resume", "measure", "home", "arm_start", "disarm_start",
             "allow_move", "end_move", "retire")
    if name in plain:
        if params:
            raise ValueError("This action takes no other values.")
    elif name == "thickness":
        params.setdefault("source", "set")
        if (params.keys() != {"mm", "source"} or _number(params["mm"], 0, 20) is None
                or _choice(params["source"], ("set", "material")) is None):
            raise ValueError("Thickness must be 0 to 20 mm.")
    elif name == "jog":
        if (params.keys() != {"dx", "dy"} or _number(params["dx"], -490, 490) is None
                or _number(params["dy"], -290, 290) is None or not (params["dx"] or params["dy"])):
            raise ValueError("Choose a distance within the 490 x 290 mm bed.")
    elif name == "start":
        if params.keys() != {"job"} or not isinstance(params["job"], str) or not JOB_ID.fullmatch(params["job"]):
            raise ValueError("Name the waiting job to start.")
    else:
        raise ValueError("Unknown action.")
    return name, params


def check_start(state, job_id):
    """Second check in front of the driver's own gate. Unknown always refuses."""
    gate, job, lid = state["attended_start"], state["job"], state["sensors"].get("lid")
    if not gate["available"] or not gate["armed"]:
        raise Refused("Starting from the computer is not allowed now. Press the button on the Laserbox.", "not_armed")
    if not job or job["id"] != job_id or job["phase"] != "waiting" or job["stopping"]:
        raise Refused("That job is not waiting to start.", "not_waiting")
    if gate["blocked_reason"]:
        raise Refused(gate["blocked_reason"], "blocked")
    if gate["countdown_s"] is not None:
        raise Refused("The countdown is already running.", "blocked")
    if state["machine"]["online"] is not True or state["faults"]:
        raise Refused("The Laserbox is not ready.", "blocked")
    if not lid or lid["value"] != "closed" or lid["stale"]:
        raise Refused("The lid is not known to be closed.", "blocked")


# ----------------------------------------------------- notifications and trend

def notify(title, text):
    """Show one notification where that is simple: macOS, and Linux desktops with notify-send.
    Elsewhere the dashboard shows the same. Arguments are data, never script text."""
    if sys.platform == "darwin":
        script = ("on run argv", "display notification (item 2 of argv) with title (item 1 of argv)", "end run")
        command = ["/usr/bin/osascript", *(a for line in script for a in ("-e", line)), title, text]
    elif sys.platform.startswith("linux") and shutil.which("notify-send"):
        command = [shutil.which("notify-send"), "--app-name=Laserbox", "--", title, text]
    else:
        return
    try:
        subprocess.run(command, timeout=10, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        pass


class Watcher:
    """Reads the same controller as the API for notifications and the water trend."""

    def __init__(self, api, notify=notify, clock=time.time):
        self.api, self.notify, self.clock = api, notify, clock
        self.cursor = None
        self.sampled = float("-inf")
        self.water = deque(maxlen=24 * 60)
        self.stopping = threading.Event()

    def tick(self):
        fresh = self.cursor is not None      # stay silent about events before this start
        page = clean_events(self.api.controller.events(self.cursor or 0), self.cursor or 0)
        self.cursor = page["next"]
        while not fresh and page["events"]:
            page = clean_events(self.api.controller.events(self.cursor), self.cursor)
            self.cursor = page["next"]
        if fresh and self.api.settings.values["notifications"]:
            for code in dict.fromkeys(e["code"] for e in page["events"]):
                if code in NOTICES:
                    self.notify(*NOTICES[code])
        now = self.clock()
        if now - self.sampled >= TREND_EVERY:
            water = clean_state(self.api.controller.state())["sensors"].get("water_c")
            if (water and not water["stale"] and type(water["value"]) in (int, float)
                    and (water["age_s"] or 0) < TREND_EVERY):
                self.water.append((round(now), round(water["value"], 2)))
                self.sampled = now

    def run(self):
        while not self.stopping.wait(1):
            try:
                self.tick()
            except Exception as exc:         # the driver must outlive its helpers
                self.api.fail("watcher", exc)


# ---------------------------------------------------------------------- HTTP

class LiveAPI(OwnPort, ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, controller, token, port=PORT, *, settings=None, version="dev",
                 log=lambda text: None, notify=notify):
        self.controller, self.token, self.version, self.log = controller, token, version, log
        self.settings = settings or Settings()
        self.instance = secrets.token_hex(8)
        self.features = [f for f in METHOD_FEATURES if callable(getattr(controller, f, None))]
        self.last_failure = None
        self.watcher = Watcher(self, notify)
        super().__init__(("127.0.0.1", port), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.url = "http://" + self.host

    def fail(self, where, exc):
        text = f"live API {where}: {type(exc).__name__}: {exc}"
        if text != self.last_failure:        # one line, not one per poll
            self.last_failure = text
            self.log(text)

    def server_close(self):
        self.watcher.stopping.set()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def reply(self, data, status=200, kind="application/json"):
        if kind == "application/json":
            data = json.dumps(data, allow_nan=False, separators=(",", ":")).encode()
        self.send_response(status)
        for key, value in (("Content-Type", kind), ("Content-Length", str(len(data))),
                           ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                           ("Cross-Origin-Resource-Policy", "same-origin"), ("X-Frame-Options", "DENY"),
                           ("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")):
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)
        if status >= 400 and self.command == "POST":
            # Closing with unread data can discard the error reply on Windows.
            # Send EOF first, then discard at most one small buffer. Never wait
            # for the claimed Content-Length or process a rejected body.
            self.close_connection = True
            try:
                self.wfile.flush()
                self.connection.shutdown(socket.SHUT_WR)
                self.connection.settimeout(.05)
                self.rfile.read1(65536)
            except OSError:
                pass

    def handle_request_with(self, method):
        try:
            try:
                method()
            except _Reply as exc:
                self.reply({"error": str(exc), "code": exc.code}, exc.status)
            except Unsupported:
                self.reply({"error": "This driver cannot do that yet.", "code": "unsupported"}, 501)
            except Refused as exc:
                self.reply({"error": str(exc)[:300], "code": exc.code}, 409)
            except Offline as exc:
                self.reply({"error": str(exc)[:300], "code": "offline"}, 503)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, socket.timeout):
                raise
            except Exception as exc:
                self.server.fail(urlsplit(self.path).path, exc)
                self.reply({"error": "The live driver had an internal error. See its log.", "code": "internal"}, 500)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, socket.timeout):
            pass

    def do_GET(self):
        self.handle_request_with(self._get)

    def do_POST(self):
        self.handle_request_with(self._post)

    def route(self, *, open_paths=()):
        app, url = self.server, urlsplit(self.path)
        if (self.headers.get("Host") != app.host or self.headers.get("Origin", app.url) != app.url
                or self.headers.get("Sec-Fetch-Site", "none") not in ("same-origin", "none")):
            raise _Reply(403, "forbidden", "Local requests only.")
        given = self.headers.get(TOKEN_HEADER, "").encode("latin-1", "replace")
        if url.path not in open_paths and not hmac.compare_digest(given, app.token.encode()):
            raise _Reply(403, "forbidden", "The live token is missing or wrong.")
        try:
            query = parse_qs(url.query, max_num_fields=2, strict_parsing=bool(url.query), keep_blank_values=True)
        except ValueError:
            raise _Reply(400, "bad_request", "Unexpected query.") from None
        return url.path, {k: v[0] for k, v in query.items()}

    def body(self, limit):
        length = self.headers.get("Content-Length", "")
        if self.headers.get("Transfer-Encoding") or not re.fullmatch("[0-9]{1,12}", length):
            raise _Reply(400, "bad_request", "Send the body with its length.")
        if int(length) > limit:
            raise _Reply(413, "too_large", "That is larger than the limit.")
        data = self.rfile.read(int(length))
        if len(data) != int(length):
            raise _Reply(400, "bad_request", "Incomplete request.")
        return data

    def state(self):
        app = self.server
        return clean_state(app.controller.state(), app.features)

    def feature(self, name):
        if name not in self.server.features:
            raise Unsupported
        return getattr(self.server.controller, name)

    def _get(self):
        app = self.server
        path, query = self.route(open_paths=("/health",))
        if path == "/health":
            return self.reply({"app": "Laserbox Live", "api": API, "version": app.version})
        if path == "/state":
            attending = getattr(app.controller, "attending", None)
            if query.get("attending") == "1" and callable(attending):
                attending()                      # the Live page is open and visible right now
            return self.reply({"api": API, "instance": app.instance, "version": app.version,
                               "now_unix": time.time(), **self.state()})
        if path == "/events":
            since = query.get("since", "0")
            if not re.fullmatch("[0-9]{1,15}", since):
                raise _Reply(400, "bad_request", "since must be an event number.")
            page = clean_events(app.controller.events(int(since)), int(since))
            return self.reply({"instance": app.instance, **page})
        if path == "/settings":
            return self.reply(app.settings.values)
        if path == "/trend":
            return self.reply({"water": list(app.watcher.water), "every_s": TREND_EVERY})
        if path == "/jobs":
            found = [clean_job(j) for j in list(self.feature("jobs")())[:MAX_JOBS]]
            return self.reply({"jobs": [j for j in found if j]})
        found = re.fullmatch(r"/jobs/([A-Za-z0-9_-]{1,64})/(outline|photo)", path)
        if found and found[2] == "outline":
            data = self.feature("outline")(found[1])
            if data is not None:
                return self.reply(clean_outline(data, found[1]))
        elif found:
            if query.get("which") not in ("before", "after"):
                raise _Reply(400, "bad_request", "Choose the before or after photo.")
            data = self.feature("photo")(found[1], query["which"])
            if data is not None:
                if not data.startswith(b"\xff\xd8") or len(data) > MAX_PHOTO:
                    raise RuntimeError("stored photo is not a usable JPEG")
                return self.reply(data, kind="image/jpeg")
        raise _Reply(404, "not_found", "Not found.")

    def _post(self):
        app = self.server
        path, query = self.route()
        if path == "/action":
            try:
                name, params = check_action(json.loads(self.body(1024)))
            except (ValueError, RecursionError) as exc:
                raise _Reply(400, "bad_request", "Unreadable request." if isinstance(
                    exc, (json.JSONDecodeError, UnicodeError)) else str(exc)) from None
            if name == "resume":
                raise Refused("Press the button on the Laserbox to continue.", "button_required")
            if name in CONTROLLER_FEATURES and name not in self.state()["can"]:
                raise Unsupported
            if name == "start":
                check_start(self.state(), params["job"])
            message = self.decide(app.controller.action, name, params)
            return self.reply({"accepted": True, "message": _text(message, 300) or "Accepted."})
        if path == "/settings":
            try:
                return self.reply(app.settings.update(json.loads(self.body(1024))))
            except (ValueError, RecursionError) as exc:
                raise _Reply(400, "bad_request", "Check the settings. " + (
                    "" if isinstance(exc, json.JSONDecodeError) else str(exc))) from None
        again = re.fullmatch(r"/jobs/([A-Za-z0-9_-]{1,64})/resend", path)
        if again:
            if self.body(0):
                raise _Reply(400, "bad_request", "Unexpected input.")
            return self.accepted(self.decide(self.feature("resend"), again[1]))
        if path == "/jobs":
            submit = self.feature("submit")
            try:
                text = self.body(MAX_BYTES).decode("utf-8-sig")
            except UnicodeError:
                raise _Reply(400, "bad_request", "The file is not UTF-8 G-code.") from None
            return self.accepted(self.decide(submit, _text(query.get("name"), 120) or "Untitled", text))
        raise _Reply(404, "not_found", "Not found.")

    @staticmethod
    def decide(call, *args):
        try:
            return call(*args)
        except Refused:
            raise
        except ValueError as exc:                # JobError and similar plain refusals
            raise Refused(str(exc) or "The driver refused.") from exc

    def accepted(self, job_id):
        if job_id is None:
            raise _Reply(404, "not_found", "That job is no longer stored.")
        self.reply({"accepted": True, "job": job_id, "message":
                    "Uploading. Nothing starts until you press the button on the Laserbox."})


# -------------------------------------------------------------------- client

class LiveDown(Exception):
    """The live driver is not there, or its answer cannot be trusted."""


class LiveClient:
    """The dashboard's side. The token stays in this process, never in the browser."""

    def __init__(self, private: Path, port=PORT):
        self.private, self.port = private, port

    def call(self, method, path, body=None, *, timeout=4.0):
        """Return (status, content type, bytes) or raise LiveDown."""
        try:
            token = load_token(self.private)
        except (OSError, ValueError):
            raise LiveDown("The live driver's private token could not be read. Run: laserbox doctor") from None
        if token is None:
            raise LiveDown("The live driver has not run yet.")
        link = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            link.request(method, path, body, {TOKEN_HEADER: token})
            reply = link.getresponse()
            data = reply.read(MAX_PHOTO + 1)
        except ConnectionRefusedError:
            raise LiveDown("The live driver is not running.") from None
        except (OSError, http.client.HTTPException):
            raise LiveDown("The live driver did not answer.") from None
        finally:
            link.close()
        if len(data) > MAX_PHOTO:
            raise LiveDown("The live driver sent too much data.")
        return reply.status, reply.headers.get_content_type(), data

    def json(self, method, path, body=None, *, timeout=4.0):
        status, _, data = self.call(method, path, body, timeout=timeout)
        try:
            found = json.loads(data)
        except (ValueError, RecursionError):
            found = None
        if not isinstance(found, dict):
            raise LiveDown("The live driver sent an unreadable answer.")
        return status, found


def release_version():
    return __version__


def start(controller, support=None, port=PORT, *, log=lambda text: None):
    """Serve the controller from daemon threads. Raises OSError if the port is taken."""
    private = (support or paths.support()) / "private"
    api = LiveAPI(controller, load_token(private, create=True), port, version=release_version(), log=log,
                  settings=Settings(private / "live-settings.json"))
    threading.Thread(target=api.serve_forever, kwargs={"poll_interval": .2}, name="Live API", daemon=True).start()
    threading.Thread(target=api.watcher.run, name="Live watcher", daemon=True).start()
    return api
