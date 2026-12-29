"""Scalar S-curves, exact straight-line lookahead and virtual XY step events.

No device transport. All scales, timing requirements and motion bounds are
caller assumptions. Distances are millimetres and continuous time is seconds.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import math
from typing import Iterator

from .curve import Curve, State

Point = tuple[int, int]
MAX_EVENTS = 1_000_000
MAX_WAYPOINTS = 10_000


@dataclass(frozen=True)
class Limits:
    x_steps_mm: float
    y_steps_mm: float
    speed_mm_s: float
    acceleration_mm_s2: float
    jerk_mm_s3: float
    tick_hz: int
    min_event_ticks: int
    reversal_guard_ticks: int

    def __post_init__(self):
        for name in ("x_steps_mm", "y_steps_mm", "speed_mm_s",
                     "acceleration_mm_s2", "jerk_mm_s3"):
            value = getattr(self, name)
            if type(value) not in (float, int) or not 1e-9 <= value <= 1e12:
                raise ValueError(f"{name} must be a number in [1e-9, 1e12]")
        for name in ("tick_hz", "min_event_ticks", "reversal_guard_ticks"):
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= 2**32 - 1:
                raise ValueError(f"{name} must be a positive 32-bit integer")


@dataclass(frozen=True)
class Event:
    run: int
    tick: int
    dx: int
    dy: int
    rounding_error_ticks: float


@dataclass(frozen=True)
class Run:
    start: Point
    end: Point
    start_tick: int
    end_tick: int
    guard_ticks: int
    count: int
    curve: Curve


def _runs(points, exact_stop):
    if type(exact_stop) is not bool:
        raise ValueError("exact_stop must be boolean")
    if not isinstance(points, (tuple, list)) or not 2 <= len(points) <= MAX_WAYPOINTS:
        raise ValueError(f"expected 2 to {MAX_WAYPOINTS} XY waypoints")
    result = []
    total = 0
    for point in points:
        if (not isinstance(point, (tuple, list)) or len(point) != 2
                or any(type(n) is not int or not -(2**31) <= n < 2**31 for n in point)):
            raise ValueError("expected signed 32-bit integer XY step pairs")
        x, y = point
        if result:
            dx, dy = x - result[-1][0], y - result[-1][1]
            if dx == dy == 0:
                raise ValueError("duplicate adjacent waypoint")
            total += max(abs(dx), abs(dy))
            if total > MAX_EVENTS:
                raise ValueError(f"more than {MAX_EVENTS} events")
            if not exact_stop and len(result) >= 2:
                ux = result[-1][0] - result[-2][0]
                uy = result[-1][1] - result[-2][1]
                if ux * dy == uy * dx and ux * dx + uy * dy > 0:
                    result.pop()
        result.append((x, y))
    return result


def _crossings(run: Run) -> Iterator[float]:
    """Invert the scalar curve at dominant-axis half steps, using symmetry."""
    curve = run.curve
    # Only the rising half needs inversion. Avoid subtracting nearly equal
    # positions at the low-velocity end of a long move.
    phases = []
    t, state = 0.0, State()
    for duration, jerk in curve.phases[:3]:
        if duration:
            end = state.advance(jerk, duration)
            phases.append((end.x, t, state, duration, jerk))
            t += duration
            state = end

    def invert(distance):
        for end_x, start_t, s, dt, j in phases:
            if distance <= end_x:
                lo, hi = 0.0, dt
                # Velocity is nonnegative throughout. Bracket a cubic or
                # quadratic instead of dividing by a near-zero velocity.
                for _ in range(52):
                    mid = (lo + hi) * 0.5
                    x = s.x + mid * (s.v + mid * (s.a / 2 + mid * j / 6))
                    if x < distance:
                        lo = mid
                    else:
                        hi = mid
                return start_t + (lo + hi) * 0.5
        return t + (distance - state.x) / state.v

    for k in range(run.count):
        i = min(k, run.count - k - 1)
        if i * 2 + 1 == run.count:
            yield curve.duration / 2
        else:
            rising = invert(curve.distance * ((i + 0.5) / run.count))
            yield rising if k == i else curve.duration - rising


@dataclass(frozen=True)
class Trajectory:
    limits: Limits
    runs: tuple[Run, ...]
    waypoints: int
    exact_stop: bool

    def events(self) -> Iterator[Event]:
        """Yield simulated simultaneous signed steps, ordered by integer tick."""
        previous = None
        for index, run in enumerate(self.runs):
            dx = run.end[0] - run.start[0]
            dy = run.end[1] - run.start[1]
            sx, sy = (1 if dx > 0 else -1), (1 if dy > 0 else -1)
            # Round half-grid ties towards positive coordinates. A reversed
            # segment then visits the same lattice points in reverse order.
            ex = (run.count - (dx < 0)) // 2
            ey = (run.count - (dy < 0)) // 2
            for seconds in _crossings(run):
                local = seconds * self.limits.tick_hz
                rounded = math.floor(local + 0.5)
                tick = run.start_tick + rounded
                if (not run.start_tick < tick < run.end_tick or
                        (previous is not None and tick - previous < self.limits.min_event_ticks)):
                    raise ValueError("unrepresentable timer interval")
                previous = tick
                step_x, ex = divmod(ex + abs(dx), run.count)
                step_y, ey = divmod(ey + abs(dy), run.count)
                yield Event(index, tick, sx * step_x, sy * step_y, rounded - local)

    def summary(self) -> dict:
        """Exhaustively check the event stream and return aggregate diagnostics."""
        minimum = previous = None
        x, y = self.runs[0].start
        x_steps = y_steps = count = 0
        last_run = 0
        max_rounding = max_line_error = 0.0
        for event in self.events():
            if event.run != last_run:
                if (x, y) != self.runs[last_run].end:
                    raise ValueError("step integration failed at run boundary")
                last_run = event.run
            if previous is not None:
                gap = event.tick - previous
                minimum = gap if minimum is None else min(minimum, gap)
            previous = event.tick
            x += event.dx
            y += event.dy
            x_steps += abs(event.dx)
            y_steps += abs(event.dy)
            max_rounding = max(max_rounding, abs(event.rounding_error_ticks))
            run = self.runs[event.run]
            # Perpendicular distance from the *post-event lattice point* to
            # the segment line. Use the integer cross product before scaling.
            cross = ((x - run.start[0]) * (run.end[1] - run.start[1])
                     - (y - run.start[1]) * (run.end[0] - run.start[0]))
            area = abs(cross) / (self.limits.x_steps_mm * self.limits.y_steps_mm)
            max_line_error = max(max_line_error, area / run.curve.distance)
            count += 1
        if (x, y) != self.runs[-1].end:
            raise ValueError("step integration failed")
        return {
            "model": "offline-xy-step-simulation",
            "assumed_limits": asdict(self.limits),
            "exact_stop": self.exact_stop,
            "input_segments": self.waypoints - 1,
            "rest_to_rest_runs": len(self.runs),
            "timer_limited_runs": sum(r.curve.speed < self.limits.speed_mm_s for r in self.runs),
            "reversal_guards": sum(r.guard_ticks > 0 for r in self.runs),
            "distance_mm": math.fsum(r.curve.distance for r in self.runs),
            "continuous_motion_s": math.fsum(r.curve.duration for r in self.runs),
            "scheduled_ticks": self.runs[-1].end_tick,
            "scheduled_s": self.runs[-1].end_tick / self.limits.tick_hz,
            "events": count,
            "axis_step_counts": [x_steps, y_steps],
            "final_xy_steps": [x, y],
            "min_observed_event_ticks": minimum,
            "max_abs_rounding_ticks": max_rounding,
            "max_lattice_line_error_mm": max_line_error,
        }


def plan(points_steps, limits: Limits, *, exact_stop: bool = False) -> Trajectory:
    """Plan absolute XY waypoints with one set of limits and no process changes."""
    if not isinstance(limits, Limits):
        raise ValueError("expected Limits")
    vertices = _runs(points_steps, exact_stop)
    runs = []
    previous_x = previous_y = tick = 0
    for start, end in zip(vertices, vertices[1:]):
        dx, dy = end[0] - start[0], end[1] - start[1]
        count = max(abs(dx), abs(dy))
        length = math.hypot(dx / limits.x_steps_mm, dy / limits.y_steps_mm)
        # Reserve one tick for endpoint rounding on each event interval.
        speed = min(limits.speed_mm_s, length * limits.tick_hz /
                    (count * (limits.min_event_ticks + 1)))
        curve = Curve(length, speed, limits.acceleration_mm_s2, limits.jerk_mm_s3)
        duration = curve.duration * limits.tick_hz
        if not 0 < duration <= 2**40:
            raise ValueError("run exceeds timer precision budget")
        reversal = dx * previous_x < 0 or dy * previous_y < 0
        guard = limits.reversal_guard_ticks if reversal else 0
        tick += guard
        end_tick = tick + math.ceil(duration)
        runs.append(Run(start, end, tick, end_tick, guard, count, curve))
        tick = end_tick
        previous_x, previous_y = dx or previous_x, dy or previous_y
    return Trajectory(limits, tuple(runs), len(points_steps), exact_stop)
