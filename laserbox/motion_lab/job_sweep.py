"""Offline feed sensitivity of a complete straight-line XY preview.

Only geometry and nominal requests enter these continuous-time models.
No playback, machine access, process changes or executable output.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import math

from laserbox.connect.playback import RAPID_MM_MIN
from laserbox.preview import MAX_SEGMENTS

from .junctions import _distance, _junction_speeds, _segment


_MAX_JOINS = 4096
_PERCENTAGES = (75, 100, 125, 150)


@dataclass(slots=True)
class _Run:
    length: float
    cap: float  # unscaled mm/s
    first_move: int
    last_move: int


def _number(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def _point(value):
    return (isinstance(value, (tuple, list)) and len(value) == 2
            and _number(value[0], 0, 500) and _number(value[1], 0, 300))


def _direction(x, y, u, v):
    """Signed primitive vector in preview decimals. Even a small turn splits."""
    if x == u:
        return 0, 1 if v > y else -1
    if y == v:
        return 1 if u > x else -1, 0
    ratios = [Decimal(str(n)).as_integer_ratio() for n in (x, y, u, v)]
    scale = math.lcm(*(d for _, d in ratios))
    x, y, u, v = (n * (scale // d) for n, d in ratios)
    dx, dy = u - x, v - y
    divisor = math.gcd(dx, dy)
    return dx // divisor, dy // divisor


def _prepare(preview):
    if (not isinstance(preview, dict) or preview.get("errors") != []
            or preview.get("program_end") is not True or preview.get("relative_moves") is not False
            or preview.get("preview_origin") != "top_left"):
        raise ValueError("Choose a complete, absolute top-left preview without errors.")
    if any(type(preview.get(k)) is not int or preview[k] != 0 for k in ("arcs", "arc_chords")):
        raise ValueError("Only straight moves are supported. Arc preview chords are display geometry.")
    outcome = preview.get("stream_outcome")
    if outcome not in ("captured", "played") and (outcome is not None or preview.get("source") == "GRBL preview"):
        raise ValueError("A streamed preview needs a completed capture or playback receipt.")
    revision = preview.get("revision")
    if revision is not None and (type(revision) is not int or not 0 <= revision < 2**53):
        raise ValueError("Invalid preview revision.")
    count = preview.get("segment_count")
    arrays = [preview.get(k) for k in ("segments", "rates_mm_min", "laser_modes")]
    if (type(count) is not int or not 1 <= count <= MAX_SEGMENTS
            or not all(isinstance(a, (tuple, list)) and len(a) == count for a in arrays)):
        raise ValueError(f"Expected 1 to {MAX_SEGMENTS:,} complete moves with rates and modes.")
    start, end = preview.get("start_xy"), preview.get("end_xy")
    if not _point(start) or tuple(start) != (0, 0) or not _point(end):
        raise ValueError("Expected endpoints for a path from the virtual origin.")

    feeds, rapids, chains = [], [], []
    blank = feed_changes = mode_changes = power_changes = joins = 0
    previous = None
    position = tuple(start)
    for move, (edge, rate, mode) in enumerate(zip(*arrays, strict=True), 1):
        if (not isinstance(edge, (tuple, list)) or len(edge) != 5
                or not _point(edge[:2]) or not _point(edge[2:4])
                or not _number(edge[4], 0, 1000) or type(mode) is not int or mode not in (3, 4, 5)):
            raise ValueError("Invalid XY endpoints, power request or mode.")
        x, y, u, v, power = edge
        length = math.hypot(u - x, v - y)
        # Allow subtraction roundoff for millimetre coordinates printed to 3 places.
        if position != (x, y) or length < 0.001 - 1e-12:
            raise ValueError("Expected continuous moves at least 0.001 mm long.")
        position = u, v
        if power and (rate is None or mode == 5):
            raise ValueError("Unexpected power request on a rapid or disabled move.")
        if rate is None:
            rapids.append(length)
            previous = None
            continue
        if not _number(rate, 0.6, 60000):
            raise ValueError("Feed outside the model range of 0.6 to 60,000 mm/min.")
        blank += power == 0
        cap = rate / 60
        feeds.append((length, cap))
        process = (_direction(x, y, u, v), mode, power)
        if previous is not None:
            old_process, old_rate = previous
            feed_changes += old_rate != rate
            mode_changes += old_process[1] != mode
            power_changes += old_process[2] != power
        if previous == (process, rate):
            chains[-1][-1].length += length
            chains[-1][-1].last_move = move
            continue
        if previous is None or previous[0] != process:
            chains.append([])
        else:
            joins += 1
            if joins > _MAX_JOINS:
                raise ValueError(f"Too many straight feed transitions for lookahead (limit {_MAX_JOINS:,}).")
        chains[-1].append(_Run(length, cap, move, move))
        previous = process, rate
    if position != tuple(end):
        raise ValueError("Preview endpoint does not match the last movement.")
    if not feeds:
        raise ValueError("The sweep needs at least one feed move.")
    metadata = dict(revision=revision, segments=count, feed_segments=len(feeds),
                    rapid_segments=len(rapids), zero_power_feed_segments=blank,
                    feed_runs=len(chains) + joins, feed_mm=math.fsum(d for d, _ in feeds),
                    feed_changes=feed_changes, power_changes=power_changes,
                    mode_changes=mode_changes, feed_change_joins=joins)
    return metadata, feeds, rapids, chains


def _rest(length, cap, a, j):
    """Return seconds, peak speed and distance at cap for a rest-to-rest run."""
    # Solve L = peak * rise_time. Below a²/j the acceleration is triangular.
    threshold = a * a / j
    # Check the cap before inverting. A cube root can round a just-reached
    # peak down by a few ulps when there is exactly zero cruise distance.
    rise = 2 * math.sqrt(cap / j) if cap <= threshold else cap / a + a / j
    if cap * rise <= length:
        return length / cap + rise, cap, length - cap * rise
    peak = (length * math.sqrt(j) / 2) ** (2 / 3)
    if peak > threshold:
        peak = 2 * a * length / (math.sqrt(threshold**2 + 4 * a * length) + threshold)
    return 2 * length / peak, min(peak, cap), 0.0


def _examples(chains):
    def ordered_runs():
        return ((r.length, r.first_move, r) for chain in chains for r in chain)

    shortest, longest = min(ordered_runs())[2], max(ordered_runs())[2]
    selected = [("only", shortest)] if shortest is longest else [("shortest", shortest), ("longest", longest)]
    return {r.first_move: dict(kind=kind, first_move=r.first_move, last_move=r.last_move,
                               length_mm=r.length, request_mm_s=r.cap, rows=[])
            for kind, r in selected}


def _row(pct, feeds, chains, examples, rapid_s, nominal_rapid_s, a, j):
    factor = pct / 100
    exact_times, merged_times, planned_times, cruises = [], [], [], []
    exact_peak = peak = 0.0
    at_cap_segments = at_cap_runs = 0
    for length, speed in feeds:
        cap = speed * factor
        seconds, top, _ = _rest(length, cap, a, j)
        exact_times.append(seconds)
        exact_peak = max(exact_peak, top)
        at_cap_segments += top == cap
    for chain in chains:
        if len(chain) > 1:
            lengths = [run.length for run in chain]
            caps = [run.cap * factor for run in chain]
            speeds = _junction_speeds(lengths, caps, a, j)
        for index, run in enumerate(chain):
            cap = run.cap * factor
            seconds, top, cruise = _rest(run.length, cap, a, j)
            merged_times.append(seconds)
            if len(chain) > 1:
                u, v = speeds[index:index + 2]
                segment = _segment(run.length, cap, u, v, a, j)
                seconds, top = segment["seconds"], segment["peak_mm_s"]
                cruise = 0.0
                if top == cap:
                    ramps = _distance(u, top, a, j) + _distance(top, v, a, j)
                    cruise = max(0.0, run.length - ramps)
            planned_times.append(seconds)
            if run.first_move in examples:
                examples[run.first_move]["rows"].append(dict(feed_pct=pct, lookahead_s=seconds, peak_mm_s=top))
            peak = max(peak, top)
            at_cap_runs += top == cap
            cruises.append(cruise)
    return dict(feed_pct=pct, max_request_mm_s=max(speed for _, speed in feeds) * factor,
                nominal_s=nominal_rapid_s + math.fsum(d / (speed * factor) for d, speed in feeds),
                exact_stop_s=rapid_s + math.fsum(exact_times), exact_stop_peak_mm_s=exact_peak,
                at_cap_segments=at_cap_segments, merged_s=rapid_s + math.fsum(merged_times),
                lookahead_s=rapid_s + math.fsum(planned_times), peak_mm_s=peak,
                at_cap_runs=at_cap_runs, cruise_mm=math.fsum(cruises))


def sweep(preview, acceleration, jerk):
    """Compare four feed scales on one analyze_preview result. See JOB_SWEEP.md."""
    if not _number(acceleration, 0.01, 100000) or not _number(jerk, 0.01, 10000000):
        raise ValueError("Expected acceleration 0.01–100,000 mm/s² and jerk 0.01–10,000,000 mm/s³.")
    metadata, feeds, rapids, chains = _prepare(preview)
    rapid_cap = RAPID_MM_MIN / 60
    rapid_s = math.fsum(_rest(d, rapid_cap, acceleration, jerk)[0] for d in rapids)
    nominal_rapid_s = math.fsum(rapids) / rapid_cap
    examples = _examples(chains)
    rows = [_row(pct, feeds, chains, examples, rapid_s, nominal_rapid_s, acceleration, jerk)
            for pct in _PERCENTAGES]
    base = next(row["lookahead_s"] for row in rows if row["feed_pct"] == 100)
    for row in rows:
        row["delta_s"] = row["lookahead_s"] - base
    return dict(**metadata, acceleration_mm_s2=acceleration, jerk_mm_s3=jerk,
                rapid_assumption_mm_min=RAPID_MM_MIN, rapid_s=rapid_s, rows=rows,
                examples=list(examples.values()),
                assumptions=[
                    "Scale all feed moves, including zero-power travel. Each rapid keeps its own fixed cap.",
                    "Nominal uses constant speeds. Exact stop starts and ends every move at rest.",
                    "Merge only forward collinear feeds with identical rate, mode and power request.",
                    "Lookahead also crosses feed-only changes with zero acceleration and both caps enforced.",
                    "Peaks and cap counts exclude rapids. Time changes compare lookahead with its 100% row.",
                ],
                limits=[
                    "Hypothetical continuous XY motion only. Stock grouping, axis limits, delays and actual time are unknown.",
                    "Mode and power changes force modeled stops. Dynamic output, stationary exposure and material effects are unknown.",
                    "The sweep estimates modelled motion time only.",
                ],
                )
