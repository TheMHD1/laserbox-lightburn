"""Attended start: an opt-in gate in front of the vendor's start request.

The machine does not protect this request. Its button board drops a press while
the lid is open, but action=start skips that board, is accepted in every state
and can replace a stop that is still pending (analysis/live/start.md). So this
module must refuse whenever anything is unknown. It is a software check made a
moment before the start, not an interlock, and is only for an owner standing at
the machine.

Nothing here is remembered. A new AttendedStart is always off.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import secrets
import threading
import time

from .connect.device import Offline

READY, WORKING, PAUSED = "P_ONLINE_READY_WORK", "P_WORKING", "P_HUNG"
ENDED = {"P_FINISH", "P_IDLE", "P_SLEEP"}
FAULTS = {"P_ERROR", "P_RESET"}

DEFAULT_MINUTES, MAX_MINUTES = 15, 60
SENSOR_AGE = 4.0        # seconds without a frame before the lid is unknown
DECISION_AGE = 1.5      # longest time from the final status read to the request
SETTLE = 10.0           # keep new uploads away from a start whose reply was lost


class StartRefused(ValueError):
    """Nothing was sent to the machine."""


def new_job_id():
    """A short code the owner can read and type back. No I, L, O, U, 0 or 1."""
    return "".join(secrets.choice("ABCDEFGHJKMNPQRSTVWXYZ23456789") for _ in range(4))


def _same(job_id):
    """Codes are compared in capitals: the driver's Console raises every line."""
    return str(job_id).strip().upper()


def send_start(machine):
    """The only start request in the driver. Used once per job, never repeated."""
    machine._accepted(machine._call("POST", "/cnc/data?action=start"), "start")


def safety_problem(snapshot):
    """Adapter for live_sensors.snapshot(). Return why a start is unsafe, or None.

    Fields used, all required:
      fresh          True while the event stream is connected and current
      age            seconds since the last frame
      lid            "closed" or "open", from the last lid event
      lid_confirmed  True only if that event was seen on this unbroken stream
      faults         list of active fault names, empty when none
    """
    data = snapshot if isinstance(snapshot, dict) else {}
    if data.get("lid") == "open":
        return "The lid is open."
    faults = data.get("faults")
    if isinstance(faults, (list, tuple)) and faults:
        return "Active fault: " + ", ".join(str(name) for name in faults) + "."
    age = data.get("age")
    if (data.get("fresh") is not True or isinstance(age, bool) or not isinstance(age, (int, float))
            or not 0 <= age <= SENSOR_AGE):
        return "The Laserbox sensors are not reporting, so the lid state is unknown."
    if data.get("lid") != "closed" or data.get("lid_confirmed") is not True:
        return ("The lid state is unknown. Open and close the lid once, then send the job again "
                "(opening the lid cancels a waiting job).")
    if not isinstance(faults, (list, tuple)):
        return "The fault state is unknown."
    if taken_over(data):
        return TAKEN_OVER
    return None


TAKEN_OVER = "Another program has taken over the Laserbox, so it may hold a different job."


def taken_over(snapshot):
    """The Wx11 event. It is a warning in the snapshot, and optional."""
    found = snapshot.get("warnings") if isinstance(snapshot, dict) else None
    return any(isinstance(item, dict) and str(item.get("code", "")).startswith("Wx11")
               for item in (found if isinstance(found, (list, tuple)) else ()))


@dataclass(eq=False)
class _Arming:
    owner: object
    until: float
    until_wall: float
    lease: float | None
    seen: float
    wake: threading.Event = field(default_factory=threading.Event)


@dataclass(eq=False)
class _Run:
    job: str
    owner: object
    at: float
    cancelled: str | None = None
    sent: bool = False
    stop: bool = False
    phase: str = "countdown"         # countdown, sending, confirming
    wake: threading.Event = field(default_factory=threading.Event)


class AttendedStart:
    """Arming, countdown, one request, and an honest result.

    `snapshot` returns the sensor dict. `stop_job` is Driver.stop. Callbacks are
    never called while this object's lock is held.
    """

    def __init__(self, machine, snapshot, stop_job, *, countdown=5.0, confirm=8.0, guard=3.0,
                 poll=.25, watch=2.0, log=lambda text: None, clock=time.monotonic, wall=time.time):
        self.machine, self.snapshot, self.stop_job = machine, snapshot, stop_job
        self.countdown, self.confirm, self.guard = countdown, confirm, guard
        self.poll, self.watch, self.log = poll, watch, log
        self.clock, self.wall = clock, wall
        self.lock = threading.RLock()
        self.arming = None
        self.job = None
        self.used = set()
        self.voided = {}             # job -> why only the button can start it now
        self.run = None
        self.last = None             # (word, message) of the last start
        self.unsettled = None        # until when a lost start might still arrive
        self.pending = []
        self.forbidden = lambda: None    # set by the driver: why no job may be started from here

    # ------------------------------------------------------------- arming

    def arm(self, owner, minutes=DEFAULT_MINUTES, *, lease=None):
        """Allow starts for a limited time. `owner` identifies one connection.

        A client without a lasting connection passes `lease` seconds and calls
        touch() more often than that.
        """
        if owner is None:
            raise StartRefused("Arming needs a client.")
        if (isinstance(minutes, bool) or not isinstance(minutes, (int, float))
                or not math.isfinite(minutes) or not 0 < minutes <= MAX_MINUTES):
            raise StartRefused(f"Arming time must be more than 0 and at most {MAX_MINUTES} minutes.")
        self._expire()
        with self.lock:
            if self.run:
                raise StartRefused("A start is already in progress.")
            if self.arming and self.arming.owner != owner:
                raise StartRefused("Another program has armed the start.")
        try:
            self.machine.verify()
            state, _ = self.machine.status()
        except Offline as exc:
            raise StartRefused(f"Not armed. {exc}") from exc
        faults = self._faults()
        if state in FAULTS or faults:
            raise StartRefused(f"Not armed. The Laserbox reports a fault ({faults or state}).")
        now = self.clock()
        arming = _Arming(owner, now + minutes * 60, self.wall() + minutes * 60, lease, now)
        with self.lock:
            if self.run or self.arming and self.arming.owner != owner:
                raise StartRefused("Another program has armed the start.")
            if self.arming:
                self.arming.wake.set()
            self.arming = arming
            self.pending.append(f"Attended start is ON for {minutes:g} minutes. Stay at the Laserbox.")
        self._flush()
        threading.Thread(target=self._watch, args=(arming,), name="Start arming", daemon=True).start()
        return self.status(owner)

    def touch(self, owner):
        with self.lock:
            if self.arming and self.arming.owner == owner:
                self.arming.seen = self.clock()

    def disarm(self, reason="Switched off."):
        """Also cancels a countdown. A request already sent is not undone; use Stop."""
        with self.lock:
            self._disarm(reason)
        self._flush()

    def client_gone(self, owner):
        with self.lock:
            if self.arming and self.arming.owner == owner:
                self._disarm("The program that armed it disconnected.")
        self._flush()

    def fault(self, reason):
        self.disarm(f"The Laserbox reports a fault ({reason}).")

    def lost_contact(self):
        self.disarm("Lost contact with the Laserbox.")

    def _disarm(self, reason):
        if self.arming:
            self.arming.wake.set()
            self.arming = None
            self.pending.append("Attended start is OFF. " + reason)
        if self.run and not self.run.sent:
            self.run.cancelled = self.run.cancelled or reason
            self.run.wake.set()

    def _expire(self):
        with self.lock:
            arming = self.arming
            if arming:
                now = self.clock()
                # The monotonic clock can stand still while a Mac sleeps.
                if now >= arming.until or self.wall() >= arming.until_wall:
                    self._disarm("The time is up.")
                elif arming.lease is not None and now - arming.seen > arming.lease:
                    self._disarm("The program that armed it disconnected.")
        self._flush()

    def _watch(self, arming):
        """Notice expiry, faults and lost contact while armed."""
        missed = 0
        while True:
            self._expire()
            if self.arming is not arming:
                return
            faults = self._faults()
            try:
                state, _ = self.machine.status()
                missed = 0
            except Offline:
                state, missed = None, missed + 1
            if self.arming is not arming:
                return
            if faults or state in FAULTS:
                return self.fault(faults or state)
            if missed >= 2:
                self.void("Contact with the Laserbox was lost.")
                return self.lost_contact()
            arming.wake.wait(max(.01, min(self.watch, arming.until - self.clock())))

    # ---------------------------------------------------- the waiting job

    def job_waiting(self, job_id):
        """The driver's own upload reached the waiting state. This never starts it."""
        job_id = _same(job_id)
        with self.lock:
            if self.job != job_id:
                self._void("Another job was waiting in between.")
                self._leave("Another job is waiting now.")
                self.job = job_id

    def void(self, reason):
        """The waiting job may no longer be ours. Its code never works again.

        /cnc/status names no job, so ownership rests on having watched our own
        upload without a break. After any doubt only the button can start it.
        """
        with self.lock:
            self._void(reason)
            self._leave(reason)
        self._flush()

    def _doubt(self, reason):
        with self.lock:
            self._void(reason)

    def _void(self, reason):
        if self.job is not None:
            self.voided.setdefault(self.job, reason)

    def job_gone(self):
        with self.lock:
            self._void("It stopped waiting in between.")
            self._leave("The job is no longer waiting.")
        self._flush()

    def _leave(self, reason):
        self.job = None
        if self.run and not self.run.sent:
            self.run.cancelled = self.run.cancelled or reason
            self.run.wake.set()

    def cancel(self, reason="Stop was pressed."):
        """Driver.stop() calls this first. True if a start had already been sent."""
        with self.lock:
            run = self.run
            self._void(reason)
            self._leave(reason)
            if run and run.sent:
                run.stop = True
                run.wake.set()
            self._disarm(reason)
        self._flush()
        return bool(run and run.sent)

    def start_in_flight(self):
        """True until the start response and any resulting protective stop have settled."""
        with self.lock:
            return self.run is not None and self.run.sent

    def blocks_upload(self):
        """Why a new job must not be sent yet, or None.

        A start that arrives while the next job is being prepared would start
        that job as soon as it is ready.
        """
        with self.lock:
            if self.run:
                return "A start is still in progress."
            if self.unsettled is not None:
                if self.clock() < self.unsettled:
                    return "Waiting a few seconds because the answer to the last start was lost."
                self.unsettled = None
            return None

    # -------------------------------------------------------------- start

    def request(self, job_id, owner):
        """Begin the countdown for the waiting job. Raises StartRefused."""
        self._expire()
        job_id = _same(job_id)
        with self.lock:
            why = self._refusal(job_id, owner)
        why = why or self._observe()[0]
        if not why:
            with self.lock:
                why = self._refusal(job_id, owner)
                if not why:
                    run = self.run = _Run(job_id, owner, self.clock() + self.countdown)
                    self.last = None
                    self.pending.append(
                        f"Starting job {job_id} in {math.ceil(self.countdown)} s. Press Stop to cancel.")
        self._flush()
        if why:
            raise StartRefused(why)
        threading.Thread(target=self._start, args=(run,), name="Attended start", daemon=True).start()
        return self.status(owner)

    def _refusal(self, job_id, owner, run=None):
        """Everything known without asking the machine. Hold the lock."""
        if self.run is not run:
            return "A start is already in progress."
        if not self.arming:
            return "Attended start is off."
        if self.arming.owner != owner:
            return "Another program armed the start."
        if self.job is None:
            return "No job from this driver is waiting."
        if job_id in self.voided and job_id not in self.used:
            return ("This job can only be started with the button now. " + self.voided[job_id]
                    + " Or press Stop and send it again.")
        if job_id in self.used:
            return "A start was already sent for this job. Use the button, or Stop and send it again."
        if job_id != self.job:
            return "That is not the job that is waiting."
        return None

    def _faults(self):
        try:
            found = self.snapshot().get("faults")
        except Exception:
            return ""
        return ", ".join(map(str, found)) if isinstance(found, (list, tuple)) else ""

    def _safety(self):
        try:
            return safety_problem(self.snapshot())
        except Exception as exc:     # a broken sensor reader means unknown
            return f"The sensors could not be read ({exc})."

    def _observe(self):
        """Read the machine now. Returns (reason to refuse or None, time of the read)."""
        try:
            self.machine.verify()
            if why := self.forbidden():
                return why, 0.0
            began = self.clock()
            state, _ = self.machine.status()
        except Offline as exc:
            self._doubt("Contact with the Laserbox was lost.")
            self.lost_contact()
            return f"No contact with the Laserbox. {exc}", 0.0
        if state in FAULTS:
            self.fault(state)
            return f"The Laserbox reports a fault ({state}).", began
        if state != READY:
            self._doubt("It stopped waiting in between.")
            return f"The Laserbox is not waiting to start ({state}).", began
        why = self._safety()
        if why == TAKEN_OVER:
            self._doubt(why)
        return why, began

    def _start(self, run):
        try:
            self._count(run)
        except Exception as exc:     # never leave a silent half-finished start
            stopped = self._stop() if run.sent else "Nothing was sent."
            self._end(run, "failed", f"START FAILED ({exc!r}). {stopped}")

    def _count(self, run):
        shown = math.ceil(self.countdown)
        before = self.clock(), self.wall()
        while not run.cancelled and (left := run.at - self.clock()) > 0:
            why = self._safety()
            if why:
                return self._end(run, "refused", "Not started. " + why)
            if math.ceil(left) < shown:
                shown = math.ceil(left)
                self._log(f"Starting in {shown}.")
            run.wake.wait(min(left, self.poll))
            now = self.clock(), self.wall()
            if any(not -1 <= b - a <= 2 + self.poll for a, b in zip(before, now)):
                return self._end(run, "refused", "Not started. The driver was held up during the countdown.")
            before = now
        self._expire()
        why, began = (run.cancelled, 0.0) if run.cancelled else self._observe()
        with self.lock:
            why = run.cancelled or why or self._refusal(run.job, run.owner, run)
            if not why and not 0 <= self.clock() - began <= DECISION_AGE:
                why = "The Laserbox answered too slowly."
            if not why:
                # From here Stop can only follow the request, not prevent it.
                run.sent, run.phase = True, "sending"
                self.used.add(run.job)
        if why:
            return self._end(run, "cancelled" if run.cancelled else "refused", "Not started. " + why)
        lost = None
        try:
            send_start(self.machine)
        except Offline as exc:
            lost = str(exc)
        with self.lock:
            run.phase = "confirming"
            if lost:
                self.unsettled = self.clock() + SETTLE
        self._confirm(run, lost)

    def _confirm(self, run, lost):
        began, running, state = self.clock(), False, None
        while True:
            # A start can overwrite an earlier stop, so stop again after it.
            if run.stop:
                return self._end(run, "stopping", "Stop was pressed as the job started. " + self._stop())
            why = self._safety()
            if why:
                stopped = self._stop()
                self.disarm(why)
                return self._end(run, "stopping", f"{why} {stopped}")
            try:
                state, _ = self.machine.status()
            except Offline:
                state = None
            spent = self.clock() - began
            if state in FAULTS:
                self.fault(state)
                return self._end(run, "fault", f"The Laserbox reports a fault after the start ({state}).")
            if state == WORKING and not running:
                running = True
                self._log("Started. The Laserbox reports it is running.")
            if running:
                if state not in (WORKING, None) or spent >= self.guard:
                    return self._end(run, "running", "The start was confirmed.")
            elif state == PAUSED:
                return self._end(run, "paused", "NOT RUNNING. The Laserbox paused straight after the start.")
            elif state in ENDED:
                return self._end(run, "ended", f"The Laserbox reports {state} and was not seen running. "
                                 "Check the material before sending the job again.")
            elif spent >= self.confirm:
                heard = f"It reports {state}." if state else "It does not answer."
                return self._end(run, "unconfirmed", f"START NOT CONFIRMED. {heard} "
                                 + (f"The answer to the start was lost ({lost}). " if lost else "")
                                 + "It will not be sent again. Press Stop, and open the lid if anything moves.")
            run.wake.wait(self.poll)

    def _stop(self):
        try:
            self.machine.stop()
            said = "Stop sent. Check the Laserbox."
        except Offline as exc:
            said = f"STOP NOT CONFIRMED. Open the lid or switch the Laserbox off. {exc}"
        self.stop_job()              # the driver repeats Stop until it reads idle
        return said

    def _end(self, run, word, message):
        with self.lock:
            if self.run is run:
                self.run, self.last = None, (word, message)
            self.pending.append(message)
        self._flush()

    # ------------------------------------------------------------- report

    def status(self, owner=None):
        """For the dashboard, from cached values. Contains no client identifiers.

        `blocked` is why this client's request would be refused now, or None. The
        machine itself is asked only by request().
        """
        self._expire()
        unsafe = self._safety()
        with self.lock:
            arming, run, now = self.arming, self.run, self.clock()
            return {"armed": arming is not None,
                    "yours": arming is not None and arming.owner == owner,
                    "armed_seconds": max(0, round(arming.until - now)) if arming else 0,
                    "job": self.job,
                    "used": self.job in self.used,
                    "blocked": self._refusal(self.job, owner) or unsafe,
                    "phase": run.phase if run else None,
                    "countdown": max(0, math.ceil(run.at - now)) if run and not run.sent else None,
                    "last": {"word": self.last[0], "message": self.last[1]} if self.last else None}

    def _flush(self):
        with self.lock:
            found, self.pending = self.pending, []
        for text in found:
            self._log(text)

    def _log(self, text):
        """A full disk must not end a thread that still has to send Stop."""
        try:
            self.log(text)
        except Exception:
            pass
