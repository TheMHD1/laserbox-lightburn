"""LightBurn driver that sends real jobs to the original Laserbox MLP over USB.

LightBurn connects to a loopback GRBL port. A complete program is checked,
converted to the machine's own job format and uploaded the way the vendor app
does it. The machine then waits for its physical button. An owner standing at
the machine can also switch on a short attended start (live_start.py), which
refuses unless the lid is known to be closed. Only the button resumes a paused
job. Home, jog and measuring stay off until the owner types $MOVE, and never fire.

Raw GRBL is never forwarded. The controller uses negative coordinates and its
queued moves ignore a late M5 (analysis/mcu/stock_controls/interop.md).
"""
from __future__ import annotations

import argparse
from collections import deque
import errno
import json
import math
import re
import select
import socket
import socketserver
import sys
import threading
import time
from urllib.parse import urlencode
import uuid

from . import live_api, live_control, paths
from .binding import frame_done, load_binding, profile_of, trust_of
from .connect.device import DEVICE, Offline, OwnPort, WrongMachine, difference, identity, request
from .connect.link import Finder
from .connect.receiver import OK, program_end
from .job_bundle import build_job_bundle, validate_upload_metadata
from .live_job import HEIGHT, MAX_THICKNESS, WIDTH, Job, JobError, convert, laser_off
from .live_motion import HeadBusy, Motion, MotionError, MovePermission, read_move
from .live_sensors import Monitor, cancel_measure, cooling, exhaust, measure_thickness, preflight
from .live_start import DEFAULT_MINUTES, AttendedStart, StartRefused, new_job_id, safety_problem
from .preview import MAX_BYTES, MAX_LINES
from .profiles import firmware_note

PORT = 20005
GREETING = b"Grbl 1.1h ['$' for help]\r\n"

READY = "P_ONLINE_READY_WORK"
ENDED = {"P_FINISH", "P_IDLE", "P_SLEEP"}
FAULTS = {"P_ERROR", "P_RESET"}
WAITING = 600.0          # seconds a job sent from the dashboard waits for the button
HOLD = 45.0              # longest wait for the head to come to rest before a job is sent
PREPARE = 60             # polls. A stop can be erased until a new job is ready, so ownership lasts this long
STOP_TIMEOUT = 2.0       # seconds for one stop or pause request, which is then repeated or reported
UNSURE = "STOP NOT CONFIRMED. Open the lid, or switch the Laserbox off. Stop is being sent again and again."
QUICK = .3               # part of the polling interval used while something is about to change
CANCELLED = "Cancelled. Nothing was sent to the Laserbox."
JOG_WAIT = 20.0          # longest wait of a jog behind the one before it
RECONNECT = 1.0          # seconds after connecting in which a Stop is LightBurn's own greeting
FRAME_ONLY = ("This model was never tried with this driver, so only Frame works for now, with the laser off. "
              "When a frame was right, type this in a terminal: laserbox unlock")

ADVICE = (               # one next step for reasons that come from other modules without one
    ("lid is open", "Close it, then try again."),
    ("not answering", "Check its power and the USB cable, then try again."),
    ("No answer", "Check its power and the USB cable, then try again."),
    ("not idle", "Wait until it is idle, then try again."),
    ("fault", "Look at the Laserbox. Most faults end only when it is switched off and on."),
    ("sensors are not reporting", "Check the USB cable, then open and close the lid once."),
    ("Measuring.", "Wait until that has ended, then try again."),
    ("too cold", "Let the water warm up, then try again."),
    ("too hot", "Let the water cool down, then try again."),
)


def with_advice(text):
    step = next((step for part, step in ADVICE if part in text and step not in text), None)
    return f"{text} {step}" if step and not re.search(r"\b(Press|Close|Wait|Check|Wake|Open)\b", text) else text


# ------------------------------------------------------------------- machine

class Declined(Offline):
    """The machine answered and did not accept the request."""


class Machine:
    """The few vendor requests this driver may make. The start request is in live_start."""

    def __init__(self, host=DEVICE, port=8080, source=None, find=None):
        """`find` is a connect.link.Finder: USB, or the network when USB is not there. Without
        one, as in the tests, the machine at `host` is used and only its model is checked."""
        self._host, self.port, self._source, self.find = host, port, source, find
        self.who = None                      # identity() of the machine that answered last
        self.mac = f"{uuid.getnode():012x}"

    @property
    def host(self):
        return self.find().device if self.find else self._host

    @property
    def source(self):
        return self.find().host if self.find else self._source

    def _call(self, method, path, body=None, timeout=5.0):
        return request(self.host, self.port, method, path, body, source=self.source, timeout=timeout)

    def _accepted(self, data, what):
        try:
            if str(json.loads(data).get("result")).lower() == "ok":
                return
        except (ValueError, AttributeError):
            pass
        raise Declined(f"The Laserbox refused the {what}: {data[:120]!r}")

    def verify(self):
        """Refuse any other machine, model or software than the one that was set up."""
        found = identity(self._call("GET", "/system?action=version_v2"))
        why = difference(found, self.find.bound()) if self.find else None
        if why:
            raise WrongMachine(why)
        self.who = found
        return found

    def trust(self):
        """"tested", "unlocked" or "frame-only", see binding.py. Unclear is "frame-only"."""
        return trust_of(self.who or self.verify(), load_binding(self.find.folder) if self.find else None)

    def status(self, timeout=5.0):
        try:
            sample = json.loads(self._call("GET", "/cnc/status", timeout=timeout))
            state = sample["STATUS"]
        except (ValueError, KeyError, TypeError) as exc:
            raise Offline("Unreadable machine status.") from exc
        if not isinstance(state, str) or not re.fullmatch(r"P_[A-Z_0-9]{1,45}", state):
            raise Offline("Unknown machine status.")
        return state, sample

    def progress(self):
        try:
            value = float(json.loads(self._call("GET", "/cnc/data?query=progress"))["progress"])
            return value if math.isfinite(value) and 0 <= value <= 1 else None
        except (ValueError, KeyError, TypeError, Offline):
            return None

    def upload(self, job: Job):
        """The last place before a job leaves, so the rule for untried models is kept here."""
        if not laser_off(job.gcode) and self.trust() == "frame-only":
            raise JobError(FRAME_ONLY)
        bundle = build_job_bundle(job.gcode, job_id=str(int(time.time() * 1000)))
        query = urlencode(validate_upload_metadata(bundle.job_id, pc_mac=self.mac))
        self._accepted(self._call("POST", "/cnc/data?" + query, bundle.zip_bytes, 120.0), "job")

    def pause(self):
        self._accepted(self._call("POST", "/cnc/data?action=pause", timeout=STOP_TIMEOUT), "pause")

    def stop(self):
        self._accepted(self._call("POST", "/cnc/data?action=stop", timeout=STOP_TIMEOUT), "stop")


# -------------------------------------------------------------------- driver

def quietly(log):
    """Logging must never raise. A full disk would otherwise end the thread that stops jobs."""
    def write(text):
        try:
            log(text)
        except Exception:
            pass
    return write


class Driver:
    """Owns at most one job from upload until the machine reports it ended."""

    def __init__(self, machine, *, poll=1.0, log=lambda text: None, monitor=None):
        """Without a live_sensors.Monitor nothing is known about the lid, so every
        attended start is refused. main() always supplies one, and `motion`."""
        self.machine, self.poll, self.log = machine, poll, quietly(log)
        self.lock = threading.RLock()
        self.gate = self.job_id = None
        self.wake = threading.Event()
        self.thickness = self.thickness_from = self.thickness_at = None
        self.record = self.last = None       # the present or latest job, and the one before
        self.progress = None                 # percent, as the machine reports it
        self.history = None                  # live_control.History
        self.lightburn = False               # connected now
        self.retired = False                 # takes no more jobs, see retire()
        self.words = threading.Lock()        # held only briefly, unlike self.lock
        self.heard_events, self.event_id = deque(maxlen=500), 0
        self.phase = None        # sending, preparing, waiting, running, paused
        self.outcome = None      # (word, message) for the last job
        self.stopping = False
        self.offline = 0
        self.messages = []
        self.monitor = monitor
        self.sensors = monitor.snapshot if monitor else dict
        self.motion = None       # live_motion.Motion, knows when the head is at rest
        self.permit = MovePermission(self.lid_problem, say=self.say)
        self.tickets = 0         # goes up when moves that were not sent yet must not be sent
        self.measuring = False
        self.attempt = None      # the job being checked. Nothing of it was sent yet
        self.unsent = self.claimed = False
        self.source = None       # who sent the present job
        self.air = "auto"        # auto follows LightBurn's layers. Never remembered
        self.fast = False        # the time-saving options of convert(), see analysis/live/speed.md
        self.choices = None      # file that keeps `fast` over a restart
        self.told = 0            # quarters of the job already announced in the Console
        self.on_machine = False  # the upload of the present job has begun
        self.seen_ready = self.started = False   # what the machine has shown of the present job
        self.accepted = self.ready_at = 0.0
        self.blind = 0           # readings that failed just before the machine was seen idle
        self.declined = None     # what the machine said when it did not take the job
        self.pause_began, self.paused_s = None, 0.0
        self.stopper, self.stopper_lock = None, threading.Lock()
        self.stop_again = threading.Event()
        self.gate = AttendedStart(machine, lambda: self.sensors(), self.stop, log=self._gate_says)
        self.gate.forbidden = self.start_problem

    @property
    def phase(self):
        return self._phase

    @phase.setter
    def phase(self, value):
        self._phase = value
        if self.gate:
            self.gate.job_waiting(self.job_id) if value == "waiting" else self.gate.job_gone()

    def note(self, text, code=None, level="info"):
        """For the log and the dashboard."""
        self.log(text)
        with self.words:
            self.event_id += 1
            self.heard_events.append({"id": self.event_id, "unix": time.time(), "level": level,
                                      "code": code, "text": text})

    def say(self, text, code=None, level="info"):
        """The same, and also for LightBurn's Console."""
        self.note(text, code, level)
        with self.words:
            self.messages = (self.messages + [text])[-20:]

    def _gate_says(self, text):
        for start, code in (("Attended start is ON", "start_armed"), ("Attended start is OFF", "start_disarmed"),
                            ("Starting job", "start_countdown")):
            if text.startswith(start):
                return self.say(text, code)
        if text.startswith("Started."):      # the gate has just read P_WORKING
            self._began()
        self.say(text)

    def events(self, since):
        with self.words:
            kept = list(self.heard_events)
        return {"events": [e for e in kept if e["id"] > since],
                "missed": bool(kept) and since > 0 and kept[0]["id"] > since + 1}

    def take_messages(self):
        with self.words:
            found, self.messages = self.messages, []
            return found

    def set_thickness(self, mm, source="set"):
        self.thickness, self.thickness_from, self.thickness_at = mm, source, time.monotonic()

    def retire(self):
        """Take no more jobs, so that the driver can be replaced. False while busy."""
        with self.lock:
            moving = self.measuring or self.motion is not None and self.motion.position().moving
            self.retired = not self.busy and not moving
            return self.retired

    @property
    def busy(self):
        return self.phase is not None

    @property
    def checking(self):
        """A job is being checked. `record` and `job_id` still belong to the one before."""
        return self.attempt is not None

    def busy_text(self):
        if self.phase in ("sending", "preparing", "waiting"):
            return "The previous job has not started yet. Press Stop to cancel it, then try again."
        return "The Laserbox is still busy with the previous job. Wait for its end, or press Stop."

    def foreign_job(self):
        """True if the machine works on, or waits with, a job that this driver does not follow."""
        return not self.busy and self.sensors().get("state") in ("P_ONLINE_BEGIN", READY, "P_WORKING", "P_HUNG")

    def head_busy(self):
        """Why the head must not be moved directly now, or None."""
        return "The Laserbox is busy with a job." if self.busy and not self.unsent else self.gate.blocks_upload()

    # -- sending a job

    def submit(self, text, *, dark=False, source="lightburn", name=None):
        """Check everything that can be checked, then hand the job to a worker.

        Raises JobError when it is refused. A head that is still returning from
        the last job is no reason to refuse: the worker waits for it.
        """
        return self._try(self._begin(source), text, dark, source, name)

    def submit_soon(self, text, *, dark=False, source="lightburn"):
        """The same in the background, so that Stop works meanwhile. See `outcome`."""
        mine = self._begin(source)

        def work():
            try:
                self._try(mine, text, dark, source, None)
            except JobError:
                pass                         # told through outcome
            except Exception as exc:
                self.log(f"job check: {type(exc).__name__}: {exc}")
        threading.Thread(target=work, name="Laserbox check", daemon=True).start()

    def _begin(self, source):
        with self.lock:
            if self.busy:
                raise JobError(self.busy_text())
            if self.retired:
                raise JobError("The driver is being replaced. Send the job again in a moment.")
            blocked = self.gate.blocks_upload()
            if blocked:
                raise JobError(blocked)
            if self.thickness is None:
                last = self.history.last_thickness() if self.history else None
                raise JobError("Set the material thickness first. " + (
                    f"Last time it was {last:g} mm. If that is still right, type $T={last:g} in the Console, "
                    "then press Start again." if last is not None else
                    "Type $T=3 in the Console for 3 mm, then press Start again."))
            self.attempt = mine = object()
            self.unsent, self.claimed, self.source = True, False, source
            self.on_machine = self.seen_ready = self.started = False
            self.pause_began, self.paused_s = None, 0.0
            self.blind, self.declined = 0, None
            self.phase, self.outcome, self.stopping, self.offline = "sending", None, False, 0
            self.wake.clear()
            return mine

    def _try(self, mine, *job):
        try:
            return self._prepare(mine, *job)
        except Exception as exc:
            text = str(exc) if isinstance(exc, JobError) else "The driver could not check this job. See its log."
            with self.lock:
                if self.attempt is mine:
                    self.attempt, self.unsent = None, False
                    self.outcome, self.phase = ("refused", text), None
            raise

    def _prepare(self, mine, text, dark, source, name):
        thickness, fast = self.thickness, self.fast
        job = convert(text, thickness, air=self.air, air_per_layer=True,
                      fast_travel=fast, fast_gaps=fast, trim_overscan=fast)
        if self.attempt is not mine:         # Stop came during a long conversion
            raise JobError(CANCELLED)
        if dark and job.fires:
            raise JobError("A frame must not use the laser.")
        notes, held = list(job.warnings) + self._ready(), False
        if not laser_off(job.gcode) and self._trust() == "frame-only":
            raise JobError(FRAME_ONLY)
        claimed = False
        try:
            claimed = self._claim()
        except HeadBusy:
            held = True
        with self.lock:
            if self.attempt is not mine:     # Stop came first
                if claimed:
                    self.motion.release(used=False)
                raise JobError(CANCELLED)
            self.attempt, self.claimed, self.unsent = None, claimed, held
            self.job_id = new_job_id()
            while self.history and self.history.get(self.job_id):
                self.job_id = new_job_id()
            if self.record:
                self.last = self.record
            self.progress, self.told = None, 0
            self.record = {
                "id": self.job_id, "name": name, "source": source, "bounds": list(job.bounds),
                "kind": "outline" if not job.fires else "engrave" if job.raster and not job.cuts else "cut",
                "thickness_mm": thickness, "air": job.air, "peak_power_pct": job.peak_power / 10,
                "peak_speed_mm_s": job.peak_feed / 60, "sent_unix": time.time(), "started_unix": None,
                "duration_s": None, "outcome": None, "message": None, "before_unix": None,
                "after_unix": None, "can_resend": False}
            log = self.monitor.events() if self.monitor else []
            self.heard = log[-1]["id"] if log else 0
            self.say("Sending " + job.summary(thickness) + (", fast options on" if fast else ""), "job_sending")
            for note in notes:
                self.say("Note: " + note)
        self.permit.end("A job is being sent.")
        threading.Thread(target=self._run, args=(job, text, held), name="Laserbox job", daemon=True).start()
        return job

    def _ready(self):
        """Refuse unless the machine is idle and nothing speaks against a job. Returns notes."""
        notes = []
        if self.monitor:
            found = preflight(self.sensors())
            if found["block"]:
                raise JobError(with_advice(" ".join(found["block"])))
            notes = found["warn"]
        try:
            self.machine.verify()
            state, _ = self.machine.status()
        except Offline as exc:
            raise JobError(with_advice(str(exc))) from exc
        if state == "P_SLEEP":
            raise JobError("The Laserbox is asleep. Wake it at the machine, then press Start again.")
        if state not in ("P_IDLE", "P_FINISH"):
            raise JobError(with_advice(f"The Laserbox is not idle ({state})."))
        return notes

    def _trust(self):
        try:
            return self.machine.trust()
        except Offline:
            return "frame-only"

    def start_problem(self):
        """Why the waiting job must not be started from the computer, or None."""
        if self._trust() == "frame-only" and not (self.record and self.record["kind"] == "outline"):
            return FRAME_ONLY
        return None

    def _claim(self):
        """Keep this the last check. The machine reports idle while the head still
        returns from the last job, and drops job lines that arrive then. True if the
        head must be released again."""
        if self.motion:
            try:
                self.motion.claim()
            except HeadBusy:
                raise
            except MotionError as exc:
                raise JobError(with_advice(str(exc))) from exc
        return self.motion is not None

    def _unclaim(self, used=True):
        if self.claimed:
            self.claimed = False
            self.motion.release() if used else self.motion.release(used=False)

    def _hold(self):
        """Wait for the head to come to rest. False if the job was cancelled or refused."""
        self.say("The head is still returning from the last job. This job is sent as soon as it is at rest. "
                 "Press Stop to cancel it.")
        until = time.monotonic() + HOLD
        while True:
            self.wake.wait(min(.5, self.poll))
            self.wake.clear()
            if self.stopping:
                self._finish("cancelled", CANCELLED)
                return False
            try:
                if self.motion.restless() and time.monotonic() < until:
                    continue
                self._ready()
                self.claimed, self.unsent = self._claim(), False
                return True
            except HeadBusy as exc:
                if time.monotonic() < until:
                    continue
                why = f"{exc} Look at the Laserbox, then press Start again."
            except JobError as exc:
                why = str(exc)
            self._finish("refused", why)
            return False

    # -- the owner's choices

    def load_choices(self, path):
        """Anything but a clear yes means off."""
        self.choices = path
        try:
            self.fast = json.loads(path.read_bytes())["fast"] is True
        except (OSError, ValueError, KeyError, TypeError):
            self.fast = False

    def set_fast(self, on):
        """Returns the sentence for the owner."""
        self.fast, kept = on, False
        try:
            if self.choices:
                paths.write_private(self.choices, json.dumps({"fast": on}))
                kept = True
        except OSError as exc:
            self.log(f"choices not saved: {exc}")
        return self.fast_text() + ("" if kept else " This could not be saved and is off after a restart." if on else
                                   " This could not be saved. Check it after a restart.")

    def fast_text(self):
        return ("Fast options are ON. On a tested machine the head slipped sideways in a long job and ruined it. "
                "Use $FAST=0 for real work."
                if self.fast else "Fast options are OFF. $FAST=1 switches them on.")

    def air_text(self):
        return "Air assist is " + {
            "auto": "AUTO. It follows the Air switch of each LightBurn layer.",
            "on": "ON for every job.", "off": "OFF for every job. Flames are more likely."}[self.air]

    # -- moving the head without a job

    def lid_problem(self):
        """Why the head must not move now, or None. Unknown is a reason."""
        try:
            seen = self.sensors()
            why = safety_problem(seen)
        except Exception as exc:
            return f"The sensors could not be read ({exc})."
        if why and seen.get("fresh") is True and not seen.get("faults") and seen.get("lid") != "open":
            return "The lid state is unknown. Open and close the lid once, then type $MOVE again."
        return with_advice(why) if why else None

    def allow_moves(self, owner, minutes=MovePermission.MINUTES, *, lease=None):
        if not self.motion:
            raise MotionError("This driver cannot move the head.")
        if self.busy:
            raise MotionError(self.busy_text())
        if self._trust() == "frame-only":
            raise MotionError(FRAME_ONLY)
        self.permit.allow(owner, minutes, lease=lease)

    def end_moves(self, reason, owner=None):
        """Withdraw the permission and stop a move. True if the head was moving."""
        self.permit.end(reason, owner)
        return self.cancel_moves()

    def cancel_moves(self):
        with self.words:
            self.tickets += 1                # first, for a move that is still being checked
        if not self.motion or self.claimed:  # a job has the head. Only its own stop may touch it
            return False
        moving = self.motion.position().homing
        if moving:
            self.say("Homing cannot be stopped from here. Switch the Laserbox off if anything looks wrong.")
        try:
            moving |= self.motion.halt()
            if self.measuring:
                moving = True
                self.say("Cancelling the measurement. The head finishes its present move first.")
                cancel_measure(self.machine)
        except (MotionError, Offline) as exc:
            self.say(str(exc), "stop_unconfirmed", "fault")
            return True
        return moving

    def move_refusal(self, ticket):
        if self.busy:
            return self.busy_text()
        if self.retired:
            return "The driver is being replaced. Try again in a moment."
        if ticket != self.tickets:
            return "Cancelled. The head was not moved."
        return self.permit.refusal()

    def move(self, act, ticket):
        """Carry out act(last) with live_motion. A jog waits for the one before it."""
        if not self.motion:
            raise MotionError("This driver cannot move the head.")
        until = time.monotonic() + JOG_WAIT
        while True:
            why = self.move_refusal(ticket)
            if why:
                raise MotionError(why)
            try:
                return act(lambda: self.move_refusal(ticket))
            except HeadBusy:
                if time.monotonic() > until:
                    raise
            time.sleep(.1)

    def home(self, ticket):
        """Returns when the head is home, as GRBL does."""
        self.move(lambda last: self.motion.home(last=last), ticket)
        self.say("Homing, laser off.")
        while (place := self.motion.update()).homing:
            time.sleep(min(.5, self.poll))
        if not place.known:
            raise MotionError(place.note)

    def measure(self, ticket, x=WIDTH / 2, y=HEIGHT / 2):
        """Run the machine's own thickness measurement at one point and use the result."""
        if not (15 <= x <= WIDTH - 15 and 15 <= y <= HEIGHT - 15):
            raise MotionError("Measure at least 15 mm away from the edge of the bed.")
        self.move(lambda last: self.motion.claim("Measuring."), ticket)
        used, self.measuring = False, True   # first, so that a Stop from here on also cancels it
        try:
            why = self.move_refusal(ticket)
            if why:
                raise MotionError(why)
            used = True
            self.say(f"Measuring at X{x:g} Y{y:g}. The head moves and a red pointer lights. This can take a minute.")
            found = measure_thickness(self.machine, x - 5, y - 5, 10, 10, snapshot=self.sensors())
            if ticket != self.tickets:
                raise MotionError("The measurement was cancelled. The thickness was not changed.")
            if found.mm is None:
                raise MotionError(f"Not measured. {found.reason} Set the thickness with $T=3 instead.")
            self.set_thickness(round(found.mm, 2), "measured")
        finally:
            self.measuring = False
            if used:
                self.motion.release("The measurement has ended. Waiting for the head to home.")
            else:
                self.motion.release(used=False)
        text = f"Measured {found.mm:.2f} mm at X{x:g} Y{y:g}. The thickness is set to this. Check it with calipers."
        self.say(text)

    # -- pause and stop

    def pause(self):
        """Ask the machine, not the last reading: it may have started a moment ago.
        Returns (sent, sentence for the owner)."""
        sent, level = False, "info"
        try:
            state, _ = self.machine.status(STOP_TIMEOUT)
            if state == "P_HUNG":
                text = "Already paused. Close the lid and press the button on the Laserbox to continue."
            elif state == READY:
                text = "Not paused, because the job has not started. Press Stop to cancel it."
            elif state in ENDED:
                text = "No job is running."
            elif state != "P_WORKING":
                text = f"Not paused. The Laserbox reports {state}. Press Stop, or open the lid."
            elif self.stopping and self.busy or self._stopping_now():
                text = "Not paused. Stop was already requested, and a pause could replace it."
            else:
                self.machine.pause()
                sent, text = True, "Pause requested. Press the button on the Laserbox to continue."
        except Offline as exc:
            text, level = f"PAUSE NOT CONFIRMED. Open the lid. {exc}", "fault"
        self.say(text, "stop_unconfirmed" if level == "fault" else None, level)
        return sent, text

    def stop(self):
        """Stop whatever is going on. True if this driver was doing anything.

        The request leaves at once from its own thread, also when no job is held
        here, unless the machine was just read as idle.
        """
        try:
            self.gate.cancel()   # first, so that a countdown cannot send its start
        finally:
            with self.lock:
                busy, unsent = self.busy, self.checking
                self.stopping = busy
                if self.attempt:             # still being checked, so it simply ends here
                    self.attempt, self.unsent = None, False
                    self.outcome, self.phase = ("stopped", CANCELLED), None
            self.wake.set()
            self._send_stops()
            if unsent:
                self.say(CANCELLED, "job_cancelled")
        return self.end_moves("Stop was pressed.") or busy

    def _stopping_now(self):
        return self.stopper is not None and self.stopper.is_alive()

    def _send_stops(self):
        with self.stopper_lock:
            self.stop_again.set()
            if not self._stopping_now():
                self.stopper = threading.Thread(target=self._stops, name="Laserbox stop", daemon=True)
                self.stopper.start()

    def _stops(self):
        """Repeat Stop until the job is over, or until a machine without our job is idle."""
        told = unsure = False
        strays = 0                           # rounds without a job of ours
        while True:
            self.stop_again.clear()
            wait, held, pending = self.poll, self.busy, self.stopping
            try:
                if held and not pending:
                    return                   # a new job, which nobody asked to stop
                if held and not self.on_machine:
                    wait = min(.1, self.poll)        # nothing was sent yet, so it just ends
                elif held:
                    self.machine.stop()
                else:
                    state, strays = self.machine.status(STOP_TIMEOUT)[0], strays + 1
                    if state in ENDED or strays > 1 and state in FAULTS or self.busy:
                        return
                    if not told:
                        told = True
                        self.say(f"Stop requested. The Laserbox reports {state}.")
                    self.machine.stop()
            except Exception as exc:         # nothing may end this thread before the job has
                self.log(f"stop: {exc}")
                strays += not held
                if not unsure:
                    unsure = True
                    self.say(UNSURE if held else "The Laserbox does not answer, so Stop did not reach it. "
                             "If anything moves, open the lid or switch it off.",
                             "stop_unconfirmed" if held else None, "fault" if held else "warning")
                if not held and strays > 10:
                    return                   # most likely switched off
            self.stop_again.wait(wait)

    def _finish(self, word, message, used=True):
        code, level = {"ended": ("job_finished", "info"), "fault": ("fault", "fault"),
                       "stopped": ("job_stopped", "info"), "unknown": (None, "warning")}.get(
                           word, ("job_cancelled", "info"))
        record, now = self.record, time.time()
        if record["started_unix"]:
            self.say(exhaust(self.sensors(), self.running_s())["text"])
        # A refusal reaches LightBurn as an error that carries the same sentence.
        (self.note if word == "refused" else self.say)(message, code, level)
        record.update(outcome={"refused": "cancelled"}.get(word, word), message=message,
                      duration_s=now - record["started_unix"] if record["started_unix"] else None)
        self._unclaim(used)
        if word == "ended" and record["kind"] == "outline":
            self._frame_done()
        with self.lock:
            self.unsent = self.on_machine = False
            self.outcome, self.phase = (word, message), None
        try:
            if self.history and self.history.get(record["id"]):
                self.history.save(record)
                if record["started_unix"]:
                    threading.Thread(target=self._photo_after, args=(record,), daemon=True).start()
        except Exception as exc:
            self.log(f"job history: {type(exc).__name__}: {exc}")

    def _frame_done(self):
        """On a model that was never tried this is the first half of `laserbox unlock`."""
        try:
            if self.machine.find and self.machine.trust() == "frame-only":
                frame_done(self.machine.find.folder)
                self.say("The frame has ended. If the head followed your outline and nothing looked or sounded wrong, "
                         "type this in a terminal to allow the laser: laserbox unlock")
        except Exception as exc:
            self.log(f"frame not noted: {type(exc).__name__}: {exc}")

    def _photo_after(self, record, wait=60.0):
        """Once the head is out of the picture, unless another job came first."""
        end = time.monotonic() + wait
        while self.motion and not self.motion.position().known:
            if time.monotonic() > end or self.busy:
                return
            time.sleep(.5)
        if not self.busy:
            self.history.take(record, "after")

    def _run(self, job, text, held):
        try:
            if held and not self._hold():
                return
            if self.history:
                self.history.add(self.record, text)
                if job.fires and not self.stopping:
                    self.history.take(self.record, "before")
            if self.stopping:
                return self._finish("cancelled", CANCELLED, used=False)
            self.on_machine = True
            try:
                self.machine.upload(job)
            except JobError as exc:          # refused by the driver itself, before any request
                return self._finish("refused", str(exc), used=False)
            except Offline as exc:           # the machine may have kept a job whose reply was lost
                self.declined = str(exc) if isinstance(exc, Declined) else None
                self.say(f"Upload failed, cancelling. {exc}")
                self.stop()
        except Exception as exc:
            if not self._gave_up(exc):
                return
        self.accepted = time.monotonic()
        with self.lock:
            self.phase = "preparing"
        while True:
            try:
                return self._watch_job()
            except Exception as exc:         # keep the job, or nobody could stop it
                self._gave_up(exc)
                self._sleep(1)

    def _gave_up(self, exc):
        """An error of our own. True if the machine may have the job, which is then stopped."""
        self.log(f"job: {type(exc).__name__}: {exc}")
        if not self.on_machine:
            self._finish("refused", "The driver had an internal error. Nothing was sent. Press Start again.",
                         used=False)
            return False
        if not self.stopping:
            self.say("The driver had an internal error and stops the job.", "stop_unconfirmed", "fault")
            self.stop()
        return True

    def _watch_job(self):
        """Follow the machine until the job is over. Only the machine's own words count.

        P_NONE means nothing: the machine shows it for a moment while a job ends.
        """
        readings, quiet_since = 0, None      # of an unbroken idle time
        while True:
            try:
                state, _ = self.machine.status()
                if self.offline >= 3:
                    self.say("The Laserbox answers again.", "contact_restored")
                self.blind, self.offline = max(self.blind, self.offline) if state in ENDED else 0, 0
            except Offline as exc:
                self.offline += 1
                self.gate.void("Contact with the Laserbox was lost.")
                if self.offline == 3:
                    self.say(f"Lost contact with the Laserbox during a job. {exc}", "contact_lost", "warning")
                self._sleep(1)
                continue
            age = time.monotonic() - self.accepted
            if self.seen_ready and state != READY:
                self.gate.void("The Laserbox stopped waiting in between.")
            if state in FAULTS:
                return self._finish("fault", f"The Laserbox reports a fault ({state}).")
            if state in ENDED:
                # The start observer may have already sent Stop while it is
                # still waiting for the reply. Do not call this a cancellation
                # or count old idle samples as confirmation of that Stop.
                if self.gate.start_in_flight():
                    readings, quiet_since = 0, None
                    self._sleep(QUICK)
                    continue
                readings, quiet_since = readings + 1, quiet_since or time.monotonic()
                quiet = time.monotonic() - quiet_since
                if self.stopping and self.declined:
                    if readings >= 3 and age > 5 * self.poll:
                        return self._finish("refused", self.declined + " Nothing was started.")
                elif self.stopping:
                    # A stop that arrives before the job is ready can be erased, and
                    # the job becomes ready after all. Idle proves nothing until then.
                    sure = self.seen_ready or self.started or age > PREPARE * self.poll
                    if sure and readings >= 2 and quiet >= self.poll:
                        if self.started and self.blind >= 3:
                            return self._finish("unknown", "The Laserbox is idle again. It is not known whether Stop "
                                                "reached it or the job had already ended. Check it.")
                        return self._finish("stopped", "Stopped. The Laserbox reports idle.")
                elif self.started:           # the stop event can arrive after the state
                    if readings >= 3 and quiet >= 1.5 * self.poll:
                        return self._finish(*self._result(state))
                elif self.seen_ready and "Wx04" in self._codes():
                    self._began()            # it ran between two readings
                elif self.seen_ready and self.blind:
                    return self._finish("unknown", "Contact was lost while the job waited, and the Laserbox is idle now. "
                                        "The job may have run or not. Check it.")
                elif self.seen_ready:
                    return self._finish("cancelled", "The job was cancelled at the Laserbox.")
                elif age > 15 * max(self.poll, .02):
                    self.say("The Laserbox did not start preparing the job, so it is cancelled.")
                    self.stop()
            else:
                readings, quiet_since = 0, None
                self._phase_of(state)
            # Leave the machine alone while it works. Look often before and after.
            self._sleep(1 if self.phase in ("running", "paused") and state not in ENDED and not self.stopping
                        else QUICK)

    def _phase_of(self, state):
        phase = self.phase
        if state == READY:
            phase = "waiting"
            if not self.seen_ready:
                self.seen_ready, self.ready_at = True, time.monotonic()
                self.say(f"Job {self.job_id} is ready. Press the button, or type $START={self.job_id}. "
                         "Opening the lid cancels it."
                         if self.gate.arming else
                         "Ready. With the lid closed, press the button on the Laserbox to start. "
                         "Opening the lid cancels the job.", "job_ready")
            elif (self.source != "lightburn" and not self.stopping
                    and time.monotonic() - self.ready_at > WAITING):
                self.say("Nobody pressed the button for 10 minutes, so the job is cancelled.")
                self.stop()
        elif state in ("P_HUNG", "P_WORKING"):
            self._began()
            now = time.monotonic()
            if state == "P_HUNG":
                phase = "paused"
                self.pause_began = self.pause_began or now
                if self.phase != phase:
                    self.say("Paused. Close the lid and press the button once, briefly, to continue.",
                             "job_paused_lid" if self.sensors().get("lid") == "open" else "job_paused")
            else:
                phase = "running"
                if self.pause_began:
                    self.paused_s, self.pause_began = self.paused_s + now - self.pause_began, None
                if self.phase != phase:
                    self.say("Running.", "job_running")
        with self.lock:
            self.phase = phase

    def _began(self):
        self.started = True
        if self.record["started_unix"] is None:
            self.record["started_unix"] = time.time()

    def _codes(self):
        """What the machine has announced since this job was sent."""
        return {e["code"] for e in self.monitor.events(self.heard)} if self.monitor else set()

    def running_s(self):
        """How long the present job has run, without its pauses, or None."""
        record = self.record
        if not (record and record["started_unix"]):
            return None
        paused = self.paused_s + (time.monotonic() - self.pause_began if self.pause_began else 0)
        return max(0.0, time.time() - record["started_unix"] - paused)

    def _result(self, state):
        """How a job that ran came to its end, as far as the machine tells."""
        codes = self._codes()
        if "Wx06" in codes:
            return "stopped", "The job was stopped at the Laserbox before its end."
        if "Wx09_1" in codes:
            return "fault", "The Laserbox reports that the job ended abnormally."
        if self.blind >= 3:
            return "unknown", ("Contact was lost during the job, and it was over when the Laserbox answered again. "
                               "It is not known whether it finished. Check it.")
        if state == "P_FINISH":
            return "ended", "The Laserbox reports the job has ended."
        return "unknown", "The Laserbox is idle again but did not say whether the job finished. Check it."

    def _sleep(self, part):
        self.wake.wait(self.poll * part)
        self.wake.clear()

    def tell_progress(self, done):
        """`done` is 0 to 1 from the machine, or None. LightBurn's own bar only counts
        lines it has sent, so quarters of a longer job also go to its Console."""
        self.progress = None if done is None else 100 * done
        record = self.record
        quarter = 0 if done is None else min(3, int(4 * done))
        if quarter > self.told and record and record["started_unix"]:
            self.told = quarter
            if time.time() - record["started_unix"] > 15 * quarter:
                self.say(f"{25 * quarter}% done.")

    def wants_quiet(self):
        """True while the machine must not be asked for its long log, which could delay a
        Stop or a job. For live_sensors.Monitor.hold. Unsure counts as yes."""
        try:
            return bool(self.busy and (self.stopping or self.phase != "running") or self.checking
                        or self.measuring or self.motion.position().moving)
        except Exception:
            return True

    def trouble(self):
        """True while the machine cannot take a job at all: not answering, or a fault."""
        seen = self.sensors()
        return seen.get("online") is False or bool(seen.get("faults"))

    def report(self):
        """GRBL status. Run, Jog and Home mean the head really moves.

        Everything before the button press is Hold: LightBurn 2.2 showed "Busy" and
        kept waiting in that state. The position is the last commanded one and is
        left out when it is not known, as the machine never measures it.
        """
        place = self.motion.position() if self.motion else None
        if self.busy:
            word = "Alarm" if self.offline >= 3 else "Run" if self.phase == "running" else "Hold:0"
        elif place and place.homing:
            word = "Home"
        elif place and (place.moving or self.measuring):
            word = "Jog"
        else:
            word = "Alarm" if self.trouble() else "Idle"
        spot = "" if place else "|MPos:0.000,0.000,0.000"       # nothing follows the head
        if place and place.known:
            spot = f"|MPos:{place.x:.3f},{place.y:.3f},0.000"
        return f"<{word}{spot}|FS:0,0|WCO:0.000,0.000,0.000>\r\n".encode()


def is_frame(block):
    """True for moves that only trace an outline: no laser mode, every power zero.

    A real job that stalls has its M3 or M4 first, so it never passes.
    """
    text = bytes(block).upper()
    powers = re.findall(rb"S([0-9.]*)", text)
    return (bool(powers) and all(re.fullmatch(rb"0+(\.0*)?", p) for p in powers)
            and re.search(rb"M0*[34](?![0-9])", text) is None and re.search(rb"[;(]", text) is None)


def starts_anew(value):
    """True for the first line of what LightBurn sends: G21 without a move, or a $ line."""
    return value.startswith(b"$") or (re.fullmatch(rb"(?:G[0-9]+[ \t]*)+", value) is not None
                                      and re.search(rb"G21(?![0-9])", value) is not None)


def without_answer(reply):
    """The same without its last line, the ok or error. For questions asked during a job."""
    if isinstance(reply, Later):
        return Later(lambda: without_answer(reply.work()))
    return b"".join(reply.splitlines(keepends=True)[:-1]) or message("Not possible during a job.")


def lid_text(snapshot):
    if snapshot.get("fresh") is True and snapshot.get("lid_confirmed") is True:
        return f"lid {snapshot.get('lid')}"
    return "lid unknown until it is opened and closed once"


def follow(driver, quit, every=1.0):
    """Pass on what the machine reports, and follow the head and the progress."""
    seen, due, monitor, motion = 0, 0.0, driver.monitor, driver.motion
    told, silent = set(), [False, False]     # problems already said; the last two readings, answering or not
    offline = False
    while not quit.wait(min(.2, every)):     # a lid that opens must stop a move soon
        try:
            for event in monitor.events(seen):
                seen, code = event["id"], event["code"]
                text = "Laserbox: " + event["text"]
                if code == "exhaust_readings":       # once after each job
                    driver.say(text, None, event["level"])
                elif event["level"] == "info":
                    told.discard(code)       # it is over, so it may be said again
                    driver.note(text)
                elif code in told:
                    driver.note(text, None, event["level"])
                else:
                    told.add(code)
                    driver.say(text, None, event["level"])
                if code == "sensors_back":
                    told.discard("sensors_lost")
                elif code == "sensors_lost":
                    motion.events_lost()
                    driver.end_moves("The lid can no longer be watched.")
                    continue
                elif code.startswith("Wx11"):
                    driver.gate.void("Another program took over the Laserbox.")
                motion.note_event(code)
                if code == "Wx01":
                    driver.end_moves("The lid was opened.")
            driver.permit.on()               # notices that the time is up
            if time.monotonic() < due:
                continue
            due = time.monotonic() + (every if driver.busy or not motion.restless() else every / 2)
            motion.update()
            if driver.phase == "running":
                driver.tell_progress(driver.machine.progress())
            silent = [silent[1], driver.sensors().get("online") is False]
            if silent[0] == silent[1] != offline:    # seen twice, so no passing gap
                offline = silent[1]
                driver.say("The Laserbox is not answering. Check its power and its USB or network cable." if offline else
                           "The Laserbox answers again.", None, "warning" if offline else "info")
        except Exception as exc:             # this thread must outlive any surprise
            driver.log(f"follow: {type(exc).__name__}: {exc}")


def watch_link(driver, finder, quit, every=5.0, learn=600.0):
    """Say when the connection changes between USB and network, and keep the addresses."""
    last, due, told = None, 0.0, None
    while not quit.wait(every):
        try:
            link = finder()
            if link[:2] != last:
                who = driver.machine.verify()
                driver.say("Connected to the Laserbox by USB." if link.usb else
                           f"Connected to the Laserbox over the network, {link.device}.")
                if driver.machine.trust() == "frame-only":
                    driver.say(f"{profile_of(who).reason} {FRAME_ONLY}", None, "warning")
                if firmware_note(who) and firmware_note(who) != told:
                    told = firmware_note(who)
                    driver.say(told, None, "warning")
                last = link[:2]
            if time.monotonic() >= due and not driver.busy:
                due = time.monotonic() + learn
                if finder.learn(driver.machine):
                    driver.log("The Laserbox's network address was saved.")
        except Offline:
            last = None                      # follow() already says that it does not answer
        except Exception as exc:             # this thread must outlive any surprise
            driver.log(f"watch_link: {type(exc).__name__}: {exc}")


COPYING = ("P_OFFLINE_BEGIN", "P_OFFLINE_READY_WORK", "P_AUTOWORKING")


def copying(events, before=False):
    """True if the newest events say that the machine began a copy job of its own.

    A job that a computer sent, this one or another, goes through P_ONLINE states and is
    left alone. P_WORKING alone says nothing about where the job came from.
    """
    for event in events:
        if event["code"] in COPYING:
            before = True
        elif re.fullmatch(r"P_[A-Z_0-9]+", event["code"] or "") and event["code"] not in ("P_WORKING", "P_HUNG", "P_NONE"):
            before = False
    return before


def cancel_copy(driver, pause=.5, tries=20):
    """Stop the Laserbox's own copy job. True when stopped, None when there was none."""
    stopped = None
    for _ in range(tries):
        try:
            state = driver.machine.status(timeout=2.0)[0]
        except Offline:
            state = None                     # it was copying a moment ago, so do not wait for an answer
        if state is not None and not (state in COPYING or state == "P_WORKING" and not driver.busy):
            return stopped
        try:
            if state is not None or not driver.busy:
                driver.machine.stop()
                stopped = True
        except Offline as exc:
            driver.log(f"copy job: {exc}")
        time.sleep(pause)
    return False


def no_copies(driver, quit, every=.2):
    """The machine's button starts a stock feature when no job waits: it photographs
    the bed and burns over the lines it sees. That has happened, and it marked a sheet.
    The machine's own setting does not switch it off on the tested model, but it
    prepares for about 6 s, and a stop during that time holds.
    A thread of its own, so nothing else can delay the stop."""
    seen = 0
    while not quit.wait(every):
        try:
            events = driver.monitor.events(seen)
            if not events:
                continue
            seen = events[-1]["id"]
            if not copying(events):
                continue
            done = cancel_copy(driver)
            if done:
                driver.say("The button was pressed with no job waiting. The Laserbox was going to copy the lines "
                           "it sees on the bed. That was stopped.", None, "warning")
            elif done is False:
                driver.say("The Laserbox is running a copy job of its own and does not stop. Open the lid.",
                           None, "warning")
        except Exception as exc:             # this thread must outlive any surprise
            driver.log(f"no_copies: {type(exc).__name__}: {exc}")


# ---------------------------------------------------------- LightBurn session

class Server(OwnPort, socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, driver, port=PORT):
        self.driver = driver
        self.owner = threading.Lock()
        super().__init__(("127.0.0.1", port), Session)


def message(text):
    """One Console line. Brackets and other characters could end it early."""
    return b"[MSG:" + text.encode("ascii", "replace").replace(b"]", b")") + b"]\r\n" if text else b""


def refusal(text):
    """LightBurn 2.2 explains "error:9" with its own unrelated sentence. An error
    without a number, as older GRBL versions send, is shown as it stands. That is
    known from Console logs of LightBurn up to 1.1 (forum topics 62665 and 65922),
    not from 2.2, so the sentence also goes out as a message, which 2.2 does show."""
    text = with_advice(text)
    return message(text) + b"error: " + text.encode("ascii", "replace") + b"\r\n"


METHODS = (b"GET ", b"POST ", b"PUT ", b"HEAD ", b"OPTIONS ", b"DELETE ", b"PATCH ", b"CONNECT ", b"TRACE ")


def from_browser(start):
    """True if a connection begins like a web request, None if a few more bytes are needed.

    Any web page can make a browser send text to a local port. Its body could be a
    whole job, and its address could hold ! or ?, which act at once.
    """
    start = bytes(start[:8]).upper()
    if start.startswith(b"\x16") or any(start.startswith(m[:8]) for m in METHODS):
        return True                          # 0x16 begins an https connection
    return None if any(m.startswith(start) for m in METHODS) else False


class Later:
    """The answer to one line that takes a while. It keeps its place in the order."""

    def __init__(self, work):
        self.work, self.reply, self.thread = work, None, None

    def ready(self):
        if self.thread is None:              # one after the other, never side by side
            self.thread = threading.Thread(target=self._run, name="Console", daemon=True)
            self.thread.start()
        return self.reply is not None

    def _run(self):
        try:
            self.reply = self.work()
        except Exception as exc:
            self.reply = refusal(f"The driver had an internal error ({type(exc).__name__}). Look at the Laserbox.")


class Session(socketserver.BaseRequestHandler):
    def handle(self):
        if not self.server.owner.acquire(blocking=False):
            self.request.sendall(b"[MSG:Another program is using the Laserbox driver]\r\nerror:8\r\n")
            return
        self.driver = self.server.driver
        self.traced = self.traced_at = 0
        self.driver.lightburn = True
        self.driver.note("LightBurn connected.")
        self.line, self.block = bytearray(), bytearray()
        self.lines = 0
        self.returned = False    # the last byte was a carriage return
        self.queue = deque()     # answers waiting behind a Later
        self.sent = False        # a job went to the driver and its outcome is not told yet
        self.held_acks = 0       # LightBurn sees the job finish when these arrive
        self.skipping = None     # swallow the rest of a program that was "refused" or has "stalled"
        opening = bytearray()    # the first bytes, until it is clear that this is no browser
        self.move = None         # a complete laser-off move whose last line has no answer yet
        self.last, self.tail = time.monotonic(), b""     # the last program line and when it came
        self.fresh = time.monotonic() + RECONNECT        # until then, or the first other byte
        try:
            self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.request.sendall(GREETING)
            while True:
                self.out = bytearray()
                if select.select([self.request], [], [], .02 if self.queue or self.move else .1)[0]:
                    data = self.request.recv(32768)
                    if not data:
                        break
                    self.trace("received", data)
                    if opening is not None:
                        opening += data
                        browser = from_browser(opening)
                        if browser:
                            self.driver.log("a web page tried to use the LightBurn connection. It was closed")
                            break
                        data, opening = (b"", opening) if browser is None else (bytes(opening), None)
                    for byte in data:
                        self.byte(byte)
                self.quiet()
                self.news()
                if self.out:
                    self.trace("answered", bytes(self.out))
                    self.request.sendall(self.out)
        except OSError:
            pass
        finally:
            self.driver.lightburn = False
            self.queue.clear()
            self.driver.gate.client_gone(self)
            self.driver.end_moves("LightBurn disconnected.", self)
            # Never leave an unstarted job armed for whoever presses the button.
            # A job that has started continues, as with the stock app.
            # A job sent from the dashboard does not belong to this window.
            if self.driver.busy and not self.driver.started and self.driver.source == "lightburn":
                self.driver.stop()
            self.server.owner.release()

    def trace(self, way, data):
        """Log the conversation. Bursts are cut short, polls are left out.

        LightBurn checks the connection twice a second with an empty line.
        """
        shown = re.sub(rb"\?|<[^>]*>\r\n", b"", data)
        if shown in (b"", b"\n", OK):
            return
        now = time.monotonic()
        self.traced = 1 if now - self.traced_at > 1 else self.traced + 1
        self.traced_at = now
        if self.traced <= 30:
            self.driver.log(way + " " + repr(shown[:400])[1:] + (" ..." if len(shown) > 400 else ""))

    def clear(self):
        self.block.clear()
        self.lines, self.move, self.skipping = 0, None, None

    def put(self, reply):
        """Answer a line now, or after the lines before it."""
        if self.queue or isinstance(reply, Later):
            self.queue.append(reply)
        else:
            self.out += reply

    def quiet(self):
        """Some things LightBurn sends have no end mark. They are done when it goes quiet."""
        since = time.monotonic() - self.last
        if self.skipping == "refused" and since > .5:
            self.skipping = None             # LightBurn stops sending after an error
        still = since if self.block else 0
        if self.move and still > .25:
            self.run_move()
        elif still > (.3 if self.tail == b"G90" else 1) and is_frame(self.block):
            self.frame()
        elif still > 10:
            self.driver.log(f"incomplete job discarded after {self.lines} lines, no M2")
            self.clear()
            self.skipping = "stalled"        # the rest may still come, and must not look like a job
            self.out += message("Incomplete job discarded. Nothing was sent. Press Start again.")

    def news(self):
        while self.queue:
            first = self.queue[0]
            if isinstance(first, Later):
                if not first.ready():
                    break
                first = first.reply
            self.out += first
            self.queue.popleft()
        for text in self.driver.take_messages():
            self.out += message(text)
        if self.sent and not self.driver.busy:
            word, text = self.driver.outcome or ("stopped", "")
            if word == "refused":
                self.out += self.refuse(text) + OK * (self.held_acks - 1)
            elif self.held_acks:
                self.out += OK * self.held_acks if word == "ended" else GREETING
            self.sent, self.held_acks = False, 0

    def byte(self, byte):
        if byte == 24:                       # LightBurn Stop, also sent on connect
            self.line.clear()
            self.clear()
            self.queue.clear()
            self.sent, self.held_acks = False, 0
            greeting = time.monotonic() < self.fresh and not self.driver.busy
            self.fresh = 0.0
            if greeting and self.driver.foreign_job():
                # LightBurn sends this by itself when it connects. The next one is a person.
                self.out += GREETING + message("The Laserbox is working on a job that this driver did not send. "
                                               "Press Stop to stop it.")
                return
            self.driver.stop()
            # After the greeting, which may clear what LightBurn has just shown.
            self.out += GREETING + (message("Stop requested. Not confirmed yet.") if self.driver.busy else b"")
        elif byte == 63:
            self.out += self.driver.report()
        elif byte == 33:
            self.pause()
        elif byte == 126:
            word = {"paused": "continue", "waiting": "start"}.get(self.driver.phase)
            self.out += message(word and f"Close the lid and press the button on the Laserbox to {word}")
        elif byte == 0x85:                   # GRBL jog cancel
            self.driver.cancel_moves()
        elif byte >= 128:                    # overrides: the stored job cannot change
            pass
        elif byte in (10, 13):
            line, self.line = bytes(self.line).strip(), bytearray()
            pair, self.returned = byte == 10 and self.returned, byte == 13
            if line:
                self.accept(line)
            elif not pair:                   # LightBurn sends an empty line before a job and waits for its ok
                self.blank()
        else:
            self.returned = False
            if len(self.line) < 4096:
                self.line.append(byte)

    def pause(self):
        """Not in this thread: an unanswered pause must not hold up Stop."""
        if not self.driver.cancel_moves():   # as in GRBL, where a hold ends a jog
            threading.Thread(target=self.driver.pause, daemon=True).start()

    def blank(self):
        if self.move:
            self.run_move()
        if self.skipping == "refused":       # LightBurn is no longer sending that program
            self.skipping = None
        if self.held_acks:
            self.held_acks += 1
        else:
            self.put(OK)

    def refuse(self, reason, *, ended=True):
        self.clear()
        self.skipping = None if ended else "refused"
        self.driver.log("refused: " + reason)
        return refusal("NOT SENT - " + reason)

    def accept(self, line):
        value = line.upper()
        if self.move and starts_anew(value):
            self.run_move()
        elif self.move:                      # more follows, so it was not a lone move
            self.move = None
            self.put(OK)
        if (self.block or self.skipping) and time.monotonic() - self.last > 1 and starts_anew(value):
            self.driver.log("the program before this one never ended")
            self.clear()
        if value.startswith(b"$") and not self.block:
            reply = self.console(value)
            if self.held_acks:               # an ok or an error now would look like the job's end
                self.held_acks += 1
                reply = without_answer(reply)
            return self.put(reply)
        self.put(self.program(line, value))

    def program(self, line, value):
        end = program_end(line)
        self.last, self.tail = time.monotonic(), value
        if self.held_acks:
            if end or value.startswith(b";"):
                self.held_acks += 1
                return b""
            return refusal(self.driver.busy_text())
        if self.skipping:
            self.skipping = None if end else self.skipping
            return OK
        if value.startswith(b"$"):
            return self.refuse("Unexpected setting inside a job. Press Start again.", ended=False)
        if self.driver.busy:
            return self.refuse(self.driver.busy_text(), ended=end)
        if not self.block:
            if value in (b"M5", b"M05", b"G0", b"G00", b"M2", b"M02", b"M30"):
                return OK
            if re.match(rb"G0*(10|28|30|92)(?![0-9])", value):
                return self.refuse("A custom origin does not work on this machine. "
                                   "Set Start From to Absolute Coords.")
        self.block += line + b"\n"
        self.lines += 1
        if len(self.block) > MAX_BYTES or self.lines > MAX_LINES:
            return self.refuse("The job is too large. Split it into smaller ones.", ended=end)
        if self.lines <= 8:
            self.move = read_move(self.block)
            if self.move:
                if end:
                    self.run_move()
                return b""                   # answered by run_move(), or by the next line
        if not end:
            return OK
        text = self.block.decode("ascii", "replace")
        self.clear()
        return self.send(text)

    def send(self, text, dark=False):
        """Hand a job over. The outcome is told by news(), so Stop keeps working."""
        try:
            self.driver.submit_soon(text, dark=dark)
        except JobError as exc:
            return self.refuse(str(exc))
        self.sent, self.held_acks = True, 0 if dark else 1
        return b""

    def frame(self):
        """LightBurn's Frame has no program end, so it is taken once it goes quiet.

        Its lines are already acknowledged, and LightBurn counts it as done.
        """
        text = "G21 G90 G94\n" + self.block.decode("ascii", "replace") + "M5\nM2\n"
        self.clear()
        self.put(self.send(text, dark=True))

    def run_move(self):
        """A move without $J from LightBurn's Move window or the Console."""
        move = self.move
        self.clear()
        self.put(self.head(lambda ticket: self.driver.move(
            lambda last: self.driver.motion.follow_line(move, path_clear=True, last=last), ticket)))

    def head(self, work):
        """Move the head in the background and answer once GRBL would."""
        driver, ticket = self.driver, self.driver.tickets

        def run():
            try:
                work(ticket)
            except MotionError as exc:
                driver.log(f"head: {exc}")
                if ticket == driver.tickets:
                    return refusal(str(exc))
                return message(str(exc)) + OK    # cancelled, which is no error
            return OK
        return Later(run)

    def console(self, value):
        """The complete answer to one $ line, or a Later."""
        driver = self.driver
        if re.match(rb"\$(ARM|DISARM|START)\b", value):
            return self.attended(value) + OK
        if value == b"$LB":
            return Later(self.machine_text)
        if re.match(rb"\$(H|J=|M|M=.*)$|\$J=", value) and driver.busy:
            return refusal(driver.busy_text())
        if value == b"$H":
            return self.head(driver.home)
        if value.startswith(b"$J="):
            text = value.decode("ascii", "replace")
            return self.head(lambda ticket: driver.move(
                lambda last: driver.motion.jog_line(text, path_clear=True, last=last), ticket))
        found = re.fullmatch(rb"\$M(?:=([0-9]{1,3}(?:\.[0-9]+)?),([0-9]{1,3}(?:\.[0-9]+)?))?", value)
        if found:
            spot = (float(found[1]), float(found[2])) if found[1] else ()
            return self.head(lambda ticket: driver.measure(ticket, *spot))
        found = re.fullmatch(rb"\$MOVE(?:=(?:([0-9]{1,3})|(OFF)))?", value)
        if found:
            if found[2]:
                driver.end_moves("Switched off.")
                return OK
            try:
                driver.allow_moves(self, int(found[1]) if found[1] else MovePermission.MINUTES)
            except MotionError as exc:
                return refusal(str(exc))
            return OK
        found = re.fullmatch(rb"\$AIR(?:=(AUTO|ON|OFF))?", value)
        if found:
            if found[1]:
                driver.air = found[1].decode().lower()
            return message(driver.air_text() + (" This applies to the next job, not to the present one."
                                                if found[1] and driver.busy else "")) + OK
        found = re.fullmatch(rb"\$FAST(?:=([01]))?", value)
        if found:
            text = driver.set_fast(found[1] == b"1") if found[1] else driver.fast_text()
            return message(text + (" This applies to the next job, not to the present one."
                                   if found[1] and driver.busy else "")) + OK
        return self.setting(value)

    def machine_text(self):
        driver = self.driver
        try:
            driver.machine.verify()
            state, sample = driver.machine.status()
            text = (f"Laserbox online, {state}, water {float(sample.get('WATER_TEMP', 'nan')):.1f} C, "
                    f"{lid_text(driver.sensors())}")
        except (Offline, ValueError, TypeError) as exc:
            text = f"Laserbox offline. {exc}"
        place = driver.motion.position() if driver.motion else None
        where = (f"Head sent to X{place.x:g} Y{place.y:g}, not measured." if place and place.known else
                 "Head position not known.")
        thickness = "not set" if driver.thickness is None else f"{driver.thickness:g} mm"
        return (message(text) + message(f"Material thickness {thickness}. {driver.air_text()}"
                                          + (" Fast options are ON." if driver.fast else ""))
                + message(exhaust(driver.sensors(), driver.running_s() if driver.busy else None)["text"])
                + message(cooling(driver.sensors())["text"])
                + message(f"{where} Moving is {'on' if driver.permit.on() else 'off'}.") + OK)

    def attended(self, value):
        """$ARM, $ARM=30, $DISARM and $START=CODE. Results arrive as messages."""
        gate = self.driver.gate
        found = re.fullmatch(rb"\$(?:(ARM)(?:=([0-9]{1,3}))?|(DISARM)|START=([A-Z0-9]{4}))", value)
        try:
            if not found:
                raise StartRefused("Use $ARM, $ARM=30, $DISARM or $START=CODE.")
            if found[1]:
                gate.arm(self, int(found[2]) if found[2] else DEFAULT_MINUTES)
                if self.driver.phase == "waiting":
                    self.driver.say(f"Job {self.driver.job_id} is ready. "
                                    f"Press the button, or type $START={self.driver.job_id}.")
            elif found[3]:
                gate.disarm()
            else:
                gate.request(found[4].decode(), self)
        except StartRefused as exc:
            self.driver.log(f"attended start refused: {exc}")
            return b"[MSG:" + str(exc).encode("ascii", "replace").replace(b"]", b")") + b"]\r\n"
        return b""

    def setting(self, value):
        found = re.fullmatch(rb"\$T(?:=([0-9]{1,2}(?:\.[0-9]{1,2})?))?", value)
        if found:
            if found[1]:
                thickness = float(found[1])
                if thickness > MAX_THICKNESS:
                    return refusal(f"The thickness must be 0 to {MAX_THICKNESS:g} mm.")
                if self.driver.busy:
                    return refusal("A job is active and its height is already set. Wait for its end, or press Stop.")
                self.driver.set_thickness(thickness)
            now = self.driver.thickness
            return (b"[MSG:Material thickness " +
                    (b"not set" if now is None else f"{now:g} mm".encode()) + b"]\r\n" + OK)
        if value == b"$I":
            return b"[VER:1.1h.20261229:Laserbox Live]\r\n[OPT:V,15,128]\r\n" + OK
        if value == b"$$":
            return (f"$13=0\r\n$22=0\r\n$30=1000\r\n$31=0\r\n$32=1\r\n$130={WIDTH:g}\r\n"
                    f"$131={HEIGHT:g}\r\n").encode() + OK
        if value == b"$G":
            return b"[GC:G0 G54 G17 G21 G90 G94 M5 M9 T0 F0 S0]\r\n" + OK
        if value == b"$#":                   # LightBurn asks for this on connect
            zero = "0.000,0.000,0.000"
            return ("".join(f"[{name}:{zero}]\r\n" for name in
                            ("G54", "G55", "G56", "G57", "G58", "G59", "G28", "G30", "G92"))
                    + "[TLO:0.000]\r\n[PRB:0.000,0.000,0.000:0]\r\n").encode() + OK
        if value == b"$":
            return b"[HLP:$$ $# $G $I $H $J= $LB $T=3 $M $AIR $FAST $MOVE $ARM $DISARM $START]\r\n" + OK
        if value in (b"$X", b"$N"):          # nothing is locked, no startup lines
            return OK
        self.driver.log("unsupported setting " + value[:40].decode("ascii", "replace"))
        return b"error:3\r\n"


def port_taken(port):
    look = {"win32": f"netstat -ano | findstr :{port}   (the last number is the PID in Task Manager)",
            "darwin": f"lsof -nP -iTCP:{port} -sTCP:LISTEN"}.get(sys.platform, f"ss -ltnp 'sport = :{port}'")
    return (f"Port {port} is already in use, so the driver cannot start. Most likely the driver runs already: look with "
            f"laserbox status. An older Laserbox driver or a LightBurn bridge would also use it. To see which program "
            f"it is: {look}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--api-port", type=int, default=live_api.PORT, help=argparse.SUPPRESS)
    parser.add_argument("--check", action="store_true", help="read the machine status once and exit")
    parser.add_argument("--convert", metavar="FILE", help="print the converted job without sending it")
    parser.add_argument("--thickness", type=float, help="material thickness in mm")
    args = parser.parse_args(argv)
    if args.convert:
        with open(args.convert, encoding="utf-8-sig") as source:
            text = source.read()
        if args.thickness is None:
            parser.error("--convert needs --thickness")
        sys.stdout.write(convert(text, args.thickness).gcode)
        return 0
    finder = Finder(paths.private())
    machine = Machine(find=finder)
    if args.check:
        try:
            info = machine.verify()
            state, sample = machine.status()
        except Offline as exc:
            print(exc, file=sys.stderr)
            return 1
        print(f"Laserbox {info['variant']} online: {state}, CPU {sample.get('CPU_TEMP')} C, "
              f"water {sample.get('WATER_TEMP')} C")
        return 0
    log = quietly(lambda text: print(time.strftime("%Y-%m-%d %H:%M:%S"), text, flush=True))
    monitor = Monitor(machine)
    driver = Driver(machine, log=log, monitor=monitor)
    driver.motion = Motion(machine, busy=driver.head_busy, log=log)
    monitor.hold = driver.wants_quiet
    if args.thickness is not None:
        if not 0 <= args.thickness <= MAX_THICKNESS:
            parser.error("thickness must be 0 to 20 mm")
        driver.set_thickness(args.thickness)
    try:
        server = Server(driver, args.port)
    except OSError as exc:
        if exc.errno not in (errno.EADDRINUSE, errno.EACCES):
            raise
        print(port_taken(args.port), file=sys.stderr)
        return 3
    with server:
        log(f"Laserbox live driver on 127.0.0.1:{args.port}")
        quit = threading.Event()
        monitor.start()
        threading.Thread(target=follow, args=(driver, quit), daemon=True).start()
        threading.Thread(target=no_copies, args=(driver, quit), daemon=True).start()
        threading.Thread(target=watch_link, args=(driver, finder, quit), daemon=True).start()
        try:                                 # LightBurn must work even if this part cannot
            private = paths.private()
            driver.load_choices(private / "driver-choices.json")
            driver.history = live_control.History(private / "jobs", lambda: live_control.bed_photo(machine), log)
            live_api.start(live_control.Controller(driver, driver.history), port=args.api_port, log=log)
        except (OSError, ValueError) as exc:
            log(f"The dashboard connection is not available: {exc}")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            quit.set()
            monitor.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
