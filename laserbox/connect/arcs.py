"""Bounded G17 arc geometry for local preview in nominal millimetres."""
from __future__ import annotations

from math import asin, atan2, ceil, cos, hypot, pi, sin, sqrt, tau, ulp

_MIN_RADIUS = 1e-9
_MAX_RADIUS = 1e6
_MAX_SEGMENTS = 50_000
_SAGITTA = 0.008  # mm, leaves room for rounded I/J endpoints and floating point
_AXES = ((1, 0), (0, 1), (-1, 0), (0, -1))


def _inside(x, y):
    if not (0 <= x <= 500 and 0 <= y <= 300):
        raise ValueError("Arc outside the 500 × 300 mm work area.")
    return float(x), float(y)


def _point(value):
    if (type(value) not in (tuple, list) or len(value) != 2 or
            any(type(n) not in (int, float) for n in value)):
        raise ValueError("Arc requires numeric XY pairs.")
    return _inside(*value)


def _circle(start, end, clockwise, i, j, r):
    """Return centre and nominal radius, checking both circle definitions."""
    if (r is None) == (i is None and j is None):
        raise ValueError("Arc requires either I/J offsets or R.")
    for value in (i, j, r):
        if value is not None and (type(value) not in (float, int) or
                                  not -_MAX_RADIUS <= value <= _MAX_RADIUS):
            raise ValueError("Invalid or excessive arc I/J/R value.")
    x, y = start
    nx, ny = end
    dx, dy = nx - x, ny - y
    if r is not None:
        if start == end:
            raise ValueError("An R arc needs distinct endpoints. Use I/J for a full circle.")
        radius = abs(r)
        chord = hypot(dx, dy)
        half = chord / 2
        # Decimal endpoints of an exact semicircle can differ by a few ulps.
        if abs(half - radius) <= 2 * max(map(ulp, (*start, *end))):
            half = radius
        elif half > radius:
            raise ValueError("Arc diameter is shorter than its chord.")
        height = sqrt((radius - half) * (radius + half))
        if clockwise != (r < 0):
            height = -height
        cx = (x + nx) / 2 - dy / chord * height
        cy = (y + ny) / 2 + dx / chord * height
    else:
        i = 0.0 if i is None else i
        j = 0.0 if j is None else j
        cx, cy = x + i, y + j
        radius = hypot(i, j)
    if not _MIN_RADIUS <= radius <= _MAX_RADIUS:
        raise ValueError("Arc radius outside the supported range (1e-9 to 1e6 mm).")
    if r is None:
        end_radius = hypot(dx - i, dy - j)
        drift = radius - end_radius
        if abs(drift) > min(0.001, radius * 0.001):
            raise ValueError("Arc I/J offsets give inconsistent start and end radii.")
        # A rounded endpoint can be in bounds while its projection is outside.
        if drift:
            _inside(nx + drift * (dx - i) / end_radius,
                    ny + drift * (dy - j) / end_radius)
    return cx, cy, radius


def expand_arc(start, end, clockwise, *, i=None, j=None, r=None,
               max_segments=_MAX_SEGMENTS) -> list[tuple[float, float]]:
    """Return chord endpoints excluding start, including the exact supplied end.

    I/J are relative to start. Positive R selects the short arc, negative R
    the long arc. Clockwise means decreasing angle in numerical XY, even when
    a viewer draws positive Y down. Invalid or excessive arcs raise ValueError.
    """
    if type(clockwise) is not bool:
        raise ValueError("Arc direction must be a boolean.")
    if type(max_segments) is not int or not 1 <= max_segments <= _MAX_SEGMENTS:
        raise ValueError("Arc segment budget must be between 1 and 50,000.")
    start, end = _point(start), _point(end)
    cx, cy, radius = _circle(start, end, clockwise, i, j, r)

    # Build both directions in increasing angular order. A reversed move on
    # the same circle then visits exactly the same chord vertices in reverse.
    a, b = (end, start) if clockwise else (start, end)
    first = atan2(a[1] - cy, a[0] - cx)
    last = atan2(b[1] - cy, b[0] - cx)
    if last <= first:
        last += tau
    if start != end:
        # A purely radial discrepancy can look like a near-full turn if
        # coordinate rounding flips the sign of an almost zero angle.
        gap = min(last - first, tau - (last - first))
        if radius * gap <= max(1e-14 * radius, 4 * max(map(ulp, (*start, *end)))):
            raise ValueError("Arc endpoints do not define a resolvable sweep.")

    # Split at every crossed multiple of pi/2. Check the analytic extrema
    # before sampling so no excursion can hide between rendered vertices.
    anchors = []
    for k in range(-1, 6):
        angle = k * (pi / 2)
        if first < angle < last:
            u, v = _AXES[k % 4]
            anchors.append((angle, _inside(cx + u * radius, cy + v * radius)))
    anchors.append((last, b))

    # Sagitta = 2*r*sin(step/4)^2. This inverse avoids cancellation at large r.
    step = min(pi / 2, 4 * asin(sqrt(min(1, _SAGITTA / (2 * radius)))))
    spans = []
    previous = first
    for angle, point in anchors:
        count = ceil((angle - previous) / step)
        max_segments -= count
        if max_segments < 0:
            raise ValueError("Arc exceeds the remaining preview segment budget.")
        spans.append((previous, angle, count, point))
        previous = angle

    points = [a]
    for left, right, count, point in spans:
        for n in range(1, count):
            angle = left + (right - left) * n / count
            points.append(_inside(cx + radius * cos(angle), cy + radius * sin(angle)))
        if point != points[-1]:
            points.append(point)
    if clockwise:
        points.reverse()
    return points[1:]
