"""Offline symmetric jerk-limited move simulator. No motor, laser or device I/O.

Distances are mm, time is seconds. Every move starts and ends at rest.
Limits are supplied by the caller and are not inferred from the machine.
"""
import argparse
from dataclasses import dataclass
import json
import math


@dataclass(frozen=True)
class State:
    x: float = 0
    v: float = 0
    a: float = 0

    def advance(self, jerk, dt):
        return State(self.x + self.v*dt + self.a*dt**2/2 + jerk*dt**3/6,
                     self.v + self.a*dt + jerk*dt**2/2, self.a + jerk*dt)


class Curve:
    """Seven phases with zero-duration cruise or acceleration plateau as needed."""

    def __init__(self, distance, speed, acceleration, jerk):
        if not all(type(v) in (int, float) and math.isfinite(v) and v > 0
                   for v in (distance, speed, acceleration, jerk)):
            raise ValueError("distance and limits must be finite and positive")
        self.distance = distance
        self.speed = speed
        self.acceleration = acceleration
        self.jerk = jerk

        def ramp(v):
            tj = min(acceleration / jerk, math.sqrt(v / jerk))
            ta = max(0.0, v / acceleration - tj)
            return tj, ta

        # Acceleration and braking require v * (2*tj + ta) of travel.
        tj, ta = ramp(speed)
        cruise = distance / speed - (2*tj + ta)
        if cruise < 0:
            lo, hi = 0.0, speed
            for _ in range(80):
                mid = (lo + hi) / 2
                tj, ta = ramp(mid)
                if mid * (2*tj + ta) > distance:
                    hi = mid
                else:
                    lo = mid
            tj, ta = ramp(lo)
            cruise = 0.0
        self.phases = ((tj, jerk), (ta, 0), (tj, -jerk), (cruise, 0),
                       (tj, -jerk), (ta, 0), (tj, jerk))
        self.duration = math.fsum(dt for dt, _ in self.phases)
        end = self.at(self.duration)
        if not math.isclose(end.x, distance, rel_tol=1e-9) or not (
                abs(end.v) <= speed*1e-9 and abs(end.a) <= acceleration*1e-9):
            raise ValueError("profile exceeds numeric resolution")

    def at(self, t):
        if not math.isfinite(t) or not 0 <= t <= self.duration:
            raise ValueError("time outside curve")
        state = State()
        for dt, jerk in self.phases:
            if t < dt:
                return state.advance(jerk, t)
            state = state.advance(jerk, dt)
            t -= dt
        return state

    def summary(self):
        peak = self.at(self.duration / 2).v
        # Ideal acceleration-limited comparison with instant acceleration changes.
        v = min(self.speed, math.sqrt(self.distance * self.acceleration))
        return {"model": "rest-to-rest", "distance_mm": self.distance,
                "peak_mm_s": peak, "phase_seconds": [dt for dt, _ in self.phases],
                "s_curve_seconds": self.duration,
                "ideal_trapezoid_seconds": self.distance / v + v / self.acceleration}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("distance", "speed", "acceleration", "jerk"):
        parser.add_argument("--" + name, type=float, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(Curve(**vars(args)).summary(), indent=2, allow_nan=False))
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
