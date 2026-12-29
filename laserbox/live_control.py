"""Connects the live driver to the dashboard interface (docs/LIVE_API.md).

History keeps the last jobs and their bed photos. Controller answers the
dashboard from values the driver already holds. Neither can start a job except
through the driver's own gate (live_start.py), and a failing photo or a full
disk never stops a job.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import threading
import time

from .connect.device import Offline, request
from .live_api import Refused, Unsupported
from .live_job import convert
from .live_motion import MotionError
from .live_sensors import cooling, exhaust
from .live_start import safety_problem
from .paths import private_folder, write_private

KEEP_JOBS, KEEP_BYTES = 50, 200_000_000
PHOTO_LIMIT = 12 * 1024 * 1024
JOB_ID = re.compile(r"[A-Z0-9]{4}")
OWNER = "dashboard"


def bed_photo(machine, port=8329, timeout=4.0):
    """The raw sensor JPEG, or None. Never raises."""
    try:
        data = request(machine.host, port, "GET", "/snap?stream=0", source=machine.source, timeout=timeout,
                       limit=PHOTO_LIMIT)
    except Offline:
        return None
    return data if data[:2] == b"\xff\xd8" and data.rstrip(b"\0")[-2:] == b"\xff\xd9" else None


class History:
    """One private folder per job: job.json, program.nc, before.jpg, after.jpg."""

    def __init__(self, folder, photo=lambda: None, log=lambda text: None):
        self.folder, self.photo, self.log = Path(folder), photo, log
        self.lock = threading.Lock()
        self.records = {}                    # id -> record, oldest first
        private_folder(self.folder)
        found = []
        for path in self.folder.iterdir():
            if JOB_ID.fullmatch(path.name) and not path.is_symlink():
                try:
                    record = json.loads((path / "job.json").read_text("utf-8"))
                    if record["id"] == path.name:
                        found.append((float(record["sent_unix"]), record))
                except (OSError, ValueError, KeyError, TypeError):
                    continue                 # left alone, not deleted
        for _, record in sorted(found, key=lambda item: item[0]):
            if record.get("outcome") is None:
                record.update(outcome="unknown", message="The driver stopped before the end was seen.")
            self.records[record["id"]] = record

    def _write(self, job_id, name, data):
        write_private(self.folder / job_id / name, data)

    def _safely(self, what, work):
        try:
            return work()
        except OSError as exc:
            self.log(f"job history: {what} not saved ({exc})")
            return None

    def add(self, record, text):
        def work():
            self._write(record["id"], "program.nc", text.encode("utf-8"))
            record["can_resend"] = True
        self._safely("program", work)
        with self.lock:
            self.records[record["id"]] = record
        self.save(record)
        self._safely("clean-up", self._prune)

    def save(self, record):
        self._safely("record", lambda: self._write(
            record["id"], "job.json", json.dumps(record).encode("utf-8")))

    def take(self, record, which):
        data = self.photo()
        if data:
            def work():
                self._write(record["id"], which + ".jpg", data)
                record[which + "_unix"] = time.time()
                self.save(record)
            self._safely("photo", work)

    def _prune(self):
        """Remove the oldest jobs beyond the limits. Only folders listed here."""
        with self.lock:
            sizes = {k: sum(f.stat().st_size for f in (self.folder / k).glob("*") if f.is_file())
                     for k in self.records}
            while len(self.records) > 1 and (len(self.records) > KEEP_JOBS or sum(sizes.values()) > KEEP_BYTES):
                oldest = next(iter(self.records))
                shutil.rmtree(self.folder / oldest)
                del self.records[oldest], sizes[oldest]

    def listing(self):
        with self.lock:
            return [dict(r) for r in reversed(self.records.values())]

    def get(self, job_id):
        with self.lock:
            return self.records.get(job_id)

    def last_thickness(self):
        """Of the latest job, also from before a restart. Only ever a suggestion."""
        with self.lock:
            found = next(reversed(self.records.values()), None)
        value = found and found.get("thickness_mm")
        return value if type(value) in (int, float) else None

    def read(self, job_id, name):
        if self.get(job_id) is None:
            return None
        try:
            return (self.folder / job_id / name).read_bytes()
        except OSError:
            return None


class Controller:
    """See "Controller" in docs/LIVE_API.md. Methods may run in several threads."""

    def __init__(self, driver, history):
        self.driver, self.history = driver, history
        self.shown = (None, None)            # the last outline, by job

    # -- reading. None of these wait for the machine or for Driver.lock.

    def state(self):
        driver = self.driver
        seen = driver.sensors()
        phase, record = None if driver.checking else driver.phase, driver.record
        job = None
        if phase and record:
            began = record["started_unix"]
            job = {**record, "phase": phase, "stopping": driver.stopping, "progress_pct": driver.progress,
                   "elapsed_s": max(0.0, time.time() - began) if began else None}
        elif record and record["outcome"] is None:
            record = None
        state = (seen.get("sensors") or {}).get("state") or {}
        age = driver.thickness_at
        return {
            "machine": {"online": seen.get("online"), "state": seen.get("state"),
                        "message": None if seen.get("online") else (seen.get("connection") or {}).get("reason"),
                        "age_s": state.get("age_s")},
            "lightburn_connected": driver.lightburn,
            "job": job,
            "last_job": driver.last if phase else record,
            "thickness": {"mm": driver.thickness, "source": driver.thickness_from,
                          "age_s": None if age is None else time.monotonic() - age,
                          "last_mm": self.history.last_thickness()},
            "sensors": seen.get("sensors") or {},
            "faults": seen.get("fault_details") or [],
            "attended_start": self._start(seen, job),
            "exhaust": exhaust(seen, driver.running_s() if job else None),
            "cooling": cooling(seen),
            "head": self._head_state(),
            "can": ["thickness"] + (["measure", "home", "jog"] if driver.motion else []),
        }

    def _head_state(self):
        driver = self.driver
        place = driver.motion.position() if driver.motion else None
        return {"x": place.x if place else None, "y": place.y if place else None,
                "moving": bool(place and place.moving or driver.measuring), "allowed": driver.permit.on()}

    def _start(self, seen, job):
        gate = self.driver.gate.status(OWNER)
        armed = gate["armed"] and gate["yours"]
        why = safety_problem(seen)
        if not why and gate["phase"]:
            why = "A start is already in progress."
        if not why and armed:
            why = gate["blocked"]
        return {"available": seen.get("online") is True, "armed": armed,
                "expires_in_s": gate["armed_seconds"] if armed else None,
                "countdown_s": gate["countdown"], "blocked_reason": why}

    def events(self, since):
        return self.driver.events(since)

    def attending(self):
        self.driver.gate.touch(OWNER)
        self.driver.permit.touch(OWNER)

    def jobs(self):
        driver = self.driver
        active = driver.job_id if driver.phase and not driver.checking else None
        return [{**r, "phase": driver.phase, "stopping": driver.stopping} if r["id"] == active else r
                for r in self.history.listing()]

    def outline(self, job_id):
        if self.shown[0] != job_id:
            record, text = self.history.get(job_id), self.history.read(job_id, "program.nc")
            if record is None or text is None:
                return None
            self.shown = job_id, convert(text.decode("utf-8"), record["thickness_mm"]).outline()
        return self.shown[1]

    def photo(self, job_id, which):
        return self.history.read(job_id, which + ".jpg") if which in ("before", "after") else None

    # -- asking

    def action(self, name, params):
        driver, gate = self.driver, self.driver.gate
        if name == "stop":
            return ("Stop requested. It is confirmed only when the Laserbox reports idle." if driver.stop() else
                    "No job of this driver is active. Stop is sent anyway if the Laserbox is not idle.")
        if name == "pause":
            sent, text = driver.pause()
            if not sent:
                raise Refused(text)
            return text
        if name == "thickness":
            if driver.busy:
                raise Refused("A job is active. Its height is already set.", code="busy")
            driver.set_thickness(params["mm"], params.get("source") or "set")
            return f"Material thickness is {params['mm']:g} mm."
        if name == "arm_start":
            gate.arm(OWNER, lease=5)
            return "Start from this page is allowed for 15 minutes. Stay at the Laserbox."
        if name == "disarm_start":
            gate.disarm()
            return "Start from this page is off."
        if name == "start":
            gate.request(params["job"], OWNER)
            return "Starting in 5 seconds. Press Stop to cancel."
        if name == "retire":
            if not driver.retire():
                raise Refused("A job is active or the head is moving.", code="busy")
            return "The driver takes no more jobs."
        if not driver.motion:
            raise Unsupported()
        try:
            if name == "allow_move":         # the page must ask whether the bed is clear first
                driver.allow_moves(OWNER, lease=5)
                return "Moving the head from this page is allowed for 10 minutes. Stay at the Laserbox."
            if name == "end_move":
                driver.end_moves("Switched off.")
                return "Moving the head is off."
        except MotionError as exc:
            raise Refused(str(exc), code="blocked") from exc
        if name == "home":
            return self._move(driver.home, "Homing.")
        if name == "jog":
            return self._move(lambda ticket: driver.move(lambda last: driver.motion.jog(
                params["dx"], params["dy"], path_clear=True, last=last), ticket), "Moving.")
        if name == "measure":
            return self._move(driver.measure, "Measuring at the middle of the bed. The result appears under Messages.")
        raise Unsupported()

    def _move(self, work, answer):
        """Refuse at once what can be refused. The rest is told through the messages."""
        driver, ticket = self.driver, self.driver.tickets
        why = driver.move_refusal(ticket)
        if why:
            raise Refused(why, code="busy" if driver.busy else "blocked")

        def run():
            try:
                work(ticket)
            except MotionError as exc:
                driver.say(str(exc), None, "warning")
            except Exception as exc:
                driver.say(f"The head could not be moved ({type(exc).__name__}). Look at the Laserbox.",
                           None, "warning")
        threading.Thread(target=run, name="Dashboard move", daemon=True).start()
        return answer

    def submit(self, name, text):
        return self._send(text, "dashboard", str(name)[:120] or None)

    def resend(self, job_id):
        record, text = self.history.get(job_id), self.history.read(job_id, "program.nc")
        if record is None or text is None:
            return None
        return self._send(text.decode("utf-8"), "resend", record.get("name"), dark=record["kind"] == "outline")

    def _send(self, text, source, name, dark=False):
        if self.driver.busy:
            raise Refused("The Laserbox is still busy with the previous job.", code="busy")
        self.driver.submit(text, dark=dark, source=source, name=name)
        return self.driver.job_id
