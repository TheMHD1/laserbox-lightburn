"""Direct head moves and homing for the original Laserbox MLP.

Evidence and open questions are in analysis/live/motion.md. In short:

* The service answers "ok" to every direct command, even one it failed to pass
  on, and never says that a move finished. Times here are calculated.
* No route returns a head position. The position here is the one last commanded
  after a home cycle, and it is dropped whenever that may no longer be true.
* The firmware moves the head with the lid open and accepts a resume with the
  lid open. Checking the lid is up to this driver and the person using it.
* Resuming a paused job is left to the button, which does check the lid. There is
  no start or resume request here.

Moves are G0 with S0: the controller queues every G0 at power 0, and S0 also
clears the power a previous job left behind.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import json
import math
import threading
import time

from .connect.device import Offline
from .live_job import HEIGHT, WIDTH
from .preview import _COMMENT, _block

IDLE = ("P_IDLE", "P_FINISH")
DEFAULT_FEED = 2000.0            # mm/min, the vendor test panel's own default
MAX_FEED = 6000.0                # mm/min, the speed the firmware itself returns at
MIN_FEED = 60.0
SETTLE = 3.0                     # seconds of unbroken idle before anything may move
RETURN = 40.0                    # the same after a job, unless homing was seen: the head
                                 # first travels back while the service says idle and "normal"
MAX_GAP = 5.0                    # a longer silence between readings is not unbroken
MARGIN = 1.5                     # added to a calculated move time
HOME_TIME = 120.0                # longer than this and homing did not work
HOME_START = 10.0                # idle this long without homing: it never began


class MotionError(RuntimeError):
    """The request was refused, or it is unknown whether it was carried out."""


class HeadBusy(MotionError):
    """Refused only because the head is not at rest yet. Nothing was sent, so ask again."""


@dataclass(frozen=True)
class Position:
    """Commanded, never measured. x and y are None unless known is true."""
    x: float | None
    y: float | None
    known: bool
    moving: bool                 # by the calculated time, or until homing is seen to end
    note: str
    homing: bool = False         # a home cycle asked for here has not ended yet


def read_move(block):
    """(relative, x, y, feed) if these lines are one laser-off move, else None.

    Without $J, LightBurn jogs with "G21 G54", "G91" or "G90", one G1 with S0 and
    "G90", with the device's end lines after it. Its jobs and frames always have a
    G17 G40 header as well, and jobs switch the laser on. Neither passes here.
    """
    relative, move = None, None
    for line in bytes(block).decode("ascii", "replace").upper().split("\n"):
        if not line.strip():
            continue
        try:
            modes, words = _block(line.strip(" \t\r"))
        except ValueError:
            return None
        if (not modes.keys() <= {"units", "work", "distance", "motion", "laser", "end"}
                or not words.keys() <= {"X", "Y", "F", "S"} or words.get("S", 0) != 0
                or modes.get("laser", "M5") != "M5" or modes.get("motion", "G0") not in ("G0", "G1")):
            return None
        if "distance" in modes:
            relative = modes["distance"] == "G91"
        if words.keys() & {"X", "Y"}:
            # Exactly one move, in a stated mode, and a G1 must say that its power is zero.
            if move or relative is None or "motion" not in modes or modes["motion"] == "G1" and "S" not in words:
                return None
            move = relative, words.get("X"), words.get("Y"), words.get("F")
    return move


def move_line(x, y, feed=DEFAULT_FEED):
    """The exact controller line for one laser-off move to bed millimetres."""
    for value, limit, name in ((x, WIDTH, "X"), (y, HEIGHT, "Y")):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise MotionError(f"{name} is not a number.")
        if not 0 <= value <= limit:
            raise MotionError(f"{name}{value:g} is off the {WIDTH:g} x {HEIGHT:g} mm bed. Choose a shorter move.")
    if isinstance(feed, bool) or not isinstance(feed, (int, float)) or not math.isfinite(feed) or feed <= 0:
        raise MotionError("The speed must be above zero.")
    feed = min(max(feed, MIN_FEED), MAX_FEED)
    # The controller counts away from its corner, so bed coordinates are negated.
    # It ignores spaces, and leaving them out avoids any URL decoding question.
    return f"G0X{0-x:.3f}Y{0-y:.3f}S0F{feed:.0f}"


def move_time(dx, dy, feed=DEFAULT_FEED):
    """Seconds the firmware's own speed profile needs for a straight XY move."""
    length = math.hypot(dx, dy)
    start, accel = 5.0, 800.0    # firmware start speed and the slower (Y) axis
    speed = max(min(max(feed, MIN_FEED), MAX_FEED) / 60, .64)
    if speed <= start:
        return length / speed
    ramp = (speed**2 - start**2) / (2*accel)
    if 2*ramp > length:
        speed = math.sqrt(start**2 + accel*length)
        ramp = length / 2
    return 2*(speed - start)/accel + (length - 2*ramp)/speed


class Motion:
    """One head, one command at a time. Nothing here can start or resume a job.

    `machine` needs _call(method, path, body, timeout), status() and verify().
    `busy` returns why the head must not be used now, or None. Call update()
    about once a second for as long as the driver runs, claim() before a job or
    a measurement and release() after it.
    """

    def __init__(self, machine, *, busy=lambda: None, clock=time.monotonic, log=lambda text: None):
        self.machine, self.busy, self.clock, self.log = machine, busy, clock, log
        self._flight = threading.Lock()      # one direct command at a time
        self._gate = threading.RLock()       # guards the fields below
        self._epoch = 0                      # goes up whenever the position is dropped
        self._where = None                   # (x, y) or None
        self._note = "Home first."
        self._until = 0.0                    # calculated end of the current move
        self._halted = False                 # halt() was called during the current move
        self._home_sent = None
        self._saw_homing = False
        self._quiet = None                   # start of the present unbroken idle time
        self._last = None
        # A job ran and the home after it was not seen yet. Assumed at first too.
        self._returning = True
        self._claimed = None                 # why, between claim() and release()
        self._kept = None                    # what release(used=False) gives back
        self._lid = None                     # True closed, False open, None unknown

    # ------------------------------------------------------------- position

    def position(self) -> Position:
        """Last commanded bed position. No request is made."""
        with self._gate:
            moving = self.clock() < self._until or self._home_sent is not None
            x, y = self._where or (None, None)
            return Position(x, y, self._where is not None, moving, self._note, self._home_sent is not None)

    def restless(self):
        """True while something is changing, so that update() is worth calling more often."""
        with self._gate:
            return not self._settled(self.clock()) or self.clock() < self._until or self._home_sent is not None

    def invalidate(self, reason):
        """Forget the position. It returns after the next home cycle is seen."""
        with self._gate:
            self._saw_homing = False
            self._drop(reason)

    def _drop(self, reason):
        self._epoch += 1
        self._where, self._quiet, self._note = None, None, str(reason)

    def update(self, state=None) -> Position:
        """Read the machine once and follow homing. Pass `state` if just read.

        After every job, and after a stop, the machine homes by itself. That is
        noticed here, so an explicit home is normally needed only once.
        """
        with self._gate:
            epoch, known = self._epoch, self._where is not None
        try:
            if state is None:
                state, _ = self.machine.status()
            homing = not known and self._homing()
        except Offline:
            self.invalidate("Lost contact. Home first.")
            return self.position()
        now = self.clock()
        with self._gate:
            if epoch != self._epoch:
                return self.position()
            if self._last is not None and now - self._last > MAX_GAP:
                self._quiet = None
            if state not in IDLE or self._last is None and state == "P_FINISH":
                self._returning = True
            self._last = now
            if state not in IDLE or homing:
                self._kept = None
            if state not in IDLE:
                if known:
                    self.invalidate("The Laserbox is working.")
                self._quiet = None
                self._saw_homing |= homing
            elif homing:
                self._quiet, self._saw_homing = None, True
            else:
                if self._quiet is None:
                    self._quiet = now
                if self._saw_homing and self._settled(now):
                    self._where, self._note = (0.0, 0.0), "Commanded position, not measured."
                    self._saw_homing = self._returning = False
                    self._home_sent = None
            if self._home_sent is not None and (
                    state not in IDLE or now - self._home_sent > HOME_TIME
                    or not self._saw_homing and self._quiet is not None and now - self._quiet > HOME_START):
                self._home_sent = None
                self._note = "Homing was not seen to finish. Look at the machine."
        return self.position()

    def _homing(self):
        # "normal" also follows a failed home. The service then reports P_ERROR,
        # which arrives within about a second, before SETTLE has passed.
        text = self.machine._call("GET", "/peripherystatus?action=laserhead").strip(b" \r\n\t\0")
        if text not in (b"homing", b"normal"):
            raise Offline("Unreadable head status.")
        return text == b"homing"

    def _settled(self, now):
        need = RETURN if self._returning and not self._saw_homing else SETTLE
        return (self._quiet is not None and self._last is not None
                and now - self._quiet >= need and now - self._last <= MAX_GAP)

    def wait(self, timeout=HOME_TIME, poll=.5) -> Position:
        """Block until the head has stopped and the machine is settled at idle."""
        end = self.clock() + timeout
        while True:
            place = self.update()
            with self._gate:
                done = not place.moving and (place.known or self._settled(self.clock()))
            if done or self.clock() >= end:
                return place
            time.sleep(poll)

    # ---------------------------------------------------------------- moves

    # `last` is asked once more in the instant before a command leaves. It returns a
    # reason to stay, or None, so that a Stop pressed during the checks still counts.

    def move_to(self, x, y, *, path_clear, feed=DEFAULT_FEED, last=lambda: None) -> float:
        """Move with the laser off to bed millimetres. Returns the estimated seconds.

        path_clear must be True: the caller has established that nothing on the
        bed reaches the head and the lid is closed. The machine cannot tell.
        """
        return self._move(lambda here: (x, y), path_clear, feed, last)

    def jog(self, dx, dy, *, path_clear, feed=DEFAULT_FEED, last=lambda: None) -> float:
        """Move by a distance. Sent as an absolute move so it stays on the bed."""
        return self._move(lambda here: (here[0]+dx, here[1]+dy), path_clear, feed, last)

    def follow_line(self, move, *, path_clear, last=lambda: None) -> float:
        """Carry out what read_move() found. Without a speed the default is used."""
        relative, x, y, feed = move

        def target(here):
            if relative:
                return here[0] + (x or 0), here[1] + (y or 0)
            return here[0] if x is None else x, here[1] if y is None else y
        return self._move(target, path_clear, DEFAULT_FEED if feed is None else feed, last)

    def jog_line(self, text, *, path_clear, last=lambda: None) -> float:
        """Carry out one GRBL "$J=" line from LightBurn, in bed millimetres.

        A faster feed than MAX_FEED is slowed down. A target off the bed is refused.
        """
        try:
            if text[:3].upper() != "$J=":
                raise ValueError("not a jog")
            modes, words = _block(_COMMENT.sub(" ", text[3:].upper()).strip(" \t"))
            if not (modes.keys() <= {"units", "distance"} and words.keys() <= {"X", "Y", "F"}
                    and modes.get("distance") in ("G90", "G91") and words.keys() & {"X", "Y"}
                    and "F" in words):
                raise ValueError("only X, Y and F with G90 or G91 are supported")
        except ValueError as exc:
            raise MotionError(f"Jog refused: {exc}.") from exc
        move = modes["distance"] == "G91", words.get("X"), words.get("Y"), words["F"]
        return self.follow_line(move, path_clear=path_clear, last=last)

    def _move(self, target, path_clear, feed, last):
        if path_clear is not True:
            raise MotionError("Confirm that the lid is closed and nothing on the bed reaches the head.")
        with self._one():
            with self._gate:
                here, epoch = self._where, self._epoch
                if here is None:
                    raise MotionError("The head position is not known. " + self._note)
            # LightBurn rounds, so tolerate a hair and clamp it.
            x, y = (min(max(round(v, 3), 0.0), top) if -.01 <= v <= top + .01 else v
                    for v, top in zip(target(here), (WIDTH, HEIGHT)))
            line = move_line(x, y, feed)
            if (x, y) == here:
                return 0.0
            self._ready()
            seconds = move_time(x - here[0], y - here[1], feed) + MARGIN
            with self._gate:
                self._allowed(epoch, last)
                self._until, self._halted = self.clock() + seconds, False
            try:
                self._send(line, epoch)
            finally:
                if self._halted:
                    self._halt()         # the first one may have overtaken the move
            with self._gate:
                self._current(epoch)
                self._until = self.clock() + seconds
                self._where = (float(x), float(y))
            self.log(f"head to X{x:g} Y{y:g}")
            return seconds

    def home(self, *, last=lambda: None):
        """Send the machine to its corner. update() or wait() sees it finish.

        Z rises first, then Y, then X. Homing cannot be halted by software.
        """
        with self._one():
            with self._gate:
                epoch = self._epoch
            self._ready()
            with self._gate:
                self._allowed(epoch, last)
                self.invalidate("Homing.")
                epoch, self._home_sent = self._epoch, self.clock()
            try:
                self._send("$H", epoch)
            except MotionError:
                with self._gate:
                    self._home_sent = None
                raise
            self.log("homing")

    def halt(self) -> bool:
        """Stop a direct move early. Returns False if none is under way.

        For moves made here only. A job is stopped with /cnc/data?action=stop.
        """
        with self._gate:
            if self.clock() >= self._until:
                return False
            self.invalidate("Stopped part way. Home first.")
            self._until, self._halted = self.clock() + MARGIN, True
        self._halt()
        return True

    def _halt(self):
        try:
            self._accepted(self.machine._call("POST", "/cnc/cmd?cmd=M22S9", timeout=2.0))
        except Offline as exc:
            raise MotionError(f"STOP NOT CONFIRMED. Switch the Laserbox off if it is moving. {exc}") from exc

    @contextmanager
    def _one(self):
        if not self._flight.acquire(blocking=False):
            raise HeadBusy("Another request is still being sent. Try again.")
        try:
            yield
        finally:
            self._flight.release()

    def _ready(self, *, lid=True):
        """Refuse unless settled at idle for a while and idle again right now."""
        self._not_busy()
        with self._gate:
            now = self.clock()
            if self._claimed:
                raise MotionError("The Laserbox is busy. " + self._claimed)
            if now < self._until or self._home_sent is not None:
                raise HeadBusy("Wait. The head is still moving.")
            if lid and self._lid is False:
                raise MotionError("The lid is open. Close it.")
            if not self._settled(now):
                raise HeadBusy("Wait. The head may still be returning from the last job." if self._returning
                               else "Wait until the Laserbox has been idle for a few seconds.")
        try:
            self.machine.verify()
            state, _ = self.machine.status()
            homing = self._homing()
        except Offline as exc:
            self.invalidate("Lost contact. Home first.")
            raise MotionError(str(exc)) from exc
        if state not in IDLE or homing:
            with self._gate:
                self.invalidate("The Laserbox was busy.")
                self._saw_homing = homing
            if state in IDLE:
                raise HeadBusy("Wait. The head is still homing.")
            raise MotionError(f"The Laserbox is not idle ({state}).")
        self._not_busy()

    def _not_busy(self):
        why = self.busy()            # never called while _gate is held
        if why:
            raise MotionError(str(why))

    def _current(self, epoch):
        if epoch != self._epoch:
            raise MotionError("Interrupted. " + self._note)

    def _allowed(self, epoch, last):
        self._current(epoch)
        why = last()
        if why:
            raise MotionError(str(why))

    def _send(self, line, epoch):
        try:
            self._accepted(self.machine._call("POST", "/cnc/cmd?cmd=" + line, timeout=2.0))
        except Offline as exc:
            with self._gate:
                if epoch == self._epoch:
                    self.invalidate("A command may or may not have arrived. Home first.")
            raise MotionError(f"It is not known whether the head moved. {exc}") from exc

    @staticmethod
    def _accepted(data):
        try:
            if json.loads(data).get("result") == "ok":
                return
        except (ValueError, AttributeError):
            pass
        raise Offline(f"The Laserbox refused the command: {data[:80]!r}")

    # -------------------------------------------------------- jobs and lid

    def claim(self, reason="A job is being sent."):
        """Call just before an upload or a measurement.

        Raises MotionError if the head may be moving. The machine reports idle
        while it still homes after the last job, and it throws away job lines
        that arrive then. No move or home can be sent from here until release().
        """
        with self._one():
            with self._gate:
                epoch = self._epoch
            self._ready(lid=False)
            with self._gate:
                self._current(epoch)
                before = self._where, self._note, self._quiet
                self._claimed = str(reason)
                self.invalidate(reason)
                self._kept = before, self._epoch

    def release(self, reason="The job has ended. Waiting for the head to home.", *, used=True):
        """The job or measurement ended, was cancelled, failed or was lost.

        used=False: nothing was sent after claim(), so the head is still where it was.

        The service clears its head status when a job starts, so having seen
        "homing" while the job ran still counts for the home after it.
        """
        with self._gate:
            self._claimed = None
            if not used:
                if self._kept and self._kept[1] == self._epoch:
                    self._where, self._note, self._quiet = self._kept[0]
                return
            self._returning = True
            self._drop(reason)

    def note_event(self, text):
        """Feed status texts from the port 8081 WebSocket, if one is connected."""
        text = text.strip("\0 \r\n\t")
        with self._gate:
            if text == "Wx01":
                self._lid = False
                self.invalidate("The lid was opened. Home first.")
            elif text == "Wx02":
                self._lid = True
            elif text.startswith("Qx14"):
                self._home_sent = None
                self.invalidate("Homing failed. Look at the machine.")

    def events_lost(self):
        """The WebSocket dropped, so the lid state is no longer known."""
        with self._gate:
            self._lid = None


class MovePermission:
    """The owner's own word that the bed is clear and the lid is closed.

    The machine cannot tell and LightBurn cannot ask, so every direct move needs
    this. It is always off at first, lasts minutes, and ends early for the reasons
    Driver.end_moves() is called with. `problem` returns why the head must not move
    now, or None. It is asked again before each move.
    """
    MINUTES, LONGEST = 10, 30

    def __init__(self, problem, *, say=lambda text: None, clock=time.monotonic, wall=time.time):
        self.problem, self.say, self.clock, self.wall = problem, say, clock, wall
        self._lock = threading.Lock()
        self._given = None           # owner, end, end by the wall clock, lease, last heard

    def allow(self, owner, minutes=MINUTES, *, lease=None):
        """A client without a lasting connection passes `lease` seconds and calls touch()."""
        if not 0 < minutes <= self.LONGEST:
            raise MotionError(f"Choose 1 to {self.LONGEST} minutes.")
        why = self.problem()
        if why:
            raise MotionError("Moving stays off. " + why)
        now = self.clock()
        with self._lock:
            self._given = [owner, now + minutes*60, self.wall() + minutes*60, lease, now]
        self.say(f"Moving the head is ON for {minutes:g} minutes, laser off. You confirm that the lid is closed "
                 "and nothing on the bed is taller than the material. Stay at the Laserbox.")

    def touch(self, owner):
        with self._lock:
            if self._given and self._given[0] == owner:
                self._given[4] = self.clock()

    def end(self, reason, owner=None):
        """Withdraw it, if it was given by `owner` or by anyone. True if it was on."""
        with self._lock:
            if not self._given or owner is not None and self._given[0] != owner:
                return False
            self._given = None
        self.say("Moving the head is OFF. " + reason)
        return True

    def on(self):
        with self._lock:
            if not self._given:
                return False
            owner, until, until_wall, lease, heard = self._given
            now = self.clock()
            if lease is None or now - heard <= lease:
                # The monotonic clock can stand still while a Mac sleeps.
                if now < until and self.wall() < until_wall:
                    return True
                why = "The time is up."
            else:
                why = "The page that allowed it was closed."
        self.end(why, owner)
        return False

    def refusal(self):
        """Why a move must not be sent now, or None."""
        if not self.on():
            return ("Moving the head is off. Clear the bed, close the lid, stay at the Laserbox "
                    "and type $MOVE in LightBurn's Console first.")
        return self.problem()
