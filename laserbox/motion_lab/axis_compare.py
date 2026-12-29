"""Numerical comparison of two representations of an isolated +X segment.

The geometry is identical. In the ST407 release replay, including the unchanged
Y coordinate selects different queue parameters. These are simulated trial
profiles, with no job transformation or transport.
"""
from .straight import CLOCK, SCALE, f, staircase


_ENTRY = 5
_FEED_SCALE = 0.016666999086737633


def _profile(steps, length, cap, acceleration):
    changes = staircase(steps, length, 1.0, _ENTRY, cap, acceleration)
    ticks = 0
    samples = []
    for i, (edge, _, _, period) in enumerate(changes):
        end = changes[i + 1][0] if i + 1 < len(changes) else 2 * steps
        # The nominal timer rate can differ from the requested cap after
        # integer reload quantization. Preserve vertical edges for plotting.
        rate = 23625 / period
        if not samples or samples[-1][1] != rate:
            samples.append([ticks / CLOCK, rate])
        ticks += (end - edge) * period
        samples.append([ticks / CLOCK, rate])
    return {
        "entry_mm_s": _ENTRY,
        "cap_mm_s": cap,
        "acceleration_mm_s2": acceleration,
        "max_level": max(level for _, level, _, _ in changes),
        "peak_mm_s": max(rate for _, rate in samples),
        "ticks": ticks,
        "seconds": ticks / CLOCK,
        "samples": samples,
    }


def compare_x_forms(length_mm, speed_mm_s):
    """Compare X alone with explicit unchanged Y, from default controller state.

    Assumes one positive-X line from the origin, no preceding or following
    grouped motion, and a feed explicitly supplied for the active move type.
    """
    if type(length_mm) not in (int, float) or not 0.1 <= length_mm <= 500:
        raise ValueError("length_mm must be in [0.1, 500]")
    if type(speed_mm_s) not in (int, float) or not 0 <= speed_mm_s <= 1000:
        raise ValueError("speed_mm_s must be in [0, 1000]")
    feed = f(60 * speed_mm_s)
    converted = f(_FEED_SCALE * feed)
    steps = int(f(f(length_mm) * SCALE))
    supported = speed_mm_s > _ENTRY and converted > _ENTRY
    report = {
        "modeled": supported,
        "reason": None if supported else "Rates at or below the 5 mm/s entry are outside this ramp model.",
        "length_mm": length_mm,
        "steps": steps,
        "requested_mm_s": speed_mm_s,
        "feed_mm_min": feed,
        "converted_mm_s": converted,
        "x_only": None,
        "explicit_xy": None,
    }
    if supported:
        report["x_only"] = _profile(steps, length_mm, min(350, converted), 2800)
        report["explicit_xy"] = _profile(steps, length_mm, min(200, converted), 800)
    return report
