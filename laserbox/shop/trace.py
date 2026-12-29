"""Turn marker lines on paper, seen by the lid camera, into vectors at true size.

    desk = TraceDesk()
    draft = desk.detect(photo, {"region": [x0, y0, x1, y1]}, beam_map=beam)
    desk.confirm(draft["id"], draft["digest"])
    desk.export(draft["id"])          # {"svg": ..., "upload": {...}}

"Photo" is the corrected editor view, StockPlane(grid, thickness).jpeg(..., editor=True):
1960 x 1160 pixels over 490 x 290 mm, so pixel (i, j) is centred on ((i+.5)/4, (j+.5)/4) mm.
Results are bed millimetres, top left origin, Y down, after BeamMap.photo_to_bed.

Needs Pillow only. Nothing here contacts LightBurn or the Laserbox, or starts anything.
"""
from __future__ import annotations

from collections import OrderedDict
import functools
from hashlib import sha256
from io import BytesIO
import math
import os
from pathlib import Path
import re
import secrets
import stat
import threading

from ..paths import private_folder as make_folder, write_private

PX_PER_MM = 4
VIEW_MM = (490, 290)
SIZE = (VIEW_MM[0]*PX_PER_MM, VIEW_MM[1]*PX_PER_MM)
MAX_PHOTO = 16*1024*1024
PAPER = 230       # value of bare paper in ink_map
MAX_PATHS = 3000
MAX_POINTS = 60000

# Smallest marks kept complete and separate in every simulated camera frame with a black
# marker, at up to twice the blur of a sharp photo (analysis/live/trace_offcuts.md).
# They are not measured on real paper.
LIMITS = {"centerline": {"line_mm": 0.3, "gap_mm": 0.6},
          "outline": {"line_mm": 0.5, "gap_mm": 0.6},
          "basis": "simulated camera frames, black marker on white paper"}


class TraceError(ValueError):
    """The photo, region or request cannot be used. The message says why."""


# ---------------------------------------------------------------- shared input checks

def number(value, low, high, name):
    if type(value) not in (int, float) or not low <= value <= high:
        raise TraceError(f"{name} must be a number from {low:g} to {high:g}.")
    return float(value)


def load_photo(photo):
    """Corrected editor view as JPEG or PNG bytes, or a Pillow image."""
    from PIL import Image
    if isinstance(photo, (bytes, bytearray)):
        if not 0 < len(photo) <= MAX_PHOTO:
            raise TraceError("The photo is empty or too large.")
        try:
            with Image.open(BytesIO(photo), formats=("JPEG", "PNG")) as source:
                if source.size != SIZE:
                    raise TraceError("Use the corrected 1960 x 1160 bed photo.")
                return source.convert("RGB")
        except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
            raise TraceError("The photo could not be read.") from exc
    if not isinstance(photo, Image.Image) or photo.size != SIZE:
        raise TraceError("Use the corrected 1960 x 1160 bed photo.")
    return photo.convert("RGB")


def polygon(points, name="Outline", low=3, high=400):
    """Check a closed outline in view millimetres and return it as float pairs."""
    if not isinstance(points, (list, tuple)) or not low <= len(points) <= high:
        raise TraceError(f"{name} needs {low} to {high} corners.")
    out = []
    for p in points:
        if not isinstance(p, (list, tuple)) or len(p) != 2:
            raise TraceError(f"{name} corners must be [x, y] pairs in mm.")
        out.append((number(p[0], 0, VIEW_MM[0], f"{name} X"), number(p[1], 0, VIEW_MM[1], f"{name} Y")))
    if abs(area(out)) < .01:
        raise TraceError(f"{name} has no area.")
    return out


def region_polygon(region):
    if isinstance(region, (list, tuple)) and len(region) == 4 and all(type(v) in (int, float) for v in region):
        x0, y0, x1, y1 = region
        if not (x0 < x1 and y0 < y1):
            raise TraceError("Draw the region from top left to bottom right.")
        region = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
    points = polygon(region, "Region", high=48)
    left, top, right, bottom = bounds(points)
    if right-left < 5 or bottom-top < 5:
        raise TraceError("Choose a region of at least 5 x 5 mm.")
    return points


# ---------------------------------------------------------------- plane geometry

def area(points):
    """Signed area. Positive runs clockwise on screen (Y down)."""
    return sum(a[0]*b[1]-b[0]*a[1] for a, b in zip(points, (*points[1:], points[0])))/2


def bounds(points):
    xs, ys = zip(*points)
    return min(xs), min(ys), max(xs), max(ys)


def inside(points, x, y):
    """Even-odd test. Points exactly on an edge may go either way."""
    result = False
    ax, ay = points[-1]
    for bx, by in points:
        if (ay > y) != (by > y) and x < ax+(y-ay)*(bx-ax)/(by-ay):
            result = not result
        ax, ay = bx, by
    return result


def to_segment(p, a, b):
    """Nearest point on a segment and its distance."""
    dx, dy = b[0]-a[0], b[1]-a[1]
    size = dx*dx+dy*dy
    t = 0 if size == 0 else max(0, min(1, ((p[0]-a[0])*dx+(p[1]-a[1])*dy)/size))
    q = a[0]+t*dx, a[1]+t*dy
    return math.dist(p, q), q


def _split(points, first, last, tolerance, keep):
    """Douglas-Peucker without recursion."""
    stack = [(first, last)]
    while stack:
        i, j = stack.pop()
        if j-i < 2:
            continue
        a, b = points[i], points[j]
        dx, dy = b[0]-a[0], b[1]-a[1]
        size = dx*dx+dy*dy
        worst, at = tolerance*tolerance, None
        for k in range(i+1, j):
            px, py = points[k][0]-a[0], points[k][1]-a[1]
            if size:
                t = (px*dx+py*dy)/size
                t = 0 if t < 0 else 1 if t > 1 else t
                px, py = px-t*dx, py-t*dy
            d = px*px+py*py
            if d > worst:
                worst, at = d, k
        if at is not None:
            keep.append(at)
            stack += (i, at), (at, j)


def simplify(points, tolerance, closed):
    """Indices to keep. No dropped point is further than the tolerance from its chord."""
    n = len(points)
    if n < 4:
        return list(range(n))
    if not closed:
        keep = [0, n-1]
        _split(points, 0, n-1, tolerance, keep)
        return sorted(keep)
    # Start on an extreme point, so the arbitrary seam is not left as a false corner.
    cx, cy = sum(p[0] for p in points)/n, sum(p[1] for p in points)/n
    start = max(range(n), key=lambda i: math.dist(points[i], (cx, cy)))
    turned = [*points[start:], *points[:start], points[start]]
    far = max(range(n), key=lambda i: math.dist(turned[i], turned[0]))
    keep = [0, far]
    _split(turned, 0, far, tolerance, keep)
    _split(turned, far, n, tolerance, keep)
    keep = sorted(set(keep))
    if len(keep) < 3:
        a, b = turned[0], turned[far]
        keep = sorted({*keep, max((i for i in range(n) if i not in keep),
                                  key=lambda i: to_segment(turned[i], a, b)[0])})
    return sorted((i+start) % n for i in keep)


def tidy(points, closed, max_deviation, sigma=2.5):
    """Smooth and thin out a dense path. Returns (path, largest movement in mm).

    Half the allowance is for smoothing and half for dropping points, so no detected
    point ends up further than max_deviation from the returned path.
    """
    n = len(points)
    budget = max_deviation/2
    smooth = points
    if n >= 5:
        reach = min(int(3*sigma), (n-1)//2)
        kernel = [math.exp(-.5*(k/sigma)**2) for k in range(-reach, reach+1)]
        smooth = []
        for i, p in enumerate(points):
            r = reach if closed else min(reach, i, n-1-i)
            sx = sy = total = 0
            for k in range(-r, r+1):
                q, weight = points[(i+k) % n], kernel[k+reach]
                sx, sy, total = sx+weight*q[0], sy+weight*q[1], total+weight
            dx, dy = sx/total-p[0], sy/total-p[1]
            move = math.hypot(dx, dy)
            if move > budget:
                dx, dy = dx*budget/move, dy*budget/move
            smooth.append((p[0]+dx, p[1]+dy))
    keep = simplify(smooth, budget, closed)
    path = [smooth[i] for i in keep]
    worst = 0.
    pairs = list(zip(keep, keep[1:]))
    if closed and len(keep) > 2:
        pairs.append((keep[-1], keep[0]+n))
    for i, j in pairs:
        a, b = smooth[i % n], smooth[j % n]
        for k in range(i, j+1):
            worst = max(worst, to_segment(points[k % n], a, b)[0])
    return path, worst


# ---------------------------------------------------------------- pixels to shapes

def runs(row):
    """(start, stop) of the non-zero stretches of one row of bytes."""
    return [m.span() for m in re.finditer(rb"[^\x00]+", row)]


def components(mask, width, height, diagonal=True):
    """Connected areas of a byte mask as lists of (y, x0, x1), scanning top to bottom."""
    parent, rows, previous = [], [], []
    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    reach = 1 if diagonal else 0
    for y in range(height):
        current, k = [], 0
        for a, b in runs(mask[y*width:(y+1)*width]):
            label = len(parent)
            parent.append(label)
            while k < len(previous) and previous[k][1]+reach <= a:
                k += 1
            j = k
            while j < len(previous) and previous[j][0] < b+reach:
                parent[find(previous[j][2])] = find(label)
                j += 1
            current.append((a, b, label))
            rows.append((y, a, b, label))
        previous = current
    groups = {}
    for y, a, b, label in rows:
        groups.setdefault(find(label), []).append((y, a, b))
    return list(groups.values())


def extent(part):
    """Pixel box of one component: x0, y0, x1, y1, end exclusive."""
    return (min(r[1] for r in part), part[0][0], max(r[2] for r in part), part[-1][0]+1)


_T, _R, _B, _L = range(4)
_CELLS = {1: ((_T, _L),), 2: ((_R, _T),), 4: ((_B, _R),), 8: ((_L, _B),),
          3: ((_R, _L),), 6: ((_B, _T),), 12: ((_L, _R),), 9: ((_T, _B),),
          14: ((_L, _T),), 13: ((_T, _R),), 11: ((_R, _B),), 7: ((_B, _L),)}


def contours(image, level):
    """Closed contours around values below the level, between pixel centres.

    Points are pixel indices. Solid shapes run clockwise on screen, holes the other way.
    """
    from PIL import Image
    width, height = image.width+2, image.height+2
    padded = Image.new("L", (width, height), 255)
    padded.paste(image, (1, 1))
    data = padded.tobytes()
    packed = padded.point([255 if v < level else 0 for v in range(256)], "1").tobytes()
    stride = (width+7)//8
    rows = [int.from_bytes(packed[y*stride:(y+1)*stride], "big") for y in range(height)]
    top = 8*stride-1
    following = {}
    for y in range(height-1):
        a, b = rows[y], rows[y+1]
        # The padding is never inside, so stray bits past either end cannot occur.
        mixed = (a ^ a << 1) | (b ^ b << 1) | (a ^ b)
        while mixed:
            low = mixed & -mixed
            mixed ^= low
            x = top-low.bit_length()+1
            i = y*width+x
            v = data[i], data[i+1], data[i+width+1], data[i+width]
            case = sum(1 << k for k in range(4) if v[k] < level)
            if case in (0, 15):
                continue
            if case in (5, 10):
                joined = sum(v)/4 < level
                if case == 5:
                    pairs = ((_T, _R), (_B, _L)) if joined else ((_T, _L), (_B, _R))
                else:
                    pairs = ((_L, _T), (_R, _B)) if joined else ((_R, _T), (_L, _B))
            else:
                pairs = _CELLS[case]
            keys = 2*i, 2*(i+1)+1, 2*(i+width), 2*i+1
            for start, stop in pairs:
                following[keys[start]] = keys[stop]
    shapes = []
    while following:
        key, target = following.popitem()
        loop = [key]
        while target != key:
            loop.append(target)
            target = following.pop(target)
        shape = []
        for k in loop:
            i = k >> 1
            u, v = data[i], data[i+(width if k & 1 else 1)]
            t = (level-u)/(v-u)
            y, x = divmod(i, width)
            shape.append((x-1, y+t-1) if k & 1 else (x+t-1, y-1))
        shapes.append(shape)
    return shapes


def _codes(on, i, w):
    return (on[i-w] | on[i-w+1] << 1 | on[i+1] << 2 | on[i+w+1] << 3
            | on[i+w] << 4 | on[i+w-1] << 5 | on[i-1] << 6 | on[i-w-1] << 7)


def _removable():
    """Neighbourhoods where dropping the centre neither breaks a line nor shortens an end."""
    table = bytearray(256)
    for code in range(256):
        p = [code >> k & 1 for k in range(8)]     # clockwise from north
        groups = sum(not p[k] and (p[k+1] or p[(k+2) % 8]) for k in (0, 2, 4, 6))
        table[code] = sum(p) >= 2 and groups == 1
    return table


_REMOVABLE = _removable()


def thin(on, width):
    """Reduce a mask of 0 and 1 with an empty border to one-pixel centre lines, in place.

    Peels one side at a time and rechecks each pixel, so diagonal lines survive too.
    """
    around = (-width, -width+1, 1, width+1, width, width-1, -1, -width-1)
    active = {i for i, v in enumerate(on) if v and not (on[i-1] and on[i+1] and on[i-width] and on[i+width])}
    while active:
        touched = set()
        for side in (-width, width, 1, -1):
            for i in sorted(i for i in active if on[i] and not on[i+side]):
                if _REMOVABLE[_codes(on, i, width)]:
                    on[i] = 0
                    fresh = [i+d for d in around if on[i+d]]
                    touched.update(fresh)
        active = touched


def half_widths(on, width):
    """Approximate distance in pixels from each marked pixel to the edge of its stroke."""
    far = [0]*len(on)
    marked = [i for i, v in enumerate(on) if v]
    for i in marked:
        far[i] = min(far[i-1]+3, far[i-width]+3, far[i-width-1]+4, far[i-width+1]+4)
    for i in reversed(marked):
        far[i] = min(far[i], far[i+1]+3, far[i+width]+3, far[i+width+1]+4, far[i+width-1]+4)
    return far


# ---------------------------------------------------------------- centre lines

class _Strokes:
    """Pixel skeleton -> strokes that run straight through crossings."""

    def __init__(self, on, width):
        self.w = width
        self.far = half_widths(on, width)
        thin(on, width)
        self.on = on
        self.pixels = [i for i, v in enumerate(on) if v]
        self.edges = []        # [pixel list, junction or None, junction or None]
        self.loops, self.dots = [], []
        self.centres, self.radii = [], []
        self._graph()
        self._prune()

    def xy(self, i):
        y, x = divmod(i, self.w)
        return float(x), float(y)

    def near(self, i):
        """Neighbours, ignoring a diagonal that is already joined through a side."""
        on, w = self.on, self.w
        n, e, s, west = on[i-w], on[i+1], on[i+w], on[i-1]
        out = [j for j, v in ((i-w, n), (i+1, e), (i+w, s), (i-1, west)) if v]
        for j, a, b in ((i-w+1, n, e), (i+w+1, s, e), (i+w-1, s, west), (i-w-1, n, west)):
            if on[j] and not a and not b:
                out.append(j)
        return out

    def _graph(self):
        links = {i: self.near(i) for i in self.pixels}
        owner = {}
        for i in self.pixels:
            if len(links[i]) > 2 and i not in owner:
                group, stack = [], [i]
                owner[i] = len(self.centres)
                while stack:
                    j = stack.pop()
                    group.append(j)
                    for k in links[j]:
                        if len(links[k]) > 2 and k not in owner:
                            owner[k] = owner[i]
                            stack.append(k)
                points = [self.xy(j) for j in group]
                self.centres.append(tuple(sum(c)/len(c) for c in zip(*points)))
                self.radii.append(max(self.far[j] for j in group)/3)
        used = set()
        def walk(start, step):
            path = [start, step]
            while len(links[path[-1]]) == 2:
                a, b = links[path[-1]]
                following = b if a == path[-2] else a
                path.append(following)
                if following == start:
                    break
            return path
        for i in self.pixels:
            if len(links[i]) == 2:
                continue
            if not links[i]:
                self.dots.append(i)
            for j in links[i]:
                if (i, j) in used or (i in owner and owner.get(j) == owner[i]):
                    continue
                path = walk(i, j)
                used |= {(i, j), (path[-1], path[-2])}
                self.edges.append([path, owner.get(path[0]), owner.get(path[-1])])
        seen = {p for e in self.edges for p in e[0]}
        for i in self.pixels:
            if i not in seen and len(links[i]) == 2:
                path = walk(i, links[i][0])
                seen.update(path)
                self.loops.append(path[:-1] if path[-1] == path[0] else path)

    def _length(self, path):
        return sum(math.dist(self.xy(a), self.xy(b)) for a, b in zip(path, path[1:]))

    def _prune(self):
        """Drop thinning whiskers, then merge junctions split by a wide crossing."""
        at = {}
        for e in self.edges:
            for j in (e[1], e[2]):
                if j is not None:
                    at.setdefault(j, []).append(e)
        gone = []
        for j, group in at.items():
            whiskers = [e for e in group if (e[1] is None) != (e[2] is None)
                        and self._length(e[0]) <= 1.3*self.radii[j]+2]
            longest = max(whiskers, key=lambda e: len(e[0]), default=None)
            others = [e for e in group if not any(e is x for x in whiskers)]
            if whiskers and len(others) == 1 and others[0][1] != others[0][2]:
                # A forked stroke end. Run the stroke on to its tip as a free end.
                tail = longest[0] if longest[1] == j else longest[0][::-1]
                main = others[0]
                if main[1] == j:
                    main[:] = [main[0][::-1], main[2], main[1]]
                main[0] += [i for i in tail if i not in main[0][-3:]]
                main[2] = None
            elif whiskers and not others:
                whiskers.remove(longest)
            gone += whiskers
        self.edges = [e for e in self.edges if not any(e is g for g in gone)]
        parent = list(range(len(self.centres)))
        def find(i):
            while parent[i] != i:
                i = parent[i]
            return i
        kept = []
        for e in self.edges:
            a, b = e[1], e[2]
            if a is not None and b is not None and self._length(e[0]) <= 1.5*(self.radii[a]+self.radii[b])+2:
                a, b = find(a), find(b)
                if a != b:
                    parent[a] = b
                    apart = math.dist(self.centres[a], self.centres[b])/2
                    self.centres[b] = tuple((u+v)/2 for u, v in zip(self.centres[a], self.centres[b]))
                    self.radii[b] = max(self.radii[a], self.radii[b])+apart
                    continue
                if len(e[0]) < 4:
                    continue
            kept.append(e)
        for e in kept:
            e[1:] = [None if j is None else find(j) for j in e[1:]]
        self.edges = []
        for e in kept:
            middle = e[0][len(e[0])//2]
            if e[1] is None and e[2] is None and self._length(e[0]) <= self.far[middle]/3:
                self.dots.append(middle)
            else:
                self.edges.append(e)

    @staticmethod
    def _straighten_end(points, radius):
        """Thinning runs into one corner of a blunt stroke end. Carry on straight instead."""
        k = next((k for k, p in enumerate(points) if math.dist(p, points[0]) > 1.5*radius), 0)
        if radius < 1.5 or not k or k+3 >= len(points):
            return
        (x, y), q = points[k], points[min(k+10, len(points)-1)]
        dx, dy = x-q[0], y-q[1]
        size = math.hypot(dx, dy) or 1
        dx, dy = dx/size, dy/size
        for i in range(k):
            along = (points[i][0]-x)*dx+(points[i][1]-y)*dy
            points[i] = x+along*dx, y+along*dy

    def _without_tip(self, group, heading, radius, dropped):
        """Two strokes meeting at a sharp angle share one stem up to the tip. Leave it out."""
        if len(group) != 3:
            return group
        for stem in group:
            path, a, b = self.edges[stem[0]]
            first, second = (g for g in group if g is not stem)
            between = abs(math.remainder(heading(first)-heading(second), 2*math.pi))
            if (a is None or b is None) and between < math.pi/2:
                shared = radius/max(.1, math.sin(between/2))
                away = abs(math.remainder(heading(stem)-heading(first), 2*math.pi))
                if self._length(path) <= 1.3*shared+3 and away > math.pi/2:
                    dropped.add(stem[0])
                    return [first, second]
        return group

    def paths(self, refine):
        """[(points, closed)], points as pixel indices. Refine nudges onto the ink centre."""
        ends, meeting = {}, {}
        for _, a, b in self.edges:
            for j in (a, b):
                meeting[j] = meeting.get(j, 0)+1
        # Thinning bends strokes near a crossing. Leave that stretch out and go straight.
        clear = {j: self.radii[j]*(1.7 if meeting[j] > 3 else 1.3)+1 for j in meeting if j is not None}
        trimmed = []
        for n, (path, a, b) in enumerate(self.edges):
            points = [self.xy(i) for i in path]
            widths = [self.far[i]/3 for i in path]
            keep = range(len(points))
            for j in (a, b):
                if j is not None:
                    keep = [k for k in keep if math.dist(points[k], self.centres[j]) > clear[j]]
            if len(keep) < 2:
                # Too short to have a direction of its own.
                keep = range(len(points))
            moved = refine(points, widths, False)
            for flip, j in ((False, a), (True, b)):
                if j is None:
                    moved = moved[::-1] if flip else moved
                    self._straighten_end(moved, max(widths))
                    moved = moved[::-1] if flip else moved
            trimmed.append([moved[k] for k in keep])
            for end, j in enumerate((a, b)):
                if j is not None:
                    ends.setdefault(j, []).append((n, end))
        partner, corners, dropped = {}, {}, set()
        loose = []
        for j, group in ends.items():
            def heading(item):
                line = trimmed[item[0]]
                line = line if item[1] == 0 else line[::-1]
                p, q = line[0], line[min(len(line)-1, 8)]
                return math.atan2(q[1]-p[1], q[0]-p[0])
            group = self._without_tip(group, heading, self.radii[j], dropped)
            options = []
            for x, first in enumerate(group):
                for second in group[x+1:]:
                    bend = abs(math.remainder(heading(first)-heading(second)-math.pi, 2*math.pi))
                    if len(group) == 2 or bend < math.radians(50):
                        options.append((bend, first, second))
            for bend, first, second in sorted(options):
                if first not in partner and second not in partner:
                    partner[first], partner[second] = second, first
                    if bend > math.radians(30):
                        # Two strokes meeting in a point merge before the tip. Restore the tip.
                        a, b = heading(first), heading(second)
                        p, q = (trimmed[n][0 if end == 0 else -1] for n, end in (first, second))
                        det = math.sin(a-b)
                        if abs(det) > .1:
                            t = ((q[0]-p[0])*-math.sin(b)+(q[1]-p[1])*math.cos(b))/det
                            tip = p[0]+t*math.cos(a), p[1]+t*math.sin(a)
                            reach = self.radii[j]/max(.1, abs(math.sin((a-b)/2)))
                            if math.dist(tip, self.centres[j]) < 1.5*reach+5:
                                corners[first] = corners[second] = tip
            loose += [(item, j) for item in group if item not in partner]
        result, done, chains = [], set(dropped), {}
        order = sorted(range(len(trimmed)), key=lambda n: ((n, 0) in partner) + ((n, 1) in partner))
        for n in order:
            if n in done:
                continue
            end = 0 if (n, 0) not in partner else 1 if (n, 1) not in partner else 0
            first, line, closed = (n, end), [], False
            while True:
                m, start = first
                done.add(m)
                chains[(m, start)] = chains[(m, 1-start)] = len(result)
                line += trimmed[m] if start == 0 else trimmed[m][::-1]
                following = partner.get((m, 1-start))
                if following is None:
                    break
                if (m, 1-start) in corners:
                    line.append(corners[m, 1-start])
                if following[0] in done:
                    closed = following == (n, end)
                    break
                first = following
            result.append((line, closed))
        # A stem ends on the stroke it meets.
        for item, j in loose:
            line, closed = result[chains[item]]
            end = trimmed[item[0]][0 if item[1] == 0 else -1]
            spot = self.centres[j]
            reach = 2*self.radii[j]+2
            for other in {chains[e] for e in ends[j] if e in partner}-{chains[item]}:
                points = result[other][0]
                d, q = min((to_segment(spot, a, b) for a, b in zip(points, points[1:])), default=(1e9, spot))
                if d < reach:
                    reach, spot = d, q
            if line[-1] == end:
                line.append(spot)
            elif line[0] == end:
                line.insert(0, spot)
        for path in self.loops:
            points = [self.xy(i) for i in path]
            result.append((refine(points, [self.far[i]/3 for i in path], True), True))
        return result


def _centre(depth, width, height, floor):
    """Move skeleton points across the stroke onto the centre of its darkness."""
    def value(x, y):
        i, j = int(x), int(y)
        if not (0 <= i < width-1 and 0 <= j < height-1):
            return 0
        u, v, k = x-i, y-j, j*width+i
        return ((depth[k]*(1-u)+depth[k+1]*u)*(1-v)+(depth[k+width]*(1-u)+depth[k+width+1]*u)*v)-floor

    def refine(points, widths, closed):
        n, out = len(points), []
        for i, (x, y) in enumerate(points):
            if closed:
                a, b = points[(i-4) % n], points[(i+4) % n]
            else:
                a, b = points[max(0, i-4)], points[min(n-1, i+4)]
            dx, dy = b[0]-a[0], b[1]-a[1]
            size = math.hypot(dx, dy)
            if size == 0:
                out.append((x, y))
                continue
            nx, ny = -dy/size, dx/size
            total = moment = peak = 0
            steps = int(2*widths[i])+4
            for side in (1, -1):
                low = 256
                for k in range(0 if side == 1 else 1, steps+1):
                    offset = side*k/2
                    v = value(x+nx*offset, y+ny*offset)
                    if v <= 0:
                        if k > 1:
                            break
                        continue
                    peak, low = max(peak, v), min(low, v)
                    if v > 1.3*low and low < .7*peak and k > 2:
                        break       # the next stroke along
                    total += v
                    moment += v*offset
            shift = moment/total if total else 0
            limit = widths[i]/2+.75
            shift = max(-limit, min(limit, shift))
            out.append((x+nx*shift, y+ny*shift))
        return out
    return refine


# ---------------------------------------------------------------- paths

def join(paths, gap):
    """Join open ends that nearly touch and carry on in the same direction. Dense paths."""
    lines = [list(p) for p, closed in paths if not closed]
    result = [(p, True) for p, closed in paths if closed]
    if gap > 0 and len(lines) <= 800:
        def heading(line, end):
            p, q = (line[0], line[min(len(line)-1, 10)]) if end == 0 else (line[-1], line[max(-len(line), -11)])
            return math.atan2(p[1]-q[1], p[0]-q[0])     # pointing outwards
        options = []
        ends = [(n, e, lines[n][0 if e == 0 else -1]) for n in range(len(lines)) for e in (0, 1)]
        for i, (n, e, p) in enumerate(ends):
            for m, f, q in ends[i+1:]:
                d = math.dist(p, q)
                if d > gap or (n == m and len(lines[n]) < 12):
                    continue
                bend = abs(math.remainder(heading(lines[n], e)-heading(lines[m], f)-math.pi, 2*math.pi))
                if d > .3:
                    across = math.atan2(q[1]-p[1], q[0]-p[0])
                    bend = max(bend, abs(math.remainder(heading(lines[n], e)-across, 2*math.pi)))
                if bend < math.radians(50):
                    options.append((d+bend*gap/2, (n, e), (m, f)))
        link = {}
        for _, a, b in sorted(options):
            if a not in link and b not in link:
                link[a], link[b] = b, a
        done = set()
        for n in sorted(range(len(lines)), key=lambda n: ((n, 0) in link)+((n, 1) in link)):
            if n in done:
                continue
            start = 0 if (n, 0) not in link else 1 if (n, 1) not in link else 0
            at, line, closed = (n, start), [], False
            while at:
                done.add(at[0])
                line += lines[at[0]] if at[1] == 0 else lines[at[0]][::-1]
                at = link.get((at[0], 1-at[1]))
                if at and at[0] in done:
                    closed = at == (n, start)
                    break
            result.append((line, closed))
    else:
        result += [(line, False) for line in lines]
    return result


def order(paths, start=(0., 0.)):
    """Inner shapes before the shapes around them, then the nearest path next."""
    boxes = [bounds(p) for p, _ in paths]
    depth = []
    for n, (p, _) in enumerate(paths):
        x, y = p[0]
        depth.append(sum(closed and m != n and boxes[m][0] <= x <= boxes[m][2]
                         and boxes[m][1] <= y <= boxes[m][3] and inside(q, x, y)
                         for m, (q, closed) in enumerate(paths)))
    result, here = [], start
    for level in sorted(set(depth), reverse=True):
        left = [paths[n] for n in range(len(paths)) if depth[n] == level]
        while left:
            best = None
            for n, (p, closed) in enumerate(left):
                for k in (range(0, len(p), max(1, len(p)//24)) if closed else (0, len(p)-1)):
                    d = math.dist(here, p[k])
                    if best is None or d < best[0]:
                        best = d, n, k
            _, n, k = best
            p, closed = left.pop(n)
            p = p[k:]+p[:k] if closed else p if k == 0 else p[::-1]
            result.append((p, closed))
            here = p[0] if closed else p[-1]
    return result


def svg(paths, title="Traced from the bed photo"):
    """Millimetre SVG covering the 490 x 290 mm bed, one path per line."""
    lines = []
    for p, closed in paths:
        body = "L".join(f"{x:.3f} {y:.3f}" for x, y in p)
        lines.append(f'<path d="M{body}{"Z" if closed else ""}"/>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{VIEW_MM[0]}mm" height="{VIEW_MM[1]}mm" '
            f'viewBox="0 0 {VIEW_MM[0]} {VIEW_MM[1]}"><title>{title}</title>'
            '<g fill="none" stroke="#000000" stroke-width="0.1">'+"".join(lines)+"</g></svg>")


# ---------------------------------------------------------------- tracing

def ink_map(photo, box, reach_mm=25):
    """How bright each pixel is compared with the bare paper near it, PAPER = paper.

    The paper level is found per colour channel, so uneven light and tinted light are
    removed together, and the darkest channel is kept, so coloured pens count. Filled
    shapes up to twice the reach across are recognised as ink.
    """
    from PIL import Image, ImageChops, ImageFilter, ImageMath
    crop = photo.crop(box)
    blur = ImageFilter.GaussianBlur(3)
    clip = lambda image: image.convert("L")
    ratio = lambda a: a["ink"]*255/a["max"](a["paper"], 1)+.5
    small, wide, bare = [], [], None
    for channel in crop.split():
        # First guess: the brightest paper within reach, which skips over any stroke.
        # A short reach follows the light. A long one also skips large filled shapes.
        base = channel.reduce(PX_PER_MM)
        def fill(reach):
            level = base
            for size in (ImageFilter.MaxFilter(3), ImageFilter.MinFilter(3)):
                for _ in range(reach):
                    level = level.filter(size)
            return level
        near, level = fill(6), fill(reach_mm).filter(blur)
        # The long reach takes its level from the brightest paper up to 25 mm away. Toward a dim
        # corner bare paper is far below that, so only a clearly darker area may count as filled.
        # At 180 instead of 140 shaded paper was traced as ink.
        for ink, paper, limit in ((base, near, 225), (near, level, 140)):
            clear = clip(ImageMath.lambda_eval(ratio, ink=ink.convert("F"), paper=paper.convert("F")))
            clear = clear.point([255 if v > limit else 0 for v in range(256)])
            bare = clear if bare is None else ImageChops.darker(bare, clear)
        small.append(base)
        wide.append(level)
    # Second pass: average only bare paper, so the level follows the light closely.
    bare = bare.filter(ImageFilter.MinFilter(3))
    weight = bare.filter(blur)
    enough = weight.point([255 if v > 60 else 0 for v in range(256)])
    ratios, brightest = [], 0
    for channel, base, level in zip(crop.split(), small, wide):
        near = clip(ImageMath.lambda_eval(ratio, ink=ImageChops.multiply(base, bare).filter(blur).convert("F"),
                                          paper=weight.convert("F")))
        level = Image.composite(near, level, enough)
        brightest = max(brightest, level.resize((1, 1), Image.Resampling.BOX).getpixel((0, 0)))
        level = level.resize(crop.size, Image.Resampling.BICUBIC)
        # Leave headroom above 255 so that paper noise is not clipped on one side.
        ratios.append(clip(ImageMath.lambda_eval(
            lambda a: a["ink"]*PAPER/a["max"](a["paper"], 1)+.5,
            ink=channel.convert("F"), paper=level.convert("F"))))
    return ImageChops.darker(ratios[0], ImageChops.darker(ratios[1], ratios[2])), brightest


def _levels(histogram):
    """Paper level, its spread and the ink level."""
    peak = max(range(PAPER*3//4, 256), key=lambda v: histogram[v])
    plain = histogram[:]
    plain[:int(.8*peak)] = [0]*int(.8*peak)
    def percentile(counts, share):
        left = share*sum(counts)
        for v, n in enumerate(counts):
            left -= n
            if left <= 0:
                return v
        return 0
    paper = percentile(plain, .5)
    spread = max(1., float(paper-percentile(plain, .16)))
    marks = histogram[:max(0, int(paper-max(20, 5*spread)))]
    return paper, spread, percentile(marks, .2) if sum(marks) else 0, sum(marks)


def trace(photo, region, *, mode="centerline", threshold=None, smallest_mm=1.0, join_mm=1.0,
          smooth_mm=0.15, beam_map=None, thickness=0.0):
    """Trace the marks inside a region of the corrected photo. Pure, returns a dict.

    region        [x0, y0, x1, y1] or a list of corners, in photo mm. Paper only.
    mode          "centerline" follows pen strokes, "outline" goes round filled shapes.
    threshold     Percent darker than the paper that counts as ink, 5 to 90. None = automatic.
    smallest_mm   Marks whose longest side is shorter than this are ignored.
    join_mm       Largest break in a stroke that is bridged. 0 leaves breaks alone.
    smooth_mm     No detected point is further than this from the result, except where
                  strokes cross. Measured value in "deviation_mm".
    beam_map      BeamMap from laserbox.shop.align, or None for the plain camera scale.
    thickness     Paper surface height above the bed in mm.
    """
    from PIL import Image, ImageChops, ImageDraw, ImageFilter
    if mode not in ("centerline", "outline"):
        raise TraceError("Mode must be centerline or outline.")
    if threshold is not None:
        threshold = number(threshold, 5, 90, "Threshold")
    smallest_mm = number(smallest_mm, .25, 50, "Smallest mark")
    join_mm = number(join_mm, 0, 10, "Join distance")
    smooth_mm = number(smooth_mm, .05, 2, "Smoothing")
    thickness = number(thickness, 0, 21, "Thickness")
    points = region_polygon(region)
    photo = load_photo(photo)
    x0, y0, x1, y1 = bounds(points)
    box = (math.floor(x0*4), math.floor(y0*4), min(SIZE[0], math.ceil(x1*4)), min(SIZE[1], math.ceil(y1*4)))
    ink, paper_level = ink_map(photo, box)
    warnings = []
    if paper_level < 60:
        raise TraceError("This part of the photo is too dark. Choose an area that is mostly bare white paper, "
                         "with the bed light on.")
    width, height = ink.size
    chosen = Image.new("L", ink.size, 0)
    ImageDraw.Draw(chosen).polygon([(x*4-box[0]-.5, y*4-box[1]-.5) for x, y in points], fill=255)
    ink = Image.composite(ink, Image.new("L", ink.size, 255), chosen)
    paper, spread, darkest, count = _levels(ink.histogram(chosen))
    region_pixels = chosen.histogram()[255]
    if threshold is None:
        if count < 6:
            raise TraceError("No marks found. Use a darker pen, a closer region or a lower threshold.")
        share = .45 if mode == "centerline" else .5
        depth = max(5*spread, 12, share*(paper-darkest))
        threshold = min(90., max(5., 100*depth/paper))
        threshold = round(threshold, 1)
    level = math.floor(paper*(1-threshold/100))+.5
    mask = ink.point([255 if v < level else 0 for v in range(256)])
    marked = mask.histogram()[255]
    if marked > .5*region_pixels:
        raise TraceError("More than half of the region is dark. Choose an area that is only paper.")
    if threshold/100*paper < 4*spread:
        warnings.append("The threshold is close to the paper's own shading. Expect false marks.")

    data = mask.tobytes()
    parts = components(data, width, height)
    kept, specks, cut = [], 0, 0
    border = ImageChops.subtract(chosen, chosen.filter(ImageFilter.MinFilter(5)))
    # MinFilter repeats the outermost pixels, so mark the crop frame itself as well.
    ImageDraw.Draw(border).rectangle((0, 0, width-1, height-1), outline=255, width=2)
    edge = border.tobytes()
    for part in parts:
        a, b, c, d = extent(part)
        if max(c-a, d-b) < smallest_mm*PX_PER_MM-.5:
            specks += 1
            continue
        kept.append(part)
        cut += any(edge.find(255, y*width+u, y*width+v) >= 0 for y, u, v in part)
    if not kept:
        raise TraceError(f"Only specks smaller than {smallest_mm:g} mm were found.")
    if cut:
        warnings.append(f"{cut} mark{'s' if cut > 1 else ''} touch the edge of the region and may be cut off. "
                        "Leave clear paper all round.")

    raw = []
    if mode == "outline":
        clean = bytearray(width*height)
        for part in kept:
            for y, a, b in part:
                clean[y*width+a:y*width+b] = b"\xff"*(b-a)
        near = Image.frombytes("L", ink.size, bytes(clean)).filter(ImageFilter.MaxFilter(3))
        shapes = contours(Image.composite(ink, Image.new("L", ink.size, 255), near), level)
        for shape in shapes:
            if abs(area(shape)) >= (smallest_mm*PX_PER_MM)**2*.25 or area(shape) > 0:
                raw.append((shape, True))
    else:
        w = width+2
        on = bytearray(w*(height+2))
        for part in kept:
            for y, a, b in part:
                on[(y+1)*w+a+1:(y+1)*w+b+1] = b"\x01"*(b-a)
        # Pinholes inside a stroke would otherwise become tiny loops.
        flipped = bytes(on).translate(bytes([1, 0])+bytes(254))
        for part in components(flipped, w, height+2, diagonal=False):
            if sum(b-a for _, a, b in part) < 5:
                for y, a, b in part:
                    on[y*w+a:y*w+b] = b"\x01"*(b-a)
        dark = Image.new("L", (w, height+2), 0)
        dark.paste(ink.point([max(0, paper-v) for v in range(256)]), (1, 1))
        strokes = _Strokes(on, w)
        widest = max((strokes.far[i] for i in strokes.pixels), default=0)/3*2/PX_PER_MM
        if widest > 4:
            warnings.append(f"A mark is about {widest:.0f} mm wide. Use outline mode for filled shapes.")
        found = strokes.paths(_centre(dark.tobytes(), w, height+2, .7*threshold/100*paper))
        raw = [([(x-1, y-1) for x, y in p], closed) for p, closed in found if len(p) > 1]
        for i in strokes.dots:
            # A dot has no direction, so it becomes a circle of about its own size.
            x, y = strokes.xy(i)
            r = max(1., strokes.far[i]/3)
            raw.append(([(x-1+r*math.cos(k*math.pi/8), y-1+r*math.sin(k*math.pi/8)) for k in range(16)], True))
    if len(raw) > MAX_PATHS:
        raise TraceError("Too many separate marks. Choose a smaller region or raise the threshold.")

    where = beam_map.photo_to_bed if beam_map is not None else lambda x, y, _: (x, y)
    back = beam_map.bed_to_photo if beam_map is not None else where
    calibrated = bool(getattr(beam_map, "calibrated", False))
    if not calibrated:
        warnings.append("The camera has not been matched to the beam. Size and position come from the "
                        "camera alone. Check them with a ruler or a test mark.")
    raw = [([where((x+box[0]+.5)/4, (y+box[1]+.5)/4, thickness) for x, y in p], closed) for p, closed in raw]
    if calibrated and not all(beam_map.covers(x, y, thickness) for p, _ in raw for x, y in (p[0], p[len(p)//2])):
        warnings.append("Part of the drawing is outside the area or thickness matched to the beam.")
    if mode == "centerline":
        raw = join(raw, join_mm)
    paths, deviation = [], 0.
    for p, closed in raw:
        clean, moved = tidy(p, closed, smooth_mm)
        if len(clean) > (2 if closed else 1):
            paths.append((clean, closed))
            deviation = max(deviation, moved)
    if not paths:
        raise TraceError("No usable lines were found.")
    if sum(len(p) for p, _ in paths) > MAX_POINTS:
        raise TraceError("The tracing is too detailed. Choose a smaller region or more smoothing.")
    outside = [1 for p, _ in paths for x, y in p if not (0 <= x <= VIEW_MM[0] and 0 <= y <= VIEW_MM[1])]
    if outside:
        raise TraceError("Part of the drawing falls outside the bed after camera matching.")
    paths = order(paths)
    left, top, right, bottom = bounds([q for p, _ in paths for q in p])
    length = sum(math.dist(a, b) for p, closed in paths for a, b in zip(p, p[1:]+(p[:1] if closed else [])))
    return {
        "paths": [{"points": [[round(x, 3), round(y, 3)] for x, y in p], "closed": closed} for p, closed in paths],
        "overlay": [{"points": [[round(v, 3) for v in back(x, y, thickness)] for x, y in p], "closed": closed}
                    for p, closed in paths],
        "bounds": [round(v, 3) for v in (left, top, right, bottom)],
        "size_mm": [round(right-left, 2), round(bottom-top, 2)], "length_mm": round(length, 1),
        "mode": mode, "threshold": threshold, "specks_removed": specks,
        "smooth_mm": smooth_mm, "deviation_mm": round(deviation, 3),
        "limits": {**LIMITS[mode], "basis": LIMITS["basis"]},
        "calibrated": calibrated, "thickness": thickness, "warnings": warnings,
    }


# ---------------------------------------------------------------- drafts and saving

def private_folder(folder):
    """Create or check a folder that only this user can open. On Windows the user's profile folder
    keeps others out."""
    folder = Path(folder)
    try:
        info = make_folder(folder).lstat()
    except OSError as exc:
        raise TraceError("The folder could not be opened.") from exc
    if not stat.S_ISDIR(info.st_mode) or os.name != "nt" and (
            info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077):
        raise TraceError("The folder must belong to you, with no access for others.")
    return folder


class Drafts:
    """A few unconfirmed results in memory. Confirming names exactly what was shown."""

    def __init__(self, limit=8):
        self._items, self._limit, self._lock = OrderedDict(), limit, threading.Lock()

    def add(self, digest, value):
        key = secrets.token_hex(8)
        with self._lock:
            self._items[key] = {"digest": digest, "value": value, "confirmed": False}
            while len(self._items) > self._limit:
                self._items.popitem(last=False)
        return key

    def _get(self, key):
        item = self._items.get(key) if isinstance(key, str) else None
        if item is None:
            raise TraceError("That preview has expired. Detect again.")
        return item

    def confirm(self, key, digest):
        with self._lock:
            item = self._get(key)
            if digest != item["digest"]:
                raise TraceError("The preview has changed. Look at it again before confirming.")
            item["confirmed"] = True
            return item["value"]

    def peek(self, key):
        with self._lock:
            return self._get(key)["value"]

    def confirmed(self, key):
        with self._lock:
            item = self._get(key)
            if not item["confirmed"]:
                raise TraceError("Confirm the preview first.")
            return item["value"]

    def discard(self, key):
        with self._lock:
            self._items.pop(key, None)


def reply(method):
    """Dashboard calls answer {"ok": True, ...} or {"ok": False, "reason": ...}."""
    @functools.wraps(method)
    def call(*args, **kwargs):
        try:
            return {"ok": True, **method(*args, **kwargs)}
        except TraceError as exc:
            return {"ok": False, "reason": str(exc)}
    return call


class TraceDesk:
    """Detect, preview, confirm, export. Every reply can be sent as JSON."""

    OPTIONS = frozenset(("region", "mode", "threshold", "smallest_mm", "join_mm", "smooth_mm", "thickness"))

    def __init__(self):
        self._drafts = Drafts()

    @reply
    def detect(self, photo, options, beam_map=None):
        """Preview only. Draw "overlay" on the photo, in photo mm."""
        if not isinstance(options, dict) or "region" not in options or options.keys()-self.OPTIONS:
            raise TraceError("Choose a region, and only the listed tracing options.")
        result = trace(photo, beam_map=beam_map, **options)
        text = svg([(p["points"], p["closed"]) for p in result["paths"]])
        digest = sha256(text.encode()).hexdigest()
        key = self._drafts.add(digest, {"svg": text, "digest": digest, "bounds": result["bounds"]})
        return {"id": key, "digest": digest, "confirmed": False, **result}

    @reply
    def confirm(self, draft_id, digest):
        """Accept exactly the preview that was shown."""
        self._drafts.confirm(draft_id, digest)
        return {"id": draft_id, "confirmed": True}

    @reply
    def export(self, draft_id):
        """SVG text and the keyword arguments for LightBurnClient.upload_svg. Sends nothing."""
        return self._export(draft_id)

    def _export(self, draft_id):
        item = self._drafts.confirmed(draft_id)
        left, top, right, bottom = item["bounds"]
        name = f'trace-{item["digest"][:12]}.svg'
        return {"filename": name, "svg": item["svg"], "bounds": item["bounds"],
                # The centre, because LightBurn 2.2 mirrors corner anchors on this device
                # (analysis/live/placement.md).
                "upload": {"filename": name, "position_x": round((left+right)/2, 4),
                           "position_y": round((top+bottom)/2, 4),
                           "coordinates": "workspace", "origin": "center", "group_shapes": True}}

    @reply
    def save(self, draft_id, folder):
        """Write the confirmed SVG into a private folder and return its path."""
        item = self._export(draft_id)
        path = private_folder(folder)/item["filename"]
        try:
            write_private(path, item["svg"].encode())
        except OSError as exc:
            raise TraceError("The SVG could not be saved.") from exc
        return {"path": str(path)}
