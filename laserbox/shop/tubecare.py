"""Plain warnings about the laser tube's cooling water, and service reminders.

evaluate() is pure: readings and owner settings in, a JSON-friendly report out.
TubeCare adds a short in-memory water history and one private settings file.

This only reads and warns. It cannot control the machine, and a quiet report
does not show that water is flowing or that the tube is being cooled. A limit
here is either sourced or an owner setting that starts empty. Sources and
formulas are in analysis/live/quote_tubecare.md.
"""
from __future__ import annotations

from collections import deque
from math import isfinite, log
from pathlib import Path
import re
import secrets
import threading
import time

from ..live_sensors import WATER_MAX, WATER_MIN     # 4 and 45 C, compiled into the machine's service
from .quote import load_json, save_json

# "The working temperature of laser is between 5 °C and 25 °C."
MANUAL_LOW, MANUAL_HIGH = 5.0, 25.0
MANUAL = "Laserbox User Manual, General safety: laser working temperature 5 to 25 °C"
FIRMWARE = "Machine service 40.15.022.01.ht1: its own water alarm below 4 °C and above 45 °C"
XTOOL = "https://support.xtool.com/article/"
LAWRENCE = "Magnus formula, Lawrence 2005, doi:10.1175/BAMS-86-2-225"

# Bookkeeping, not safety limits.
MAX_READING_AGE = 60.0        # the live interface uses the same limit for its water trend
MAX_GAP = 180.0               # readings further apart are not compared
SPACING, KEEP = 10.0, 720     # two hours of history
MAX_WINDOW = 110              # minutes, so that a window always fits in the history
MAX_SERVICES = 20

NOTE = ("These warnings come from readings only. They do not show that water is flowing "
        "or that the tube is being cooled.")

# key, label, unit, lowest, highest, hint. Every one starts empty.
FIELDS = (
    ("room_valid_min", "Room reading counts for", "min", 1, 1440,
     "How long a typed room temperature and humidity may be used."),
    ("dew_margin_c", "Extra dew point margin", "°C", 0, 15,
     "Optional. Warn this many degrees before the dew point is reached."),
    ("water_low_c", "Lowest water temperature", "°C", WATER_MIN, WATER_MAX,
     "Optional. Replaces the manual's 5 °C. Use your tube supplier's figure."),
    ("water_high_c", "Highest water temperature", "°C", WATER_MIN, WATER_MAX,
     "Optional. Replaces the manual's 25 °C. Use your tube supplier's figure."),
    ("rise_limit_c", "Fastest water rise", "°C", 0.1, 40,
     "Warn when the water warms by this much within the rise time."),
    ("rise_window_min", "Rise time", "min", 1, MAX_WINDOW, "The time used for the fastest water rise."),
    ("flat_after_min", "Unchanged reading", "min", 1, MAX_WINDOW,
     "Warn when the reading has not moved at all for this long in a job."),
)
LABELS = {field[0]: field[1] for field in FIELDS}
DEFAULTS = {field[0]: None for field in FIELDS}
_LEVELS = ("urgent", "warning", "info")

_LISTEN = ("Listen at the left side of the machine for running water while the pump is on. "
           "If you cannot hear it, do not run a job.")
# The machine's own event codes. Names from its app, remedies from xTool's Laserbox pages.
_ALARMS = {
    "Qx01 0": ("water_too_cold", "The machine reports that the water is too cold",
               "Do not start a job. Warm the room above 4 °C and let the water warm up. "
               "If the water is not cold, the temperature sensor needs checking.", XTOOL + "27"),
    "Qx01 1": ("water_too_hot", "The machine reports that the water is too hot",
               "Stop the job and let the machine cool down. Move the purifier further from the left side "
               "of the machine so the exhaust fan gets air.", XTOOL + "285"),
    "Qx01 2": ("water_sensor", "The machine reports a faulty water temperature sensor",
               "Do not run a job until the sensor works. With the power off, have its plug checked.",
               XTOOL + "13"),
    "Qx03 0": ("water_level", "The machine reports a problem with the water level",
               "Do not run a job. Check that the tank is filled to the 5 mark. If it is, the level sensor "
               "needs checking.", XTOOL + "429"),
    "Qx04": ("water_leak", "The machine reports a water leak",
             "Do not run a job. Switch the machine off, unplug it and look for water under it before anything else.",
             "Laserbox 1.1.9 app and machine service event Qx04"),
    "Qx08 0": ("water_pump", "The machine reports a problem with the water pump",
               "Do not run a job. " + _LISTEN, XTOOL + "429"),
}


class TubeCareError(ValueError):
    """One sentence for the owner."""


def _number(value, low=-1e12, high=1e12):
    return (float(value) if type(value) in (int, float) and isfinite(value) and low <= value <= high
            else None)


def _entry(value, label, low, high):
    """A number typed by the owner."""
    if isinstance(value, str) and re.fullmatch(r"\s*-?\d{1,7}(\.\d{1,4})?\s*", value):
        value = float(value)
    value = _number(value, low, high)
    if value is None:
        raise TubeCareError(f"{label}: enter a number from {low:g} to {high:g}.")
    return value


def dew_point(temp_c, humidity_pct):
    """Dew point in °C over water. Lawrence 2005 eq. 8 with A1=17.625, B1=243.04 °C."""
    temp = _entry(temp_c, "Room temperature", -40, 50)
    humidity = _entry(humidity_pct, "Room humidity", 1, 100)
    gamma = log(humidity / 100) + 17.625 * temp / (243.04 + temp)
    return 243.04 * gamma / (17.625 - gamma)


def check_settings(changes):
    if not isinstance(changes, dict) or not changes.keys() <= DEFAULTS.keys():
        raise TubeCareError("Unknown setting.")
    return {key: None if changes[key] is None or changes[key] == "" else _entry(changes[key], label, low, high)
            for key, label, _, low, high, _ in FIELDS if key in changes}


# ------------------------------------------------------------------- readings

def _water(reading, last, now):
    """(°C or None, when it was read, reason it cannot be used)."""
    reading = reading if isinstance(reading, dict) else {}
    value, age = _number(reading.get("value")), _number(reading.get("age_s"), 0)
    if value is None:
        return None, None, "The machine has not given a water temperature."
    if reading.get("stale", True) is not False or age is None or age > MAX_READING_AGE:
        return None, None, "The last water temperature is too old to use."
    # The service stores 1000 or 0 for a failed sensor.
    if value == 0 or value >= 999:
        return None, None, "The water temperature sensor is not giving a real reading."
    # It also shows exactly 25 while it waits to confirm an extreme reading.
    if (value == 25 and last and now - age - last[0] <= MAX_GAP and abs(last[1] - 25) > 2):
        return None, None, "The water reading jumped to exactly 25 °C, which the machine uses as a stand-in."
    return value, now - age, None


def _firing(job):
    """ID of a job that should be warming the water, or None."""
    if (isinstance(job, dict) and job.get("phase") == "running" and job.get("stopping") is not True
            and job.get("kind") in ("cut", "engrave") and isinstance(job.get("id"), str)):
        return job["id"]
    return None


def _span(track, job, minutes, cover=False):
    """This job's unbroken readings back from the newest one, oldest first.

    Stops inside the window. With cover it adds the reading that completes it.
    """
    end = later = track[-1][0]
    found = []
    for at, value, owner in reversed(track):
        if owner != job or later - at > MAX_GAP or not cover and end - at > minutes * 60:
            break
        found.append((at, value))
        later = at
        if cover and end - at >= minutes * 60:
            break
    return found[::-1]


def _codes(alarms):
    for item in alarms or ():
        code = item.get("code") if isinstance(item, dict) else item
        if isinstance(code, str):
            yield code.replace("_", " ")       # live_sensors writes Qx01 1 as Qx01_1


# ----------------------------------------------------------------- evaluation

def evaluate(*, now, water=None, job=None, room=None, hours=None, settings=None, services=(),
             samples=(), alarms=()):
    """One report. Nothing is read or stored here.

    water    {"value", "age_s", "stale"} as in docs/LIVE_API.md
    job      the active JOB of docs/LIVE_API.md, or None
    room     {"temp_c", "humidity_pct", "unix", "source"}, or None
    hours    the machine's job-hour counter
    samples  (unix, °C, id of the firing job or None), oldest first
    alarms   machine event codes, or dicts with a "code"
    """
    settings = DEFAULTS | check_settings(settings or {})
    messages, skipped = [], []

    def say(level, name, title, text, do, kind, ref):
        if all(m["id"] != name for m in messages):
            messages.append({"id": name, "level": level, "title": title, "text": text, "do": do,
                             "source": {"kind": kind, "ref": ref}})

    def skip(name, label, why):
        skipped.append({"id": name, "label": label, "why": why})

    for code in _codes(alarms):
        if code in _ALARMS:
            name, title, do, ref = _ALARMS[code]
            say("urgent", name, title + ".", f"Machine code {code}.", do, "machine", ref)

    samples = [s for s in samples if s[0] <= now]
    value, read_at, why = _water(water, samples[-1] if samples else None, now)
    if value is None:
        skip("water", "Water temperature", why)
        if "sensor" in why or "stand-in" in why:
            say("warning", "water_sensor", "The water temperature cannot be trusted.", why,
                "Do not start a job. Wait a minute and look again. If it stays like this, "
                "have the sensor plug checked with the power off.", "firmware", FIRMWARE)

    # Too cold or too warm.
    limits = {}
    for side, own, stated in (("low", settings["water_low_c"], MANUAL_LOW),
                              ("high", settings["water_high_c"], MANUAL_HIGH)):
        limits[side] = {"c": stated if own is None else own, "kind": "vendor" if own is None else "owner",
                        "ref": MANUAL if own is None else "Your setting"}
    if value is not None:
        low, high = limits["low"], limits["high"]
        if value < WATER_MIN:
            say("urgent", "water_too_cold", f"The water is {value:.1f} °C. That is too cold to run.",
                f"The machine's own alarm is set at {WATER_MIN:g} °C.",
                "Do not start a job. Warm the room and let the water warm up on its own.", "firmware", FIRMWARE)
        elif value < low["c"]:
            say("warning", "water_too_cold", f"The water is cold: {value:.1f} °C.",
                f"The lower limit is {low['c']:g} °C.",
                "Warm the room and wait for the water before starting a job.", low["kind"], low["ref"])
        if value > WATER_MAX:
            say("urgent", "water_too_hot", f"The water is {value:.1f} °C. That is too hot to run.",
                f"The machine's own alarm is set at {WATER_MAX:g} °C.",
                "Stop the job and let the machine cool down. Check that the purifier is not close to the "
                "left side of the machine.", "firmware", FIRMWARE)
        elif value > high["c"]:
            say("warning", "water_too_hot", f"The water is warm: {value:.1f} °C.",
                f"The upper limit is {high['c']:g} °C.",
                "Let it cool before the next job. Cool the room, and move the purifier further from the "
                "left side of the machine.", high["kind"], high["ref"])

    # Condensation.
    dew = {"c": None, "water_above_c": None, "room": None}
    label = "Condensation"
    temp = _number(room.get("temp_c"), -40, 50) if isinstance(room, dict) else None
    humidity = _number(room.get("humidity_pct"), 1, 100) if isinstance(room, dict) else None
    taken = _number(room.get("unix"), 0) if isinstance(room, dict) else None
    if None in (temp, humidity, taken):
        skip("dew", label, "Type in the room temperature and humidity.")
    else:
        age = now - taken
        valid = settings["room_valid_min"]
        usable = valid is not None and 0 <= age <= valid * 60
        dew["room"] = {"temp_c": temp, "humidity_pct": humidity, "unix": taken, "source": room.get("source"),
                       "age_min": round(age / 60, 1), "expired": None if valid is None else not usable}
        if valid is None:
            skip("dew", label, "Set how long a room reading counts.")
        elif not usable:
            skip("dew", label, "The room reading is too old. Type in a new one.")
        else:
            point = dew_point(temp, humidity)
            dew["c"] = round(point, 1)
            if value is None:
                skip("dew", label, "There is no water temperature to compare.")
            else:
                margin = settings["dew_margin_c"] or 0
                dew["water_above_c"] = round(value - point, 1)
                if value <= point + margin:
                    wet = value <= point
                    say("warning", "condensation",
                        "Water could condense on the laser tube." if wet else
                        "The water is close to the dew point.",
                        f"The water is {value:.1f} °C. The room air starts to condense at {point:.1f} °C.",
                        "Do not fire the laser. Pause a running job. Dry the room air or let the water warm up "
                        f"until it is above {point + margin:.1f} °C. Do not open the machine to look.",
                        "calculated", LAWRENCE)

    # Change during a job. Only a job with the laser on should warm the water.
    firing = _firing(job)
    track = [s for s in samples if read_at is None or s[0] < read_at]
    if value is not None:
        track.append((read_at, value, firing))
    limit, window, flat = (settings[k] for k in ("rise_limit_c", "rise_window_min", "flat_after_min"))
    if limit is None or window is None:
        skip("rise", "Fast warming", "Set the fastest water rise and its time.")
    elif not firing or value is None:
        skip("rise", "Fast warming", "Checked while a laser job runs with a current reading.")
    else:
        start = min(_span(track, firing, window), key=lambda s: s[1])
        if round(value - start[1], 2) >= limit:
            say("warning", "water_rising", "The water is warming quickly.",
                f"It rose {value - start[1]:.1f} °C in {max(1, round((read_at - start[0]) / 60))} min. "
                f"Your limit is {limit:g} °C in {window:g} min.",
                "Pause the job and let the water cool. " + _LISTEN, "owner", "Your setting")
    if flat is None:
        skip("flat", "Reading that never moves", "Set how long an unchanged reading is allowed.")
    elif not firing or value is None:
        skip("flat", "Reading that never moves", "Checked while a laser job runs with a current reading.")
    else:
        span = _span(track, firing, flat, cover=True)
        if read_at - span[0][0] >= flat * 60 and len({v for _, v in span}) == 1:
            say("warning", "water_unchanged", "The water temperature is not moving.",
                f"It has read exactly {value:.2f} °C for {round((read_at - span[0][0]) / 60)} min of this job. "
                "The reading may be stuck.", "Pause the job. " + _LISTEN, "owner", "Your setting")

    # Service by the machine's job-hour counter.
    hours = _number(hours, 0)
    service = []
    for item in services:
        since = None if None in (hours, item["done_at_h"]) else round(hours - item["done_at_h"], 2)
        reset = since is not None and since < 0
        left = None if since is None or reset or item["every_h"] is None else round(item["every_h"] - since, 2)
        why = ("Interval not set." if item["every_h"] is None else
               "Mark it done once to start counting." if item["done_at_h"] is None else
               "The machine's hours are not known." if hours is None else
               "The hour counter is lower than at the last service. Mark it done again." if reset else None)
        service.append(item | {"hours_since": None if reset else since, "hours_left": left,
                               "due": None if left is None else left <= 0, "why": why})
        if left is not None and left <= 0:
            say("info", "service_" + item["id"], f"{item['label']} is due.",
                f"{since:g} job hours since it was last done. Your interval is {item['every_h']:g}.",
                "Do it with the machine off, then mark it done.", "owner", "Your setting")

    messages.sort(key=lambda m: _LEVELS.index(m["level"]))
    return {"unix": round(now, 1), "level": messages[0]["level"] if messages else "unknown" if value is None else "none",
            "summary": messages[0]["title"] if messages else
            "The water temperature is unknown." if value is None else "No warning from the checks that could run.",
            "messages": messages, "not_checked": skipped,
            "water": {"c": value, "why_unknown": why if value is None else None, "limits": limits},
            "dew_point": dew, "job_hours": hours, "service": service, "note": NOTE}


# -------------------------------------------------------------------- storage

def from_state(state):
    """observe() arguments from GET /state, or from live_sensors.Monitor.snapshot()."""
    state = state if isinstance(state, dict) else {}
    sensors = state.get("sensors") if isinstance(state.get("sensors"), dict) else {}
    hours = sensors.get("laser_hours")
    usable = isinstance(hours, dict) and hours.get("stale") is False
    alarms = [item for key in ("faults", "fault_details") if isinstance(state.get(key), list)
              for item in state[key] if isinstance(item, dict)]
    return {"water": sensors.get("water_c"), "job": state.get("job"),
            "hours": hours.get("value") if usable else None, "alarms": alarms}


class TubeCare:
    """Owner settings, the last room reading, service items and recent water readings."""

    def __init__(self, folder, clock=time.time):
        self.path, self.clock, self.lock = Path(folder) / "tubecare.json", clock, threading.RLock()
        self.samples = deque(maxlen=KEEP)          # in memory only

    def _load(self):
        saved = load_json(self.path, "The tube care settings")
        if saved is None:
            return {"settings": dict(DEFAULTS), "room": None, "services": []}
        try:
            return {"settings": DEFAULTS | check_settings(saved["settings"]), "room": saved["room"],
                    "services": [self._item(item) for item in saved["services"]]}
        except (KeyError, TypeError, ValueError):
            raise TubeCareError("The tube care settings cannot be read. The file was left as it is.") from None

    @staticmethod
    def _item(raw):
        label = raw["label"]
        if (not isinstance(label, str) or not label.strip() or len(label) > 80 or not label.isprintable()
                or not re.fullmatch("[0-9a-f]{8}", raw["id"])):
            raise TubeCareError("Service name: enter up to 80 characters.")
        return {"id": raw["id"], "label": label.strip(),
                "every_h": None if raw["every_h"] in (None, "") else
                _entry(raw["every_h"], "Service interval", 0.1, 100_000),
                "done_at_h": None if raw["done_at_h"] is None else _entry(raw["done_at_h"], "Hours", 0, 1e7),
                "done_unix": raw["done_unix"]}

    def settings(self):
        with self.lock:
            data = self._load()
        return {"values": data["settings"], "room": data["room"], "services": data["services"],
                "fields": [{"key": key, "label": label, "unit": unit, "low": low, "high": high, "hint": hint,
                            "set": data["settings"][key] is not None}
                           for key, label, unit, low, high, hint in FIELDS]}

    def save_settings(self, changes):
        changes = check_settings(changes)
        with self.lock:
            data = self._load()
            merged = data["settings"] | changes
            low, high = (stated if merged[key] is None else merged[key] for key, stated in
                         (("water_low_c", MANUAL_LOW), ("water_high_c", MANUAL_HIGH)))
            if low >= high:
                raise TubeCareError("The lowest water temperature must be below the highest.")
            save_json(self.path, data | {"settings": merged})
            return self.settings()

    def set_room(self, temp_c, humidity_pct, source="typed"):
        """Keep one room reading with its time. source is typed or sensor."""
        if source not in ("typed", "sensor"):
            raise TubeCareError("The room reading must be typed or from a sensor.")
        dew_point(temp_c, humidity_pct)                       # checks both numbers
        room = {"temp_c": float(temp_c), "humidity_pct": float(humidity_pct),
                "unix": round(self.clock()), "source": source}
        with self.lock:
            save_json(self.path, self._load() | {"room": room})
        return room

    def set_service(self, label, every_h, service_id=None):
        """Add a reminder, or change one. A blank interval gives no reminder."""
        with self.lock:
            data = self._load()
            old = next((s for s in data["services"] if s["id"] == service_id), None)
            if service_id is not None and old is None:
                raise TubeCareError("There is no such service item.")
            if old is None and len(data["services"]) >= MAX_SERVICES:
                raise TubeCareError(f"Use at most {MAX_SERVICES} service items.")
            item = self._item((old or {"id": secrets.token_hex(4), "done_at_h": None, "done_unix": None})
                              | {"label": label, "every_h": every_h})
            rest = [item if s is old else s for s in data["services"]]
            save_json(self.path, data | {"services": rest if old else rest + [item]})
            return item

    def service_done(self, service_id, hours):
        """Record a service at this value of the machine's hour counter."""
        with self.lock:
            data = self._load()
            for item in data["services"]:
                if item["id"] == service_id:
                    item["done_at_h"], item["done_unix"] = _entry(hours, "Hours", 0, 1e7), round(self.clock())
                    save_json(self.path, data)
                    return item
        raise TubeCareError("There is no such service item.")

    def remove_service(self, service_id):
        with self.lock:
            data = self._load()
            rest = [s for s in data["services"] if s["id"] != service_id]
            if len(rest) == len(data["services"]):
                raise TubeCareError("There is no such service item.")
            save_json(self.path, data | {"services": rest})
        return {"removed": service_id}

    def observe(self, water=None, job=None, hours=None, alarms=(), room=None):
        """Remember this reading and return the report. room overrides the saved one."""
        with self.lock:
            now, data = self.clock(), self._load()
            if self.samples and self.samples[-1][0] > now + 1:
                self.samples.clear()                          # the clock was set back
            report = evaluate(now=now, water=water, job=job, hours=hours, alarms=alarms,
                              room=data["room"] if room is None else room, settings=data["settings"],
                              services=data["services"], samples=self.samples)
            if report["water"]["c"] is not None:
                at, owner = now - water["age_s"], _firing(job)
                last = self.samples[-1] if self.samples else None
                if last is None or at - last[0] >= SPACING or at > last[0] and owner != last[2]:
                    self.samples.append((at, report["water"]["c"], owner))
            return report

    def observe_state(self, state):
        return self.observe(**from_state(state))
