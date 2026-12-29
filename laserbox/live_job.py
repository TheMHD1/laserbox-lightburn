"""Convert one LightBurn GRBL program into the original Laserbox's job format.

Pure text in, pure text out. Coordinates are bed millimetres from the top left.
The reasons behind each choice, and what has only been emulated, are in
analysis/live/jobs.md and speed.md.
"""
from __future__ import annotations

from array import array
from bisect import bisect_right
from dataclasses import dataclass, field
from functools import lru_cache
import io
from math import atan2, ceil, cos, hypot, pi, radians, sin, tau
import re

from .connect.arcs import expand_arc
from .preview import MAX_LINES, _COMMENT, _block

WIDTH, HEIGHT = 490.0, 290.0     # stock editor bed, origin top left, X right, Y down
FOCUS_MM = 21.0                  # stock rule: Z = -(21 - material thickness)
MAX_THICKNESS = 20.0
MAX_POWER = 1000.0               # stock scale: S1000 = 100 %
MAX_FEED = 330 * 60.0            # fastest speed the stock editor offers
FAST_FEED = 5000                 # stock switches engraving to fast mode above this
MAX_MOVES = 1_500_000

# Compiled defaults of the ST407 motion app, in mm/s and mm/s2. An axis counts
# as soon as it is written on a line, even when it does not move.
X_ONLY, WITH_Y = (350.0, 2800.0), (200.0, 800.0)
START_SPEED = 5.0                # every group of moves starts and ends at this speed
MOTOR_STEP = .01125              # mm
FOCUS_SPEED = 4.0                # top speed of Z, mm/s
BARRIER = 700                    # queued records after which no later line can be read early
START_WAIT = 1.5                 # seconds; the service's own start commands took under one
SCALED_LIMIT = 250 * 60          # above this M4 leaves the controller little time
SAME_LINE = cos(radians(6))      # the controller joins moves that turn less than this
CHORD = radians(5)               # largest turn between the chords of an arc
TINY = 22                        # moves below two motor steps join the next one, microns

BUSY = 3000                      # 100 mm/s at the finest stock pitch of 0.034 mm
OFF_BED = 50.0                   # furthest unpowered travel that is trimmed, mm
ROW_PITCH = 500                  # widest row spacing treated as engraving, microns
MIN_ROWS = 5
SPARE = 1000                     # added to the computed run-up, microns
REACH = 50_000                   # longer G0 moves along a row stay plain travel, microns
LOW_POWER = 100                  # 10 % left no mark on 3 mm acrylic, 16 % engraved well
SLOW_CUT = 4                     # slowest cut in the stock material list, mm/s

_NUMBER = r"-?\d{1,6}(?:\.\d{1,9})?"
_PLAIN = re.compile(rf"(?:G([01]))? ?(?:X({_NUMBER}))? ?(?:Y({_NUMBER}))? ?"
                    rf"(?:S({_NUMBER}))? ?(?:F({_NUMBER}))?")


class JobError(ValueError):
    """The job was refused before anything reached the machine."""


# Every line convert() writes in a job without laser. The numbers of M15, M18, M19, M34 and
# M6 switch other things. The only powers are the S of G0, G1, M3, M4 and M104.
_DARK = re.compile(r"(?:G[01](?: [XYZF]-?[0-9.]+)*(?: S0(?:\.0*)?)?|M(?:3|4|104) S0|M34 S[01]|M15 S[01]|M19 S1|M18 S0"
                   r"|M6 P1|M3[23] P10|G4 P[0-9.]+|standard|)")


def laser_off(gcode):
    """True if every power in a converted job is 0. A line it does not know counts as laser on."""
    return all(_DARK.fullmatch(line) for line in gcode.split("\n"))


@dataclass(frozen=True)
class Job:
    gcode: str
    bounds: tuple[float, float, float, float]
    moves: int
    peak_power: float
    peak_feed: float
    raster: bool
    marked: tuple[float, float, float, float] | None = None   # powered moves only
    seconds: float = 0.0                                      # focus and motion, estimated
    trimmed: float = 0.0                                      # mm of travel cut at the bed edge
    run_up: float = 0.0                                       # mm added beside engraving rows
    cuts: bool = True                                         # has powered moves outside engraving
    air: str = "on"                                           # what the machine will do
    warnings: tuple[str, ...] = ()
    path: tuple = field(default=(), repr=False, compare=False)   # X, Y in microns, power

    @property
    def fires(self):
        return self.peak_power > 0

    def summary(self, thickness):
        x0, y0, x1, y1 = self.marked or self.bounds
        if self.fires:
            kind = ("engraving and cut" if self.raster and self.cuts else
                    "engraving" if self.raster else "cut/line")
            kind += f" job, max power {self.peak_power/10:g}%"
        else:
            kind = "outline only, laser off"
        text = (f"{kind}, X{x0:g}-{x1:g} Y{y0:g}-{y1:g} mm, material {thickness:g} mm, "
                f"about {_clock(self.seconds)}")
        if self.fires or self.air != "on":
            text += f", air assist {self.air}"
        if self.run_up:
            text += f", {self.run_up:.1f} mm of laser-off run-up beside the engraving"
        if self.trimmed:
            text += f", {self.trimmed:.1f} mm of laser-off overscan trimmed at the bed edge"
        return text

    def outline(self, limit=5000):
        """Simplified polylines for display, never for making a job.

        Returns {"powered", "travel", "tolerance_mm"}. Each polyline is a list
        of [x, y] in bed millimetres. Both lists together hold at most `limit`
        segments. Engraving rows are joined across short gaps, then thinned.
        """
        return _outline(self.path, limit)


def _clock(seconds):
    if seconds < 60:
        return f"{max(1, round(seconds))} s"
    minutes = round(seconds / 60)
    return f"{minutes} min" if minutes < 60 else f"{minutes//60} h {minutes%60} min"


# ------------------------------------------------------------------- reading

class _Moves:
    """Kept moves as flat arrays, because a photo has around a million of them."""

    def __init__(self):
        self.x, self.y = array("i"), array("i")        # microns
        self.power, self.feed = array("H"), array("d")
        self.rapid, self.mode = array("B"), array("B")
        self.trimmed = 0.0
        self.edge_line = None
        self.air = array("B")         # LightBurn's Air switch

    def __len__(self):
        return len(self.x)

    def is_tiny(self, power, feed, rapid, mode):
        """The last move is minute and the new one continues it unchanged."""
        return (len(self.x) > 1 and abs(self.x[-1] - self.x[-2]) <= TINY
                and abs(self.y[-1] - self.y[-2]) <= TINY and not rapid and not self.rapid[-1]
                and self.power[-1] == power and self.feed[-1] == feed and self.mode[-1] == mode)


def _smooth(start, path, i, j):
    """Split arc chords that turn so far that the head would brake at each corner."""
    cx, cy = start[0] + i, start[1] + j
    out, (x, y) = [], start
    for u, v in path:
        a = atan2(y - cy, x - cx)
        turn = (atan2(v - cy, u - cx) - a + pi) % tau - pi
        parts, radius = ceil(abs(turn) / CHORD - 1e-6), hypot(x - cx, y - cy)
        out += [(cx + radius * cos(a + turn*k/parts), cy + radius * sin(a + turn*k/parts))
                for k in range(1, parts)]
        out.append((u, v))
        x, y = u, v
    return out


def _limit(value, name, top):
    if value is None:
        return top
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not (0 if name == "power" else 1) <= value < float("inf")):
        raise JobError(f"The {name} limit is not usable: {value!r}.")
    return min(value, top)


def _read(text, max_power, max_feed):
    out = _Moves()
    motion, laser, power, feed, air = "G0", 5, 0, 0.0, True
    absolute = relative = ended = False
    x = y = None                 # programmed position, may be off the bed
    start_off = False
    sx = sy = None               # motor steps of the last kept move
    number = 0
    plain = _PLAIN.fullmatch
    for number, raw in enumerate(io.StringIO(text, newline=None), 1):
        if number > MAX_LINES:
            raise JobError("The job has too many lines.")
        line = raw.strip(" \t\n")
        if not line:
            continue
        try:
            found = None if ended else plain(line)
            if found:
                g, wx, wy, ws, wf = found.groups()
                if g:
                    motion = "G" + g
                words = None
                wx = None if wx is None else float(wx)
                wy = None if wy is None else float(wy)
                ws = None if ws is None else float(ws)
                wf = None if wf is None else float(wf)
            else:
                line = _COMMENT.sub(" ", line).strip(" \t")
                if not line:
                    continue
                if ended:
                    if line.upper() in ("M2", "M02"):
                        continue
                    raise ValueError("commands after the end of the program.")
                modes, words = _block(line)
                if "distance" in modes:      # LightBurn engraves in G91 after an absolute G0
                    relative = modes["distance"] == "G91"
                    absolute |= not relative
                motion = modes.get("motion", motion)
                laser = int(modes["laser"][1]) if "laser" in modes else laser
                if "coolant" in modes:
                    air = modes["coolant"] != "M9"
                ended = "end" in modes
                wx, wy, ws, wf = (words.get(k) for k in "XYSF")
            if ws is not None:
                if not 0 <= ws <= MAX_POWER:
                    raise ValueError(f"power S{ws:g} is outside 0-1000.")
                power = int(ws)          # the controller drops the fraction too
            if wf is not None:
                feed = wf
                if not 0 < feed <= MAX_FEED:
                    raise ValueError(f"speed {feed/60:g} mm/s is outside this machine's 330 mm/s.")
            curve = bool(words) and bool(words.keys() & {"I", "J", "R"})
            if not (curve or wx is not None or wy is not None):
                continue
            if not absolute:
                raise ValueError("movement before G90 absolute mode.")
            if relative:
                if x is None:
                    raise ValueError("the job starts with a relative move. Set Start From to Absolute Coords.")
                # Whole ten-thousandths, so that long rows of small steps cannot drift.
                nx, ny = round(x + (wx or 0), 4), round(y + (wy or 0), 4)
            elif x is None and (wx is None or wy is None):
                raise ValueError("the first move needs both X and Y.")
            else:
                nx, ny = x if wx is None else wx, y if wy is None else wy
            if motion in ("G2", "G3"):
                if x is None or not curve:
                    raise ValueError("incomplete arc.")
                path = expand_arc((x, y), (nx, ny), motion == "G2",
                                  i=words.get("I"), j=words.get("J"), r=words.get("R"))
                if "R" not in words:
                    path = _smooth((x, y), path, words.get("I", 0), words.get("J", 0))
            elif curve:
                raise ValueError("arc offsets on a straight move.")
            else:
                path = ((nx, ny),)
            rapid = motion == "G0"
            if not rapid and feed <= 0:
                raise ValueError("cutting move without a speed.")
            active = 0 if rapid or laser == 5 else power
            speed = feed
            if active:
                if not len(out):
                    raise ValueError("the first move has the laser on, which would burn a line from "
                                     "the home corner. Start with a G0 move.")
                if active > max_power:
                    raise ValueError(f"power {active/10:g}% is above the "
                                     f"{max_power/10:g}% limit that was set.")
                if feed > max_feed * 1.000001:
                    raise ValueError(f"cutting speed {feed/60:g} mm/s is above the "
                                     f"{max_feed/60:g} mm/s limit that was set.")
            elif feed > max_feed:
                speed = max_feed         # laser off, so only the travel time changes
            for x, y in path:
                # LightBurn rounds, so tolerate a hair and clamp it.
                off = not (-.01 <= x <= WIDTH+.01 and -.01 <= y <= HEIGHT+.01)
                if off or (active and start_off):
                    past = max(-x, x-WIDTH, -y, y-HEIGHT)
                    if active or past > OFF_BED:
                        raise ValueError(f"X{x:g} Y{y:g} is off the {WIDTH:g} x {HEIGHT:g} mm bed.")
                    out.trimmed = max(out.trimmed, past)
                    out.edge_line = out.edge_line or number
                start_off = off
                ux = round(min(max(x, 0.), WIDTH) * 1000)
                uy = round(min(max(y, 0.), HEIGHT) * 1000)
                tx, ty = ux * 8888 // 100000, uy * 8888 // 100000
                if tx == sx and ty == sy:
                    continue             # shorter than one motor step, nothing would move
                sx, sy = tx, ty
                if out.is_tiny(active, speed, rapid, laser):
                    out.x[-1], out.y[-1] = ux, uy
                    continue
                out.x.append(ux)
                out.y.append(uy)
                out.power.append(active)
                out.feed.append(speed)
                out.rapid.append(rapid)
                out.mode.append(laser)
                out.air.append(air)
            if len(out) > MAX_MOVES:
                raise ValueError("too many moves.")
        except ValueError as exc:
            raise JobError(f"Line {number}: {exc}") from exc
    if not ended:
        raise JobError("The job is incomplete (no M2 at the end).")
    if not len(out):
        raise JobError("The job has no movement.")
    return out


# ----------------------------------------------------------------- engraving

@dataclass
class _Fill:
    """Neighbouring parallel rows with one speed. axis 0 runs along X."""
    axis: int
    feed: float
    mode: int
    rows: list            # (start, end, first powered, last powered) move numbers
    place: int            # position of the last row, microns
    peak: int = 0         # darkest shade
    distinct: int = 1
    air: int = 1
    need: int = 0         # run-up that the speed needs, with some to spare, microns
    x_only: bool = True
    ends: list = field(default_factory=list)      # where each row really starts and ends
    run_up: int = 0       # added laser-off run-up, microns

    @property
    def limits(self):
        return X_ONLY if self.x_only and not self.axis else WITH_Y


def _find_fills(m):
    x, y, power, rapid, feed, mode, air = m.x, m.y, m.power, m.rapid, m.feed, m.mode, m.air
    found, fill, n, i = [], None, len(m), 1

    def flush():
        if fill and fill.distinct >= MIN_ROWS:
            found.append(fill)

    while i < n:
        dx, dy = x[i] != x[i-1], y[i] != y[i-1]
        if dx and dy:
            if power[i]:
                flush()
                fill = None
            i += 1
            continue
        along, across = (x, y) if dx else (y, x)
        place, ahead = across[i], along[i] > along[i-1]
        first = last = None
        j = i
        while (j < n and across[j] == place and along[j] != along[j-1]
               and (along[j] > along[j-1]) == ahead):
            if power[j]:
                if first is None:
                    first = j
                elif feed[j] != feed[first] or mode[j] != mode[first] or air[j] != air[first]:
                    break
                last = j
            j += 1
        if first is not None:
            a, b = i, j
            # A G0 run-up (a LightBurn device option) becomes a laser-off G1.
            while rapid[a] and abs(along[a] - along[a-1]) > REACH:
                a += 1
            while rapid[b-1] and abs(along[b-1] - along[b-2]) > REACH:
                b -= 1
            axis = 0 if dx else 1
            if (fill and fill.axis == axis and fill.feed == feed[first]
                    and fill.mode == mode[first] and fill.air == air[first]
                    and abs(place - fill.place) <= ROW_PITCH):
                fill.distinct += place != fill.place
                fill.place = place
                fill.rows.append((a, b, first, last))
            else:
                flush()
                fill = _Fill(axis, feed[first], mode[first], [(a, b, first, last)], place,
                             air=air[first])
            fill.peak = max(fill.peak, max(power[first:last+1]))
        i = j
    flush()
    return found


def _run_up(feed, limits):
    """Distance from the start speed to the full speed, mm."""
    cap, accel = limits
    speed = min(feed / 60, cap)
    return max(0.0, (speed**2 - START_SPEED**2) / (2 * accel))


@lru_cache(4096)
def _profile(speed, accel, slant):
    """The controller's 64 speed levels: (shortest move that reaches each, seconds, speed).

    A level lasts at least one motor step on the way up and half a step on the
    way down. That makes short and slow moves slower than an ideal ramp.
    """
    tick = (speed - START_SPEED) / accel / 64
    gain, q, step = accel * tick, accel * tick * tick / 2, MOTOR_STEP / slant
    stop = [START_SPEED * tick * n + q * n * n for n in range(65)]     # braking distances
    reach, spent, speeds = [0.0], [0.0], [START_SPEED]
    up = up_time = 0.0
    for n in range(1, 65):
        left, time = stop[n], up_time
        for k in range(n - 1, 0, -1):
            part = min(left, max(step / 2, left - stop[k]))
            time += part / (START_SPEED + k * gain)
            left -= part
        reach.append(up + stop[n])
        spent.append(time + left / START_SPEED)
        speeds.append(START_SPEED + n * gain if n > 1 else START_SPEED)
        part = max(1, ceil(q * (2*n - 1) / step - 1e-6)) * step
        up += part
        up_time += part / speeds[n]
    return reach, spent, speeds


def _group_time(length, feed, limits, slant=1.0):
    """Seconds for one group of joined moves. slant is the larger part of its direction."""
    cap, accel = limits
    speed = min(feed / 60, cap)
    if speed <= START_SPEED:
        return length / max(speed, .64)
    reach, spent, speeds = _profile(speed, accel, slant)
    n = bisect_right(reach, length) - 1
    return spent[n] + (length - reach[n]) / speeds[n]


def _slant(dx, dy):
    dx, dy = abs(dx), abs(dy)
    return round(max(dx, dy) / hypot(dx, dy), 1) if dx and dy else 1.0


# ------------------------------------------------------------------- writing

def _mm(microns):
    whole, part = divmod(microns, 1000)
    return f"-{whole}.{part:03d}" if microns else "0.000"      # the machine counts away from its corner


class _Writer:
    """Builds the job. Its rules keep the beam and the speed predictable.

    - The controller takes a joined group's speed from its first move, so every
      run of G1 lines has one feed and one set of axes. A change needs a break.
    - The beam stays on through G4 and M34 after a powered move, and M4 S0 does
      not help. A break is a G0 to where the head already is. It moves nothing,
      turns the output off and ends the group. The stock app ends paths this way.
    """

    def __init__(self, max_feed, fast_travel=False, fast_gaps=False):
        self.max_feed = max_feed
        self.fast_travel, self.fast_gaps = fast_travel, fast_gaps
        self.out = []
        self.x = self.y = 0          # microns
        self.run = None              # (feed, axes) of the open run of G1 lines
        self.placed = False          # the last line was a G0 with both axes
        self.feed = self.laser = None
        self.fast = False
        self.air = 1
        self.bare = False            # a cut runs without air
        self.rapid_feed = 0
        self.seconds = 0.0
        self.group = 0.0             # length of the open group, mm
        self.slant = 1.0
        self.heading = None

    def close(self):
        """Finish the open group and make sure the beam is off."""
        if self.run is not None:
            self.out.append(f"G0 X{_mm(self.x)}\n")
            self.end_run()

    def end_run(self):
        self.end_group()
        self.run = None

    def end_group(self):
        if self.group:
            self.seconds += _group_time(self.group, *self.run, self.slant)
        self.group, self.heading = 0.0, None

    def section(self, laser, fast):
        self.close()
        if (laser, fast) == (self.laser, self.fast):
            return                   # nothing would change, so the 0.1 s is not needed
        self.rapid_feed = min(15000 if fast or self.fast_travel else 8000, self.max_feed)
        self.out.append(f"G4 P0.1\nM104 S0\nM{laser} S0\nM34 S{int(fast)}\nG0 F{self.rapid_feed:g}\n"
                        "M32 P10\nM33 P10\n")
        self.laser, self.fast = laser, fast
        self.seconds += .1
        self.placed = False

    def switch_air(self, on):
        """Change air between two layers.

        M15 acts when it is read, while up to 699 records still wait. So the
        queue is first filled with records that change nothing, and the line is
        read only after the layer before it has ended. See air.md.
        """
        if on == self.air:
            return
        self.end_run()
        self.out.append(f"G0 X{_mm(self.x)} Y{_mm(self.y)}\n"           # beam off
                        + f"M34 S{int(self.fast)}\n" * BARRIER + f"M15 S{on}\n")
        if on:
            self.out.append("G4 P1\n")                                 # the pump starts up
            self.seconds += 1
        self.air, self.placed = on, True

    def plan_travel(self, dx, dy, quick):
        """(seconds, whether X goes first on its own). X alone may use its higher limits."""
        dx, dy = abs(dx) / 1000, abs(dy) / 1000
        both = _group_time(hypot(dx, dy), self.rapid_feed, WITH_Y, _slant(dx, dy))
        if quick and dx > dy:
            split = _group_time(dx, self.rapid_feed, X_ONLY) + _group_time(dy, self.rapid_feed, WITH_Y)
            if split < both - .002:
                return split, True
        return both, False

    def travel(self, x, y, quick=False):
        """Travel that ends with a G0 with both axes, so nothing later uses an old X or Y.

        The controller queues every G0 at power 0. X alone is quicker, but the
        stock app is only known to move that way in fast mode.
        """
        self.end_run()
        seconds, split = self.plan_travel(x - self.x, y - self.y,
                                          quick or self.fast or self.fast_travel)
        if split:
            self.out.append(f"G0 X{_mm(x)}\n")
        self.out.append(f"G0 X{_mm(x)} Y{_mm(y)}\n")
        self.seconds += seconds
        self.x, self.y, self.placed = x, y, True

    def leave(self, x, y):
        """The last travel. The machine homes right after it, as the stock footer does at F10000."""
        self.close()
        feed = max(self.rapid_feed, min(10000, self.max_feed))
        if feed != self.rapid_feed:
            self.rapid_feed = feed
            self.out.append(f"G0 F{feed:g}\n")
        self.travel(x, y, quick=True)

    def set_run(self, feed, limits):
        if self.run != (feed, limits):
            self.close()
            self.run = feed, limits
        if feed != self.feed:
            self.out.append(f"G1 F{feed:g}\n")
            self.feed = feed

    def cut(self, x, y, power, feed, laser):
        """One G1 with both axes, as the stock app writes vector paths."""
        self.bare |= bool(power) and not self.air
        if power and laser != self.laser:
            self.laser = laser
            self.out.append(f"M{laser} S0\n")
        self.set_run(feed, WITH_Y)
        dx, dy = (x - self.x) / 1000, (y - self.y) / 1000
        length = hypot(dx, dy)
        if length:
            ux, uy = dx / length, dy / length
            if self.heading and ux*self.heading[0] + uy*self.heading[1] < SAME_LINE:
                self.end_group()
            if not self.group:
                self.slant = round(max(abs(ux), abs(uy)), 1)
            self.heading = ux, uy
            self.group += length
        self.out.append(f"G1 X{_mm(x)} Y{_mm(y)} S{power}\n")
        self.x, self.y, self.placed = x, y, False

    def row(self, points, power, fill):
        """One engraving row at one speed, white gaps included, as the stock app does.

        points are positions along the row, power is what each move there gets.
        """
        if not self.placed:              # never trust an older Y for a row
            self.travel(self.x, self.y)
        self.set_run(fill.feed, fill.limits)
        out, last = self.out, len(points) - 1
        lead, tail = ("G1 X", "") if fill.limits is X_ONLY else ("G1 X", f" Y{_mm(self.y)}")
        if fill.axis:
            lead, tail = f"G1 X{_mm(self.x)} Y", ""
        start = begin = self.y if fill.axis else self.x      # of the open group, of this stretch
        way = 1 if points[last] > begin else -1
        self.slant = 1.0
        for i, place in enumerate(points):
            if i != last and power[i] == power[i+1]:         # same power goes on, one line is enough
                continue
            if self.fast_gaps and not power[i] and begin != start and i != last:
                jump = self.gap_jump(abs(place - begin), fill)
                if jump:
                    stop, begin = begin + way * fill.need, place - way * fill.need
                    out.append(f"{lead}{_mm(stop)}{tail} S0\nG0{lead[2:]}{_mm(begin)}{tail}\n")
                    self.group = abs(stop - start) / 1000
                    self.end_group()
                    self.seconds += jump
                    start = begin
            out.append(f"{lead}{_mm(place)}{tail} S{power[i]}\n")
            begin = place
        self.group = abs(points[last] - start) / 1000
        if fill.axis:
            self.y = points[last]
        else:
            self.x = points[last]
        self.placed = False

    def gap_jump(self, gap, fill):
        """Seconds of G0 across a white gap, or 0 where staying at row speed is as quick."""
        rest = (gap - 2 * fill.need) / 1000
        if rest <= 0:
            return 0
        jump = _group_time(rest, self.rapid_feed, fill.limits)
        speed = min(fill.feed / 60, fill.limits[0])
        stops = _group_time(100, fill.feed, fill.limits) - 100 / speed
        return jump if jump + stops + .005 < rest / speed else 0


def _write(m, fills, thickness, max_feed, warn, fast_travel, fast_gaps, trim_overscan):
    w = _Writer(max_feed, fast_travel, fast_gaps)
    rate = lambda feed: f"{min(feed, max_feed):g}"
    first = next((i for i in range(len(m)) if m.work[i]), 0)
    w.air = m.air[first]
    # M15 is the air pump alone. M19 S0 would stop the fans too. The board reads the
    # first lines before the service sends its own M19 S1 at the start, which switches
    # the pump on again (seen on the machine, 29 December 2026). So this M15 is read
    # only after a dark wait.
    still = "" if w.air else f"G4 P{START_WAIT:g}\n" + "M34 S0\n" * BARRIER + "M15 S0\n"
    w.out.append(f"G0 Z-{FOCUS_MM - thickness:.2f}\nstandard\nM34 S0\nM4 S0\nG1 F{rate(1000)}\n"
                 f"M19 S1\nM18 S0\nG0 F{rate(10000)}\n{still}")
    w.seconds = (FOCUS_MM - thickness) / FOCUS_SPEED + (0 if w.air else START_WAIT)
    done, cuts, n = 0, set(), len(m)      # cuts: (power, feed, mode) outside engraving
    dark = not any(m.power)

    def vector(end):
        """Everything up to the last powered move before `end`, then return."""
        nonlocal done
        stop = end
        while stop > done and not m.power[stop-1]:
            stop -= 1
        if stop == done and not dark:
            return
        if dark:
            stop = n
        while stop < end and _in_line(m, stop):      # its run-out, or it would slow down while lit
            stop += 1
        cuts.update(c for c in zip(m.power[done:stop], m.feed[done:stop], m.mode[done:stop]) if c[0])
        w.section(4, False)
        for i in range(done, stop):
            if m.air[i] != w.air and (m.rapid[i] or m.work[i]):
                after = next((k for k in range(i, n) if m.work[k]), i)
                if m.work[after]:
                    w.switch_air(m.air[after])
            if m.rapid[i]:
                if dark or i + 1 == stop or not m.rapid[i+1]:
                    w.travel(m.x[i], m.y[i])
                continue
            w.cut(m.x[i], m.y[i], m.power[i], m.feed[i], m.mode[i])
        done = stop

    for fill in fills:
        vector(fill.rows[0][0])
        _plan_fill(m, fill, warn, trim_overscan)
        w.switch_air(fill.air)
        w.section(fill.mode, fill.feed > FAST_FEED)
        lines = length = 0
        along, side = (m.y, m.x) if fill.axis else (m.x, m.y)
        _join_rows(fill, side, w)
        for (start, _, lit_from, lit_to), (first, final) in zip(fill.rows, fill.ends):
            begin = (side[start-1], first) if fill.axis else (first, side[start-1])
            if begin != (w.x, w.y):
                w.travel(*begin)
            points, power = along[lit_from:lit_to+1], m.power[lit_from:lit_to+1]
            if first != along[lit_from-1]:
                points.insert(0, along[lit_from-1])
                power.insert(0, 0)
            if final != along[lit_to]:
                points.append(final)
                power.append(0)
            before = len(w.out)
            w.row(points, power, fill)
            lines += len(w.out) - before
            length += abs(points[-1] - first) / 1000
        done = fill.rows[-1][1]
        if lines / length * min(fill.feed / 60, fill.limits[0]) > BUSY:
            warn(f"This engraving has more than {BUSY:,} lines a second, more than the stock presets "
                 "send. If it stutters, use a coarser image or a lower speed.")
    vector(n)
    if done < n:
        w.leave(m.x[-1], m.y[-1])
    w.close()
    w.out.append(f"M4 S0\nG0\nM4 S0\nG4 P0.1\nM34 S0\nG0 F{rate(10000)}\nM6 P1\n\n")
    if w.bare:
        warn("Air assist is off for a cut. Flames are more likely and smoke can reach the lens.")
    return "".join(w.out), w.seconds, cuts


def _in_line(m, i):
    """Move i is a laser-off G1 that the controller joins to the one before it."""
    if m.rapid[i] or m.feed[i] != m.feed[i-1] or i < 2:
        return False
    a, b = m.x[i-1] - m.x[i-2], m.y[i-1] - m.y[i-2]
    u, v = m.x[i] - m.x[i-1], m.y[i] - m.y[i-1]
    return a*u + b*v > SAME_LINE * hypot(a, b) * hypot(u, v)


def _plan_fill(m, fill, warn, trim_overscan=False):
    """Choose where rows start and end, and constant or scaled power.

    The stock app adds 20 mm of laser-off run-up to every row. Here a row that
    LightBurn gave too little is lengthened to what the speed needs, never past
    the bed edge. If every row is then at full speed while lit, constant power
    (M3) is right and is what the stock app uses. Otherwise LightBurn's own
    choice stays, because scaled power (M4) evens out the slow ends.
    """
    limits, along = fill.limits, m.y if fill.axis else m.x
    edge = round((HEIGHT if fill.axis else WIDTH) * 1000)
    need = ceil(_run_up(fill.feed, limits) * 1000)
    fill.need = need + SPARE
    room = edge
    for start, end, first, last in fill.rows:
        ends = []
        for lit, outer, way in ((along[first-1], along[start-1], -1), (along[last], along[end-1], 1)):
            way *= 1 if along[last] > along[first-1] else -1
            if abs(outer - lit) < need:
                outer = min(max(lit + way * fill.need, 0), edge)
                fill.run_up = fill.need
            elif trim_overscan and abs(outer - lit) > fill.need:
                outer = lit + way * fill.need
            room = min(room, abs(outer - lit))
            ends.append(outer)
        fill.ends.append(ends)
    speed = fill.feed / 60
    if room < need:
        advice = (f"Engraving at {speed:g} mm/s needs {need/1000:.1f} mm of free bed beside the art, "
                  f"there is {room/1000:.1f} mm")
        if fill.feed > SCALED_LIMIT:
            raise JobError(f"{advice}. Move the art away from the bed edge or engrave slower.")
        if need > 300:
            warn(f"{advice}. Row ends may come out uneven. Move the art or engrave slower.")
    elif not fill.axis:
        fill.mode = 3
    if speed > limits[0]:
        warn(f"This engraving runs at {limits[0]:g} mm/s at most, not {speed:g}, so it burns deeper.")
    if fill.axis:
        warn("Engraving rows run along Y. The stock app only engraves along X, which is quicker. "
             "Use a scan angle of 0.")


def _join_rows(fill, side, w):
    """Let one row's laser-off end meet the next row's start where that saves time.

    Rows of filled text and round shapes end at different places. Running on
    at row speed, or starting further out, avoids an extra stop between them.
    Run-ups only get longer and every row keeps its direction.
    """
    speed = min(fill.feed / 60, fill.limits[0])

    def travel(gap, across):
        return w.plan_travel(*((across, gap) if fill.axis else (gap, across)), w.fast or w.fast_travel)[0]

    for k in range(1, len(fill.rows)):
        old, new = fill.ends[k-1], fill.ends[k]
        gap = new[0] - old[1]
        across = side[fill.rows[k][0]-1] - side[fill.rows[k-1][0]-1]
        if gap and abs(gap) / 1000 / speed + travel(0, across) < travel(gap, across):
            if (gap > 0) == (old[1] > old[0]):
                old[1] = new[0]
            elif (gap > 0) == (new[1] > new[0]):
                new[0] = old[1]


def _bounds(m, only_powered=False):
    if not only_powered:
        return min(m.x)/1000, min(m.y)/1000, max(m.x)/1000, max(m.y)/1000
    x0 = y0 = 10**9
    x1 = y1 = -1
    for i, power in enumerate(m.power):
        if power:
            for k in (i-1, i) if i else (i,):
                x, y = m.x[k], m.y[k]
                x0, x1 = min(x0, x), max(x1, x)
                y0, y1 = min(y0, y), max(y1, y)
    return x0/1000, y0/1000, x1/1000, y1/1000


# ---------------------------------------------------------------- conversion

def convert(text: str, thickness: float, *, max_power: float | None = None,
            max_speed: float | None = None, x_only_rows: bool = True, air: str = "auto",
            air_per_layer: bool = False, fast_travel: bool = False, fast_gaps: bool = False,
            trim_overscan: bool = False) -> Job:
    """Turn one absolute LightBurn program into a stock-format job.

    max_power (S units) and max_speed (mm/s) are optional owner limits. A cut
    above either one is refused, because clipping it would change the burn.
    Travel with the laser off is written at the limit instead.
    x_only_rows=False writes X and Y on engraving rows, which makes the
    controller slower. It exists for a side-by-side test.

    air is "auto" (LightBurn's Air switch), "on" or "off" for the whole job.
    In "auto", a job that wants air for only some layers keeps it on throughout
    unless air_per_layer is true. That must wait until the job from
    laserbox/tools/make_air_test.py has shown the order on the machine.

    The other three save time and are off because a mark might look different.
    fast_travel: G0 up to 250 mm/s between cuts, X with its higher limits.
    fast_gaps: G0 across wide white gaps in engraving rows, with a new run-up.
    trim_overscan: no more run-up than the speed needs plus 1 mm.
    """
    if air not in ("auto", "on", "off"):
        raise JobError(f"Air assist can be auto, on or off, not {air!r}.")
    if not isinstance(thickness, (int, float)) or not 0 <= thickness <= MAX_THICKNESS:
        raise JobError(f"Material thickness must be 0 to {MAX_THICKNESS:g} mm.")
    top_power = _limit(max_power, "power", MAX_POWER)
    top_feed = _limit(max_speed, "speed", MAX_FEED / 60) * 60
    m = _read(text, top_power, top_feed)
    peak = max(m.power)
    if m.trimmed and not peak:
        raise JobError(f"Line {m.edge_line}: the outline goes off the {WIDTH:g} x {HEIGHT:g} mm bed.")

    notes = []

    def warn(message):
        if message not in notes:
            notes.append(message)

    m.work = m.power if peak else array("B", [not r for r in m.rapid])
    wanted = {a for a, p in zip(m.air, m.work) if p}
    mixed = air == "auto" and len(wanted) > 1
    if air != "auto" or mixed and not air_per_layer:
        m.air = array("B", bytes([air != "off"]) * len(m))
    blown = {a for a, p in zip(m.air, m.work) if p}
    fills = _find_fills(m) if peak else []
    for fill in fills:
        fill.x_only = x_only_rows
    gcode, seconds, cuts = _write(m, fills, thickness, top_feed, warn, fast_travel,
                                  fast_gaps, trim_overscan)

    if peak:
        weak = min([f.peak for f in fills] + [p for p, _, _ in cuts])
        slow = min([f.feed for f in fills] + [f for _, f, _ in cuts]) / 60
        fast = max((f for _, f, _ in cuts), default=0) / 60
        if weak <= LOW_POWER:
            warn(f"Power {weak/10:g}% may leave no mark. 10% left none on 3 mm acrylic at 15 mm/s.")
        if slow < SLOW_CUT:
            warn(f"{slow:g} mm/s is slower than any stock preset. Watch for flames.")
        if fast > WITH_Y[0]:
            warn(f"Lines run at {WITH_Y[0]:g} mm/s at most, not {fast:g}.")
        if any(k == 3 for _, _, k in cuts):
            warn("Constant power (M3) is on for a cut. Its corners get extra heat.")
    if mixed and not air_per_layer:
        warn("Air assist stays on for the whole job. LightBurn turns it off for part of this one, "
             "and switching between layers has not been tested on the machine.")
    x0, y0, x1, y1 = _bounds(m)
    for fill in fills:
        reach = [p / 1000 for ends in fill.ends for p in ends]
        if fill.axis:
            y0, y1 = min(y0, *reach), max(y1, *reach)
        else:
            x0, x1 = min(x0, *reach), max(x1, *reach)
    return Job(gcode, (x0, y0, x1, y1), len(m), float(peak),
               max((f for f, r in zip(m.feed, m.rapid) if not r), default=0.0), bool(fills),
               marked=_bounds(m, True) if peak else None, seconds=seconds, trimmed=m.trimmed,
               run_up=max((f.run_up for f in fills), default=0) / 1000, cuts=bool(cuts),
               air="mixed" if len(blown) > 1 else "off" if blown == {0} else "on",
               warnings=tuple(notes), path=(m.x, m.y, m.power))


# ------------------------------------------------------------------- display

_GAP = 500                       # microns of white that display joins inside a row


def _polylines(path):
    """[powered, flat point list] in microns, with straight rows already joined."""
    xs, ys, power = path
    lines, line, lit = [], None, None
    for i in range(1, len(xs)):
        x, y, on = xs[i], ys[i], power[i] > 0
        if (not on and lit and i + 1 < len(xs) and power[i+1] and y == ys[i-1] == ys[i+1]
                and abs(x - xs[i-1]) <= _GAP):
            on = True
        if on is not lit:
            line, lit = [xs[i-1], ys[i-1], x, y], on
            lines.append((on, line))
        elif y == line[-1] == line[-3] and (x > line[-2]) == (line[-2] > line[-4]):
            line[-2] = x
        else:
            line += x, y
    return lines


def _coarser(lines, grid):
    """Drop points and whole polylines that a grid this size cannot show."""
    seen, kept = set(), []
    for lit, line in lines:
        points = line[:2]
        for k in range(2, len(line) - 2, 2):
            if abs(line[k]-points[-2]) >= grid or abs(line[k+1]-points[-1]) >= grid:
                points += line[k:k+2]
        points += line[-2:]
        if not lit and len(points) == 4 and max(abs(points[0]-points[2]),
                                                abs(points[1]-points[3])) < grid:
            continue
        key = (lit, *(p // grid for p in points))
        if key not in seen:
            seen.add(key)
            kept.append((lit, points))
    return kept


def _outline(path, limit):
    if type(limit) is not int or not 1 <= limit <= 50_000:
        raise ValueError("The outline limit must be 1 to 50,000 segments.")
    lines, grid = _polylines(path) if path else [], 0
    while sum(len(line) // 2 - 1 for _, line in lines) > limit:
        grid = grid * 2 or 50
        if grid > 1_000_000:
            lines = lines[:1]
            lines = [(lit, line[:2*limit+2]) for lit, line in lines]
            break
        lines = _coarser(lines, grid)
    result = {"powered": [], "travel": [], "tolerance_mm": grid / 1000}
    for lit, line in lines:
        result["powered" if lit else "travel"].append(
            [[line[k] / 1000, line[k+1] / 1000] for k in range(0, len(line), 2)])
    return result
