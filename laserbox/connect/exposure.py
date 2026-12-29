"""Read-only accumulation of nominal requested power fraction × path time."""
from __future__ import annotations

from decimal import Decimal
from math import fsum, hypot, lcm
from sys import float_info

from ..preview import MAX_SEGMENTS

CELL_MM = 5
COLS, ROWS = 500 // CELL_MM, 300 // CELL_MM
MAX_HIGH_CELLS = 8


def _validate(preview):
    if (not isinstance(preview, dict) or preview.get("errors") != []
            or preview.get("relative_moves") is not False
            or preview.get("preview_origin") != "top_left"):
        raise ValueError("Choose an absolute, top-left preview without errors.")
    segments = preview.get("segments")
    rates = preview.get("rates_mm_min")
    count = preview.get("segment_count")
    if (type(count) is not int or not 1 <= count <= MAX_SEGMENTS
            or not isinstance(segments, (list, tuple)) or len(segments) != count
            or not isinstance(rates, (list, tuple)) or len(rates) != count):
        raise ValueError("Expected a complete preview with a rate for every move.")
    previous = preview.get("start_xy")
    if (not isinstance(previous, (list, tuple)) or len(previous) != 2
            or any(type(n) not in (int, float) for n in previous)):
        raise ValueError("Missing initial preview position.")
    for edge, rate in zip(segments, rates):
        if (not isinstance(edge, (list, tuple)) or len(edge) != 5
                or any(type(n) not in (int, float) or not 0 <= n <= cap
                       for n, cap in zip(edge, (500, 300, 500, 300, 1000)))):
            raise ValueError("Expected nominal XY coordinates and power in 0–1000.")
        x, y, u, v, power = edge
        if (x, y) != tuple(previous) or (x, y) == (u, v):
            raise ValueError("Expected continuous, nonzero movement.")
        if rate is None:
            if power:
                raise ValueError("Rapid travel cannot carry a power request.")
        elif type(rate) not in (int, float) or not 0 < rate <= float_info.max:
            raise ValueError("Expected a finite positive feed.")
        previous = u, v
        yield x, y, u, v, power, rate


def _accumulate(cells, hits, edge, weight, count):
    """Walk a sorted edge with exact boundary ordering in preview decimals."""
    # Floating-point division can split a single corner crossing into two
    # events. Even a tiny spurious interval would show up as an active cell.
    ratios = [Decimal(str(n)).as_integer_ratio() for n in edge]
    scale = lcm(*(d for _, d in ratios))
    x, y, u, v = (n * (scale // d) for n, d in ratios)
    size = CELL_MM * scale
    dx, dy = u - x, v - y
    col = min(x // size, COLS - 1)
    row = min((y - (dy < 0)) // size, ROWS - 1)
    step = -1 if dy < 0 else 1
    # Express both axes' crossing parameters over one integer denominator.
    # A constant axis has no crossings before the end of the segment.
    span = (dx or 1) * (abs(dy) or 1)
    next_x = ((col + 1) * size - x) * (abs(dy) or 1) if dx else span
    next_y = abs((row + (step > 0)) * size - y) * (dx or 1) if dy else span
    stride_x = size * (abs(dy) or 1)
    stride_y = size * (dx or 1)
    start = 0
    while True:
        end = min(next_x, next_y, span)
        index = row * COLS + col
        contribution = weight * ((end - start) / span)
        if contribution == 0:
            raise ValueError("Cell contribution is outside the numeric range.")
        cells[index] += contribution
        hits[index] += count
        if end == span:
            return
        # At an exact corner, advance both axes without counting a point touch.
        if end == next_x:
            col += 1
            next_x += stride_x
        if end == next_y:
            row += step
            next_y += stride_y
        start = end


def review_exposure(preview):
    """Summarize a complete analyze_preview result without modifying it.

    The flat row-major grid has 5 mm cells and a per-preview linear scale.
    Exact endpoint repeats (either direction) and cells visited by multiple
    marked segments are separate statistics. Neither indicates an error.
    """
    paths = {}
    marked = rapid = 0
    distance = seconds = 0.
    bounds = None
    for x, y, u, v, power, rate in _validate(preview):
        if not power:
            rapid += rate is None
            continue
        length = hypot(u - x, v - y)
        duration = 60 * length / rate
        weight = duration * (power / 1000)
        if weight < float_info.min or duration > float_info.max / (MAX_SEGMENTS + 1):
            raise ValueError("Requested path time exceeds the numeric range.")
        marked += 1
        distance += length
        seconds += duration
        left, top, right, bottom = bounds or (x, y, x, y)
        bounds = [min(left, x, u), min(top, y, v), max(right, x, u), max(bottom, y, v)]
        edge = (x, y, u, v) if (x, y) < (u, v) else (u, v, x, y)
        total, count = paths.get(edge, (0., 0))
        paths[edge] = total + weight, count + 1

    cells = [0.] * (ROWS * COLS)
    hits = [0] * len(cells)
    for edge, (weight, count) in paths.items():
        _accumulate(cells, hits, edge, weight, count)

    peak = max(cells)
    # Stabilize half-level ties when feed or power scales uniformly.
    intensity = [max(1, round(round(value / peak * 255, 10))) if value else 0 for value in cells]
    active = [i for i, value in enumerate(cells) if value]
    # Stable row-major tie breaking, ignoring numerical noise at grid crossings.
    active.sort(key=lambda i: round(cells[i] / peak, 12), reverse=True)
    high = [{"x": (i % COLS + .5) * CELL_MM, "y": (i // COLS + .5) * CELL_MM,
             "intensity": intensity[i], "weighted_s": cells[i], "segments": hits[i]}
            for i in active[:MAX_HIGH_CELLS]]
    return {
        "bounds": [0, 0, 500, 300], "marked_bounds": bounds,
        "cols": COLS, "rows": ROWS, "cell_mm": CELL_MM, "intensity": intensity,
        "segment_count": preview["segment_count"], "marked_segments": marked,
        "rapid_segments": rapid, "zero_power_feed_segments": preview["segment_count"] - marked - rapid,
        "marked_mm": distance, "marked_s": seconds, "weighted_s": fsum(cells),
        "peak_weighted_s": peak, "active_cells": len(active), "high_cells": high,
        "multi_segment_cells": sum(n > 1 for n in hits), "repeat_segments": marked - len(paths),
        "assumptions": [
            "Top-left XY in mm. Each marked move contributes S/1000 × seconds at constant requested feed.",
            "Intensity is relative to this preview's peak cell. Rapids and zero-power moves contribute zero.",
            "Repeats share both endpoints in either direction. Multiple segments in a cell can be unrelated.",
        ],
        "limits": [
            "Actual output, acceleration, dynamic power adjustment and stationary exposure are not modelled.",
            "The map compares requested power fractions and time only.",
        ],
    }
