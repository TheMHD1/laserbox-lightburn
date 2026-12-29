"""Offline, zero-output framing of marked geometry in a Connect preview."""
from __future__ import annotations

from math import dist, fsum, hypot
from itertools import pairwise

from .path_review import _grid


def _chain(points):
    """One half of Andrew's convex hull, omitting the shared final point."""
    chain = []
    for x, y in points:
        while len(chain) >= 2:
            (a, b), (u, v) = chain[-2], chain[-1]
            if (u - a) * (y - b) > (v - b) * (x - a):
                break
            chain.pop()
        chain.append((x, y))
    return chain[:-1]


def outline(preview, kind="hull", *, clockwise=True):
    """Return a closed XY loop in mm, starting at the vertex nearest (0, 0).

    Winding is visual in the top-left preview. A two-vertex loop goes out and
    back. The virtual approach and return are counted only in total_mm.
    """
    # Playback may itself use outline() for a dashboard frame. Only request
    # validation of the original job here, never another frame.
    from .playback import _prepare

    if kind not in ("rectangle", "hull") or type(clockwise) is not bool:
        raise ValueError("Choose rectangle or hull and a boolean winding direction.")
    if (not isinstance(preview, dict) or preview.get("preview_origin") != "top_left"
            or preview.get("start_xy") != [0, 0]):
        raise ValueError("A frame requires a top-left preview from the virtual origin.")
    steps, revision = _prepare(preview, False)
    marked = [(s.x, s.y, s.u, s.v, s.power) for s in steps if s.power]
    if not marked:
        raise ValueError("A frame needs a marked path.")

    # Use the same exact decimal lattice as path review. Removing collinear
    # vertices then needs no arbitrary tolerance or coordinate rounding.
    grid, scale = _grid(marked)
    points = {(grid[x], grid[y]) for edge in marked for x, y in (edge[:2], edge[2:4])}
    left, right = min(points)[0], max(points)[0]
    top = min(y for x, y in points)
    bottom = max(y for x, y in points)
    if kind == "rectangle":
        points = {(left, top), (right, top), (right, bottom), (left, bottom)}
    ordered = sorted(points)
    vertices = _chain(ordered) + _chain(reversed(ordered))
    first = min(range(len(vertices)), key=lambda i: (
        vertices[i][0] ** 2 + vertices[i][1] ** 2, vertices[i]))
    loop = vertices[first:] + vertices[:first + 1]
    if not clockwise:
        loop.reverse()

    area2 = abs(sum(x * v - y * u for (x, y), (u, v) in pairwise(loop)))
    xy = [[x / scale, y / scale] for x, y in loop]
    perimeter = fsum(dist(a, b) for a, b in pairwise(xy))
    approach = hypot(*xy[0])
    return {
        "kind": kind, "revision": revision, "xy": xy, "vertices": len(vertices),
        "clockwise": clockwise, "area_mm2": area2 / (2 * scale ** 2),
        "bounds_mm": [left / scale, top / scale, right / scale, bottom / scale],
        "slack_mm": [left / scale, top / scale, (500 * scale - right) / scale,
                     (300 * scale - bottom) / scale],
        "perimeter_mm": perimeter, "approach_mm": approach, "total_mm": perimeter + 2 * approach,
        "requested_power": 0, "simulated": True,
    }
