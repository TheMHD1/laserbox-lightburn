"""Offline review of axis-aligned scan patterns in a complete XY preview.

The preview cannot distinguish rapid positioning from zero-power feed moves.
Blank margins describe observed travel only.
"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import pairwise
from statistics import median

from ..preview import MAX_SEGMENTS


@dataclass(slots=True)
class _Row:
    axis: int
    position: float
    reverse: bool
    low: float
    high: float
    marked_low: float
    marked_high: float
    marked: int
    levels: set[float]
    changes: int


def _sweeps(segments):
    """Join continuous monotone moves, including blanks and changes in power.

    Yield a barrier for missing travel or diagonal marks. Unmarked positioning
    can be diagonal, perpendicular to the rows, or a return along the same row.
    """
    i = 0
    while i < len(segments):
        edge = segments[i]
        x, y, u, v, power = edge
        if i and (segments[i-1][2], segments[i-1][3]) != (x, y):
            yield None
        if x != u and y != v:
            if power:
                yield None
            i += 1
            continue

        axis = int(x == u)
        across = 1-axis
        start = end = edge[axis]
        reverse = edge[axis+2] < start
        position = edge[across]
        levels = set()
        first = last = None
        marked = changes = 0
        previous = power
        while i < len(segments):
            part = segments[i]
            if (part[axis] != end or part[across] != position or part[across+2] != position
                    or (part[axis+2] < end) != reverse):
                break
            power = part[4]
            changes += power != previous
            previous = power
            if power:
                if first is None:
                    first = end
                last = part[axis+2]
                levels.add(power)
                marked += 1
            end = part[axis+2]
            i += 1
        if marked:
            yield _Row(axis, position, reverse, min(start, end), max(start, end),
                       min(first, last), max(first, last), marked, levels, changes)


def _pitches(rows):
    """Require several overlapping, closely and regularly spaced sweeps.

    A pair alone needs modulation on both rows. Plain one-way lines without
    blank margins need four distinct rows to distinguish them from linework.
    Tiny differences in adjacent spacing allow for rounded export coordinates.
    """
    positions = sorted({row.position for row in rows})
    if len(positions) < 2:
        return []
    modulated = sum(len(row.levels) > 1 for row in rows) >= 2
    reversing = any(a.reverse != b.reverse for a, b in pairwise(rows))
    margins = sum(row.low < row.marked_low or row.high > row.marked_high for row in rows)
    if not modulated and len(positions) < (3 if reversing or margins >= 2 else 4):
        return []

    gaps = [b-a for a, b in pairwise(positions)]
    pitch = median(gaps)
    tolerance = max(.001, .05*pitch)
    if sum(abs(gap-pitch) <= tolerance for gap in gaps) < .8*len(gaps):
        return []
    if not modulated and median(row.marked_high-row.marked_low for row in rows) < 4*pitch:
        return []
    return gaps


def _groups(segments):
    """Split at barriers, a change in axis, shifts above 1 mm or disjoint spans."""
    rows = []
    for row in _sweeps(segments):
        if rows and (row is None or row.axis != rows[-1].axis
                     or abs(row.position-rows[-1].position) > 1
                     or row.low >= rows[-1].high or row.high <= rows[-1].low):
            yield rows
            rows = []
        if row is not None:
            rows.append(row)
    if rows:
        yield rows


def _bounds(rows, *, marked=False):
    if marked:
        along = min(row.marked_low for row in rows), max(row.marked_high for row in rows)
    else:
        along = min(row.low for row in rows), max(row.high for row in rows)
    across = min(row.position for row in rows), max(row.position for row in rows)
    (x, u), (y, v) = (across, along) if rows[0].axis else (along, across)
    return [x, y, u, v]


def review_scanlines(segments):
    """Return bounded JSON diagnostics for the dominant detected scan axis.

    Pass complete preview segments [x, y, u, v, effective power]. 'detected'
    is a heuristic. 'kind' is raster for positive power varying within a row,
    fill for other likely scans, or none. 'rows' counts sweeps, 'unique_rows'
    counts distinct transverse coordinates, and 'repeated_rows' counts extras.
    'steps' counts nonzero shifts within groups. 'pitch_mm' is the median gap
    between distinct sorted row positions within groups. 'direction' compares
    successive sweep signs. 'power_changes' includes transitions to/from blank
    within rows, while 'power_levels' counts distinct positive requests only.

    'bounds' and 'marked_bounds' are [minX, minY, maxX, maxY] for selected
    sweeps and their marks. 'overscan_low_mm' and 'overscan_high_mm' are
    median blank margins (including zeros) at low/high X or Y, regardless of
    direction. Other marks are counted separately. Absent estimates are null.
    Work is O(n log n) time, O(n) space. Input and scan order are preserved.
    """
    if not isinstance(segments, (list, tuple)) or len(segments) > MAX_SEGMENTS:
        raise ValueError(f"Review requires at most {MAX_SEGMENTS:,} preview segments.")
    for edge in segments:
        if (not isinstance(edge, (list, tuple)) or len(edge) != 5
                or any(type(v) not in (int, float) or not 0 <= v <= limit
                       for v, limit in zip(edge, (500, 300, 500, 300, 1000)))
                or edge[:2] == edge[2:4]):
            raise ValueError("Expected nonzero XY preview segments and power in 0–1000.")

    result = dict(detected=False, kind="none", axis=None, rows=0, unique_rows=0,
                  repeated_rows=0, direction=None, pitch_mm=None, steps=0,
                  power_changes=0, power_levels=0, marked_segments=0,
                  other_marked_segments=sum(edge[4] > 0 for edge in segments),
                  overscan_low_mm=None, overscan_high_mm=None, bounds=None,
                  marked_bounds=None, warnings=[])
    groups = [[], []]
    for group in _groups(segments):
        gaps = _pitches(group)
        if gaps:
            groups[group[0].axis].append((group, gaps))

    selected = max(groups, key=lambda items: sum(len(group) for group, _ in items))
    if not selected:
        return result

    rows = [row for group, _ in selected for row in group]
    gaps = [gap for _, pitches in selected for gap in pitches]
    unique = len({row.position for row in rows})
    marked = sum(row.marked for row in rows)
    steps = 0
    flips = set()
    for group, _ in selected:
        for a, b in pairwise(group):
            steps += a.position != b.position
            flips.add(a.reverse != b.reverse)
    direction = "mixed"
    if len(flips) == 1:
        direction = "serpentine" if True in flips else "one-way"
    result.update(
        detected=True, kind="raster" if any(len(r.levels) > 1 for r in rows) else "fill",
        axis="XY"[rows[0].axis], rows=len(rows), unique_rows=unique,
        repeated_rows=len(rows)-unique, direction=direction, pitch_mm=median(gaps),
        steps=steps, power_changes=sum(row.changes for row in rows),
        power_levels=len({s for row in rows for s in row.levels}),
        marked_segments=marked, other_marked_segments=result["other_marked_segments"]-marked,
        overscan_low_mm=median(row.marked_low-row.low for row in rows),
        overscan_high_mm=median(row.high-row.marked_high for row in rows),
        bounds=_bounds(rows), marked_bounds=_bounds(rows, marked=True),
    )
    warnings = result["warnings"]
    warnings.append("Likely scan paths. Vector export loses power and blank travel. Preserve scan order.")
    warnings.append("Blank margins may include positioning.")
    if all(groups):
        warnings.append("Both axes contain scans. Measurements cover the axis with more sweeps.")
    if unique < len(rows):
        warnings.append("Some row positions recur. Check for intentional passes.")
    return result
