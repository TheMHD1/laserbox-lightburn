"""Clock-driven, in-memory playback of Connect's nominal XY previews.

Each segment has constant speed. There is no acceleration, dwell or position
model. Progress is the fraction of nominal motion time completed, so changing
speed affects the projected finish time without moving the cursor.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from math import hypot, ulp
from sys import float_info
import threading
import time

from ..preview import MAX_SEGMENTS

RAPID_MM_MIN = 8000.0


def _number(value, maximum):
    if type(value) not in (int, float) or not 0 <= value <= maximum:
        raise ValueError("Expected a finite number within the preview limits.")
    return float(value)


@dataclass(frozen=True, slots=True)
class _Step:
    x: float
    y: float
    u: float
    v: float
    power: float
    feed: float | None
    # Cumulative nominal seconds for the two independent speed overrides.
    feed_end: float
    rapid_end: float


def _append(steps, x, y, u, v, power, feed):
    if (x, y) == (u, v):
        raise ValueError("Expected a nonzero movement.")
    if feed is not None:
        # Allow headroom for the 200% override on arbitrary numeric input.
        feed = _number(feed, float_info.max / 2)
        if not feed:
            raise ValueError("Feed must be positive.")
    elif power:
        raise ValueError("Rapid travel cannot have a power request.")
    seconds = 60 * hypot(u-x, v-y) / (feed or RAPID_MM_MIN)
    a, b = (steps[-1].feed_end, steps[-1].rapid_end) if steps else (0., 0.)
    # At any override, segment times must remain distinct on the timeline.
    # The slowest possible prefix is 10x nominal and the shortest step is 0.5x.
    if seconds / 2 <= ulp((a + b + seconds) * 10):
        raise ValueError("Movement time is outside the preview's numeric range.")
    if feed is None:
        b += seconds
    else:
        a += seconds
    steps.append(_Step(x, y, u, v, power, feed, a, b))


def _prepare(preview, frame):
    if (not isinstance(preview, dict) or preview.get("errors") != []
            or preview.get("relative_moves") is not False or type(frame) is not bool):
        raise ValueError("Choose an absolute preview without errors.")
    segments = preview.get("segments")
    rates = preview.get("rates_mm_min")
    count = preview.get("segment_count")
    revision = preview.get("revision")
    if (type(count) is not int or not 1 <= count <= MAX_SEGMENTS
            or not isinstance(segments, (list, tuple)) or len(segments) != count
            or not isinstance(rates, (list, tuple)) or len(rates) != count
            or revision is not None and (type(revision) is not int or revision < 0)):
        raise ValueError("Expected a complete preview with rates for every segment.")
    steps = []
    bounds = None
    previous = (0., 0.)
    for segment, rate in zip(segments, rates):
        if not isinstance(segment, (list, tuple)) or len(segment) != 5:
            raise ValueError("Expected XY endpoints and power for every segment.")
        x, y, u, v, s = map(_number, segment, (500, 300, 500, 300, 1000))
        if (x, y) != previous:
            raise ValueError("Expected a continuous path from the virtual origin.")
        _append(steps, x, y, u, v, s, rate)
        previous = (u, v)
        if s:
            left, top, right, bottom = bounds or (x, y, x, y)
            bounds = [min(left, x, u), min(top, y, v), max(right, x, u), max(bottom, y, v)]

    declared = preview.get("powered_bounds")
    if declared is not None:
        if not isinstance(declared, (list, tuple)) or len(declared) != 4:
            raise ValueError("Invalid preview bounds.")
        declared = list(map(_number, declared, (500, 300, 500, 300)))
    if bounds != declared:
        raise ValueError("Preview bounds do not match the marked path.")
    if frame:
        if not bounds:
            raise ValueError("A frame needs a marked path.")
        left, top, right, bottom = bounds
        steps = []
        x = y = 0.
        # A horizontal or vertical frame simply goes out and back.
        for u, v in ((left, top), (right, top), (right, bottom), (left, bottom),
                     (left, top), (0., 0.)):
            if (x, y) != (u, v):
                _append(steps, x, y, u, v, 0., None)
            x, y = u, v
    return steps, revision


class Playback:
    """Thread-safe local timeline. Starting another path requires stopping first."""

    def __init__(self, clock=time.monotonic):
        self._lock = threading.Lock()
        self._clock = clock
        self.reset()

    def reset(self):
        with self._lock:
            self._steps = []
            self._state = "idle"
            self._kind = self._revision = None
            self._index = 0
            self._fraction = self._duration = self._elapsed = 0.
            self._overrides = {"feed": 100, "rapid": 100, "power": 100}
            return self._view()

    def _end(self, step):
        return (step.feed_end * (100 / self._overrides["feed"])
                + step.rapid_end * (100 / self._overrides["rapid"]))

    def _require_stopped(self):
        self._update()
        if self._state in ("running", "held"):
            raise ValueError("Stop current playback first.")

    def _begin(self, steps, kind, revision):
        self._steps, self._kind, self._revision = steps, kind, revision
        self._state = "running"
        self._index = 0
        self._elapsed = self._past = self._fraction = self._offset = 0.
        self._duration = self._end(steps[-1])
        self._stamp = self._clock()
        return self._view()

    def start(self, preview, frame=False):
        with self._lock:
            self._require_stopped()
            if frame=="hull":
                from .virtual_frame import outline
                proof=outline(preview,"hull")
                steps=[]
                x=y=0.
                for u,v in [*proof["xy"],(0.,0.)]:
                    if (x,y)!=(u,v):
                        _append(steps,x,y,u,v,0.,None)
                    x,y=u,v
                return self._begin(steps,"hull",proof["revision"])
            steps, revision = _prepare(preview, frame)
            return self._begin(steps, "frame" if frame else "job", revision)

    def jog(self, x, y, feed_mm_min):
        """Move from the current virtual cursor to an absolute target at S0."""
        with self._lock:
            self._require_stopped()
            current = self._view()
            steps = []
            if feed_mm_min is None:
                raise ValueError("Jog needs a positive feed.")
            _append(steps, current["x"], current["y"], _number(x, 500),
                    _number(y, 300), 0., feed_mm_min)
            return self._begin(steps, "jog", None)

    def _start_time(self):
        return self._end(self._steps[self._index - 1]) if self._index else 0.

    def _update(self):
        if self._state != "running":
            return
        self._elapsed = min(self._duration, self._past + (self._clock() - self._stamp))
        cursor = self._elapsed + self._offset
        if self._elapsed >= self._duration or cursor >= self._end(self._steps[-1]):
            self._state = "finished"
            self._elapsed = self._duration
            self._index = len(self._steps) - 1
            self._fraction = 1.
            return
        if cursor >= self._end(self._steps[self._index]):
            self._index = bisect_right(self._steps, cursor, lo=self._index, key=self._end)
        start = self._start_time()
        self._fraction = max(0., (cursor - start) / (self._end(self._steps[self._index]) - start))

    def pause(self):
        with self._lock:
            self._update()
            if self._state == "running":
                self._state = "held"
            return self._view()

    def resume(self):
        with self._lock:
            self._update()
            if self._state == "held":
                self._past = self._elapsed
                self._stamp = self._clock()
                self._state = "running"
            return self._view()

    def cancel(self):
        with self._lock:
            self._update()
            if self._state in ("running", "held"):
                self._state = "cancelled"
            return self._view()

    def override(self, category, percent):
        """Set an absolute integer override. Rapid accepts GRBL's three presets."""
        with self._lock:
            if category not in ("feed", "rapid", "power") or type(percent) is not int:
                raise ValueError("Expected a feed, rapid or power percentage.")
            if category == "rapid" and percent not in (25, 50, 100):
                raise ValueError("Rapid percentage must be 25, 50 or 100.")
            self._update()
            self._overrides[category] = max(10, min(200, percent))
            if category != "power" and self._state in ("running", "held"):
                # Map this exact segment fraction onto the new speed schedule.
                start = self._start_time()
                cursor = start + self._fraction * (self._end(self._steps[self._index]) - start)
                self._offset = cursor - self._elapsed
                self._duration = self._elapsed + (self._end(self._steps[-1]) - cursor)
            return self._view()

    def snapshot(self):
        with self._lock:
            self._update()
            return self._view()

    def _view(self):
        x = y = progress = feed = power = 0.
        if self._steps:
            step = self._steps[self._index]
            f = self._fraction
            x, y = (step.u, step.v) if f == 1 else (
                step.x + f * (step.u - step.x), step.y + f * (step.v - step.y))
            end = step.feed_end + step.rapid_end
            last = self._steps[-1]
            previous = self._steps[self._index - 1] if self._index else None
            start = previous.feed_end + previous.rapid_end if previous else 0.
            nominal = end if f == 1 else start + f * (end - start)
            progress = 100 * (nominal / (last.feed_end + last.rapid_end))
            if self._state == "running":
                if step.feed is None:
                    feed = RAPID_MM_MIN * (self._overrides["rapid"] / 100)
                else:
                    feed = step.feed * (self._overrides["feed"] / 100)
                    power = min(1000., step.power * self._overrides["power"] / 100)
        return {
            "state": self._state, "kind": self._kind, "revision": self._revision,
            "x": x, "y": y, "segment": self._index, "progress_pct": progress,
            "elapsed_s": self._elapsed, "duration_s": self._duration,
            "feed_mm_min": feed, "requested_power": power,
            "feed_override": self._overrides["feed"], "rapid_override": self._overrides["rapid"],
            "power_override": self._overrides["power"], "simulated": True,
        }
