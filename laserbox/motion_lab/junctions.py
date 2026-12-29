"""Continuous, feed-capped lookahead on one forward line, for offline analysis.

Distances are mm, time is seconds. The path starts and finishes at rest.
Every segment boundary has zero acceleration, including nonzero-speed joins.
"""
import math

from .curve import State


def _ramp(delta, acceleration, jerk):
    """Duration of each jerk lobe, then duration at constant acceleration."""
    tj = min(acceleration / jerk, math.sqrt(delta / jerk))
    return tj, max(0.0, delta / acceleration - tj)


def _distance(u, v, acceleration, jerk):
    tj, ta = _ramp(abs(v - u), acceleration, jerk)
    return (u + v) * (tj + ta / 2)


def _highest(low, high, length, required):
    """Largest feasible speed on an interval with monotone distance cost."""
    if required(high) <= length:
        return high
    for _ in range(64):
        mid = (low + high) / 2
        if mid == low or mid == high:
            break
        if required(mid) <= length:
            low = mid
        else:
            high = mid
    return low


def _junction_speeds(lengths, caps, acceleration, jerk):
    speeds = [0.0, *(min(a, b) for a, b in zip(caps, caps[1:])), 0.0]

    def limit(start, end, length):
        u = speeds[start]
        if speeds[end] > u:
            speeds[end] = _highest(u, speeds[end], length,
                                   lambda v: _distance(u, v, acceleration, jerk))

    for i, length in enumerate(lengths):
        limit(i, i + 1, length)
    for i in reversed(range(len(lengths))):
        limit(i + 1, i, lengths[i])
    return speeds


def _segment(length, cap, u, v, acceleration, jerk):
    def required(peak):
        return (_distance(u, peak, acceleration, jerk)
                + _distance(peak, v, acceleration, jerk))

    peak = _highest(max(u, v), cap, length, required)
    cruise = (length - required(peak)) / peak
    if cruise < 0:
        raise ValueError("infeasible junction speeds")
    up, hold_up = _ramp(peak - u, acceleration, jerk)
    down, hold_down = _ramp(peak - v, acceleration, jerk)
    phases = [[up, jerk], [hold_up, 0], [up, -jerk], [cruise, 0],
              [down, -jerk], [hold_down, 0], [down, jerk]]
    return {"peak_mm_s": peak, "seconds": math.fsum(t for t, _ in phases),
            "phases": [phase for phase in phases if phase[0] > 0]}


def _simulate(lengths, caps, speeds, acceleration, jerk):
    joins = [{"time_s": 0.0, "position_mm": 0.0, "speed_mm_s": 0.0}]
    samples = [[0.0, 0.0]]
    segments = []
    for i, (length, cap) in enumerate(zip(lengths, caps)):
        u, v = speeds[i:i + 2]
        segment = _segment(length, cap, u, v, acceleration, jerk)
        segments.append(segment)
        start = joins[-1]["time_s"]
        end = math.fsum(s["seconds"] for s in segments)
        state, elapsed = State(v=u), 0.0
        for dt, j in segment["phases"]:
            # Plot points only. Integrate each whole phase analytically below.
            subdivisions = 8 if j else 1
            for k in range(1, subdivisions + 1):
                t = dt * k / subdivisions
                timestamp = start + (elapsed + t)
                if samples[-1][0] < timestamp < end:
                    speed = state.advance(j, t).v
                    if not -1e-9 <= speed <= cap + 1e-9:
                        raise ValueError("segment exceeded its speed interval")
                    samples.append([timestamp, max(0.0, min(speed, cap))])
            state = state.advance(j, dt)
            elapsed += dt
        if (not math.isclose(state.x, length, rel_tol=1e-10, abs_tol=1e-12)
                or not math.isclose(state.v, v, abs_tol=1e-9)
                or abs(state.a) > 1e-8 or end <= start):
            raise ValueError("junction profile exceeds numeric resolution")
        samples.append([end, v])
        joins.append({"time_s": end, "position_mm": math.fsum(lengths[:i + 1]),
                      "speed_mm_s": v})
    return joins, samples, segments


def compare_junctions(lengths_mm, caps_mm_s, acceleration, jerk):
    """Compare bidirectional speed planning with stopping at each junction.

    Both inputs describe positive distances along the same fixed XY direction.
    Split paths at turns, reversals, required stops or changes of process.
    """
    if (not isinstance(lengths_mm, (tuple, list)) or not isinstance(caps_mm_s, (tuple, list))
            or not 1 <= len(lengths_mm) == len(caps_mm_s) <= 128):
        raise ValueError("expected 1 to 128 paired lengths and feed caps")

    def checked(value, low, high, name):
        if type(value) not in (int, float) or not low <= value <= high:
            raise ValueError(f"{name} must be finite and in [{low}, {high}]")
        return float(value)

    lengths = [checked(d, 0.001, 500, "length") for d in lengths_mm]
    caps = [checked(c, 0.01, 1000, "feed cap") for c in caps_mm_s]
    acceleration = checked(acceleration, 0.01, 100000, "acceleration")
    jerk = checked(jerk, 0.01, 10000000, "jerk")
    speeds = _junction_speeds(lengths, caps, acceleration, jerk)
    joins, samples, segments = _simulate(lengths, caps, speeds, acceleration, jerk)
    stops, reference, _ = _simulate(lengths, caps, [0.0] * len(speeds), acceleration, jerk)
    return {
        "lengths_mm": lengths,
        "caps_mm_s": caps,
        "acceleration_mm_s2": acceleration,
        "jerk_mm_s3": jerk,
        "total_mm": joins[-1]["position_mm"],
        "seconds": joins[-1]["time_s"],
        "exact_stop_seconds": stops[-1]["time_s"],
        "junctions": joins,
        "exact_stop_junctions": stops,
        "segments": segments,
        "samples": samples,
        "exact_stop_samples": reference,
    }
