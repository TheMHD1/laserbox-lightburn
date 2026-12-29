"""Read-only ST407 staircase model versus a continuous jerk-limited reference.

Inputs describe one hypothetical positive X segment with its own group length.
These are analysis parameters. No device transport or generated machine code.
"""
from __future__ import annotations

import math
from struct import pack, unpack


def f(value):
    return unpack("<f", pack("<f", value))[0]


PITCH = f(.01125)
SCALE = f(88.88)
CLOCK = 4_200_000


def _period(speed):
    if speed <= 0:
        raise ValueError("zero trial rate")
    arr = int(f(f(23625 / f(speed)) - 1))
    if not 0 <= arr <= 65535:
        raise ValueError("period outside the unwrapped range of the stock model")
    return arr+1


def staircase(count, length, component, start, cap, acceleration):
    """List (edge, level, braking, period) at each change. Edge 0 is setup."""
    if type(count) is not int or not 1 <= count <= 50000:
        raise ValueError("expected 1 to 50,000 dominant steps")
    v0, cap, accel, length, component = map(f, (start, cap, acceleration, length, component))
    if not (1 <= v0 < cap <= 2000 and 1 <= accel <= 100000 and 0.5 <= component <= 1 and 0 < length <= 600):
        raise ValueError("trial outside the single-segment model")
    inverse = f(1 / component)
    dt = f(f(f(cap - v0) / accel) / 64)
    dv = f(dt * accel)
    q = f(f(dv * dt) / 2)
    level, brake, last_step = 1, False, 0
    speed = f(v0 + dv)
    period = _period(f(component * v0))
    profile = [(0, level, brake, period)]
    stopping = f(q + f(v0 * dt))
    threshold = q
    for edge in range(1, count*2):  # queue completion is a separate branch
        steps = edge // 2
        remaining = f(length - f(f(steps * PITCH) * inverse))
        if brake:
            if level <= 0 or remaining > stopping:
                continue
            level -= 1
        elif remaining <= stopping:
            brake = True
            profile.append((edge, level, brake, period))
            continue
        elif f(f((steps - last_step) * PITCH) * inverse) >= threshold:
            level += 1
        else:
            continue
        t = f(level * dt)
        stopping = f(f(v0*t) + f(f(f(accel/2)*t)*t))
        if not brake:
            threshold = f(q * (2*level-1))
        speed = min(cap, f(speed - dv if brake else speed + dv))
        last_step = steps
        period = _period(f(component * speed))
        if level == 64:
            brake = True
        profile.append((edge, level, brake, period))
    return profile


def smooth(length, start, cap, acceleration, jerk):
    """Symmetric S-curve with equal nonzero entry and exit speeds."""
    def phases(peak):
        delta = peak - start
        t = min(acceleration/jerk, math.sqrt(delta/jerk))
        plateau = max(0.0, delta/acceleration - t)
        return t, plateau, (start + peak) * (2*t + plateau)

    peak = cap
    tj, ta, needed = phases(peak)
    if needed > length:
        lo, hi = start, peak
        for _ in range(64):
            mid = (lo+hi)/2
            if phases(mid)[2] <= length:
                lo = mid
            else:
                hi = mid
        peak = lo
        tj, ta, needed = phases(peak)
    cruise = max(0.0, length-needed)/peak
    x, v, a, t = 0.0, start, 0.0, 0.0
    samples = [[0, v]]
    for duration, j in [(tj, jerk), (ta, 0), (tj, -jerk), (cruise, 0),
                        (tj, -jerk), (ta, 0), (tj, jerk)]:
        if duration == 0:
            continue
        n = 30 if j else 1
        for index in range(1, n+1):
            delta = duration * index / n
            samples.append([t + delta, v + delta*(a + j*delta/2)])
        x += duration*(v+duration*(a/2+j*duration/6))
        v += duration*(a+j*duration/2)
        a += j*duration
        t += duration
    if not (math.isclose(x, length, abs_tol=1e-8) and abs(v-start)<1e-7 and abs(a)<1e-7):
        raise ValueError("continuous reference lost endpoint precision")
    return {"seconds": t, "samples": samples, "peak": peak, "cruise_seconds": cruise,
            "distance": x, "exit": v}


def compare_straight(length, start, speed, acceleration, jerk):
    values = (length, start, speed, acceleration, jerk)
    if not all(type(n) in (float, int) and math.isfinite(n) for n in values):
        raise ValueError("trial inputs must be finite numbers")
    if not (.1 <= length <= 500 and 1 <= start < speed <= 1000 and
            1 <= acceleration <= 20000 and 1 <= jerk <= 200000):
        raise ValueError("check the analysis ranges and keep entry speed below top speed")
    steps = int(f(f(length) * SCALE))
    updates = staircase(steps, length, 1.0, start, speed, acceleration)
    elapsed, prev, period = 0, 0, updates[0][3]
    stock = []
    for edge, level, braking, following in updates:
        elapsed += (edge-prev)*period
        if following != period:
            stock.append([elapsed/CLOCK, 23625/period])
        stock.append([elapsed/CLOCK, 23625/following])
        prev, period = edge, following
    elapsed += (2*steps-prev)*period
    stock.append([elapsed/CLOCK, 23625/period])
    path = smooth(length, start, speed, acceleration, jerk)
    return {"length": length, "steps": steps,
            "stock": {"samples": stock, "seconds": elapsed/CLOCK, "peak": max(v for _,v in stock),
                      "exit": stock[-1][1], "max_level": max(row[1] for row in updates)},
            "smooth": path}
