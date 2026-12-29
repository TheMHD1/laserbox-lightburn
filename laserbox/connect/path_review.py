"""Read-only measurements of marked linework in a complete local preview.

Input decimals use the shortest round-trip representation of each preview
number.
"""
from __future__ import annotations

from decimal import Decimal
from math import dist, fsum, gcd, hypot, lcm

MAX_SEGMENTS = 50_000
MAX_CONTOURS = 256


def _grid(segments):
    """Represent the decimal coordinates exactly on a common integer lattice."""
    if not isinstance(segments, (list, tuple)) or len(segments) > MAX_SEGMENTS:
        raise ValueError(f"Review requires at most {MAX_SEGMENTS:,} preview segments.")
    ratios = {}
    scale = 1
    for edge in segments:
        if (not isinstance(edge, (tuple, list)) or len(edge) != 5 or
                any(type(v) not in (float, int) or not 0 <= v <= limit
                    for v, limit in zip(edge, (500, 300, 500, 300, 1000)))):
            raise ValueError("Expected nominal XY preview segments and power in 0–1000.")
        if edge[0] == edge[2] and edge[1] == edge[3]:
            raise ValueError("A preview segment must have nonzero length.")
        for value in edge[:4]:
            if value not in ratios:
                n, d = Decimal(str(value)).as_integer_ratio()
                ratios[value] = n, d
                scale = lcm(scale, d)
    return {v: n * (scale // d) for v, (n, d) in ratios.items()}, scale


def _line(a, b):
    """Canonical primitive direction, line constant and dominant projection."""
    x, y = a
    dx, dy = b[0] - x, b[1] - y
    divisor = gcd(dx, dy)
    if dx < 0 or (dx == 0 and dy < 0):
        divisor = -divisor
    dx, dy = dx // divisor, dy // divisor
    axis = int(abs(dy) > abs(dx))
    return (dx, dy, dx * y - dy * x), (a[axis], b[axis])


def _overlap(intervals):
    """Count coverage chronologically without enumerating pairs of edges.

    Endpoint compression gives elementary spans. The successor links skip
    spans already counted once. Two prefix-maximum trees track the farthest
    prior end for each direction, so an opposite overlap is a strict test.
    """
    points = sorted({p for pair in intervals for p in pair})
    rank = {p: i for i, p in enumerate(points)}
    successor = list(range(len(points)))
    ends = [[0] * len(points) for _ in range(2)]

    def unseen(i):
        while successor[i] != i:
            successor[i] = successor[successor[i]]
            i = successor[i]
        return i

    total = partial = reverse = excess = 0
    for start, end in intervals:
        backward = start > end
        lo, hi = (rank[end], rank[start]) if backward else (rank[start], rank[end])
        cursor = unseen(lo)
        fresh = 0
        while cursor < hi:
            fresh += points[cursor + 1] - points[cursor]
            successor[cursor] = unseen(cursor + 1)
            cursor = successor[cursor]
        overlap = points[hi] - points[lo] - fresh
        if overlap:
            total += 1
            partial += int(fresh > 0)
            excess += overlap
            # Query starts strictly below hi. A shared endpoint has no length.
            i = hi
            opposite = ends[not backward]
            while i:
                if opposite[i] > lo:
                    reverse += 1
                    break
                i -= i & -i
        i = lo + 1
        same = ends[backward]
        while i < len(points):
            same[i] = max(same[i], hi)
            i += i & -i
    return total, partial, reverse, excess


def _convex(loop):
    """Require exact cyclic agreement with the strict convex hull, either way."""
    if len(loop) < 4 or loop[0] != loop[-1]:
        return False
    vertices = loop[:-1]
    ordered = sorted(set(vertices))
    if len(ordered) != len(vertices):
        return False

    def chain(points):
        result = []
        for x, y in points:
            while len(result) >= 2:
                (u, v), (s, t) = result[-2:]
                if (s - u) * (y - v) > (t - v) * (x - u):
                    break
                result.pop()
            result.append((x, y))
        return result[:-1]

    hull = chain(ordered) + chain(reversed(ordered))
    i = vertices.index(ordered[0])
    around = vertices[i:] + vertices[:i]
    return around == hull or around == hull[:1] + hull[:0:-1]


def _route(contours, scale):
    """Compare one block reversal of contour order with fixed first and last."""
    if len(contours) > MAX_CONTOURS:
        return None, f"Route comparison is limited to {MAX_CONTOURS} contours."
    if any(not _convex(loop) for loop in contours):
        return None, "Only closed, strictly convex contours qualify. Open or scan paths are excluded."
    if len(contours) < 4:
        return None, "At least four contours are needed with the first and last fixed."

    boxes = []
    starts = []
    for loop in contours:
        xs, ys = zip(*loop)
        x, y, u, v = min(xs), min(ys), max(xs), max(ys)
        for left, bottom, right, top in boxes:
            if x <= right and u >= left and y <= top and v >= bottom:
                return None, "Contour bounds touch, overlap or nest. Their order may matter."
        boxes.append((x, y, u, v))
        starts.append((loop[0][0] / scale, loop[0][1] / scale))

    # Reversing a block of closed contours changes just its two boundary
    # links. Each contour retains every vertex, start point and direction.
    links = [dist(a, b) for a, b in zip(starts, starts[1:])]
    best, pair = 0.0, None
    for i in range(len(links) - 2):
        for j in range(i + 2, len(links)):
            saved = (links[i] + links[j] - dist(starts[i], starts[j])
                     - dist(starts[i + 1], starts[j + 1]))
            if saved > best:
                best, pair = saved, (i, j)
    original = candidate = fsum(links)
    if pair and best > 1e-9:
        i, j = pair
        starts[i + 1:j + 1] = reversed(starts[i + 1:j + 1])
        candidate = min(original, fsum(dist(a, b) for a, b in zip(starts, starts[1:])))
    return {
        "travel_mm": original,
        "candidate_mm": candidate,
        "reduction_mm": original - candidate,
    }, "Travel between contours only. Tested reversing the order of one interior group, keeping each path direction."


def review_segments(segments):
    """Summarize complete preview linework, preserving the caller's data.

    A possible repeat is a later marked edge sharing positive length with any
    earlier mark, including intentional passes. Partial means some of the edge
    was new. Reversed means any prior overlap ran the other way. These counts
    can intersect. Repeated mm counts each traversal after the first once.

    Route metrics are geometric only. Callers must exclude truncated or
    incomplete previews. Runtime is O(n log n) plus at most 256² comparisons.
    """
    grid, scale = _grid(segments)
    lines = {}
    contours = []
    power = None
    marked = 0
    previous = None
    travel = 0
    reason = ""
    for x, y, u, v, s in segments:
        a, b = (grid[x], grid[y]), (grid[u], grid[v])
        if previous is not None and previous != a:
            reason = "The preview contains a gap without recorded travel."
        if not s:
            travel += 1
        else:
            marked += 1
            if power is None:
                power = s
            if s != power:
                reason = "Marked power varies. Layer and scan order may matter."
            if not contours or travel or previous != a:
                if contours and travel > 1:
                    reason = "Multiple travel moves between contours may be intentional."
                contours.append([a])
            contours[-1].append(b)
            travel = 0
            key, interval = _line(a, b)
            lines.setdefault(key, []).append(interval)
        previous = b

    repeats = partial = reverse = 0
    lengths = []
    for (dx, dy, _), intervals in lines.items():
        if len(intervals) < 2:
            continue
        count, some, opposite, length = _overlap(intervals)
        repeats += count
        partial += some
        reverse += opposite
        major, minor = sorted((abs(dx), abs(dy)), reverse=True)
        lengths.append(length / scale * hypot(1, minor / major))

    route = None
    if repeats:
        reason = "Possible repeats may be intentional passes. Their order was left unchanged."
    elif not marked:
        reason = "No marked segments."
    elif not reason:
        route, reason = _route(contours, scale)
    return {
        "marked_segments": marked,
        "contours": len(contours),
        "possible_repeats": repeats,
        "partial_repeats": partial,
        "reversed_repeats": reverse,
        "repeated_mm": fsum(lengths),
        "route": route,
        "route_reason": reason,
    }
