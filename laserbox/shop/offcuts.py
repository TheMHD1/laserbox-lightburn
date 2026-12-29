"""Outline a sheet in the bed photo, keep a shelf of offcuts, and find one that fits.

    desk = OffcutDesk(Shelf(folder))
    draft = desk.detect(photo, thickness=3, beam_map=beam)      # or desk.manual({...})
    desk.confirm(draft["id"], draft["digest"], piece=0)
    desk.save(draft["id"], {"material": "White acrylic"})
    desk.fit({"paths": [...]}, margin=3, material="White acrylic", thickness=3)

Every outline has straight sides, millimetres, a top left origin and Y down. A saved piece
is measured from the top left of its own bounding box. A detected one is in bed millimetres.

Placement follows laserbox/connect/web/offcuts.js: the margin is strict and touching counts
as a clash. This version also uses the true outline of the artwork, holes and rotation, and
the margin is a true distance, where the helper pads the bounding box.

Needs Pillow only. Nothing here contacts LightBurn or the Laserbox, or starts anything.
"""
from __future__ import annotations

from base64 import b64encode
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import json
import math
import os
from pathlib import Path
import threading
import time

from ..paths import file_lock
from .trace import (Drafts, SIZE, TraceError, area, bounds, components, contours, extent, inside,
                    load_photo, number, polygon, private_folder, reply, simplify, tidy, to_segment,
                    write_private)

MAX_PIECES = 300
MAX_HOLES = 120
MAX_STORE = 16*1024*1024
MAX_THUMBNAIL = 12*1024
STATUSES = ("shelf", "used", "deleted")
SMALLEST_PIECE = 100      # mm2


class OffcutError(TraceError):
    """The photo, outline or request cannot be used. The message says why."""


# ---------------------------------------------------------------- outlines

def _crosses(a, b, c, d):
    def side(p, q, r):
        return (q[0]-p[0])*(r[1]-p[1])-(q[1]-p[1])*(r[0]-p[0])
    s, t, u, v = side(a, b, c), side(a, b, d), side(c, d, a), side(c, d, b)
    if (s > 0) != (t > 0) and (u > 0) != (v > 0) and s and t and u and v:
        return True
    return any(to_segment(p, *q)[0] < 1e-9 for p, q in ((c, (a, b)), (d, (a, b)), (a, (c, d)), (b, (c, d))))


def simple_polygon(points, name):
    """polygon(), and refuse outlines that cross or touch themselves."""
    points = polygon(points, name)
    n = len(points)
    if any(math.dist(a, b) < 1e-6 for a, b in zip(points, points[1:]+points[:1])):
        raise OffcutError(f"{name}: remove repeated corners. It closes by itself.")
    edges = list(zip(points, points[1:]+points[:1]))
    boxes = [bounds(e) for e in edges]
    for i in range(n):
        for j in range(i+2, n):
            if i == 0 and j == n-1:
                continue
            p, q = boxes[i], boxes[j]
            if p[2] < q[0] or q[2] < p[0] or p[3] < q[1] or q[3] < p[1]:
                continue
            if _crosses(*edges[i], *edges[j]):
                raise OffcutError(f"{name} crosses or touches itself. Redraw it.")
    return points


def _spans(points, cell, rows, top):
    """Even-odd filled x-intervals of a polygon on each row centre."""
    crossings = [[] for _ in range(rows)]
    ax, ay = points[-1]
    for bx, by in points:
        if ay != by:
            low, high = min(ay, by), max(ay, by)
            for j in range(max(0, math.ceil((low-top)/cell-.5)), min(rows, math.ceil((high-top)/cell-.5))):
                y = top+(j+.5)*cell
                crossings[j].append(ax+(y-ay)*(bx-ax)/(by-ay))
        ax, ay = bx, by
    return [list(zip(c[::2], c[1::2])) for c in map(sorted, crossings)]


def _bits(first, last):
    return ((1 << last-first+1)-1) << first if last >= first else 0


def _filled(points, cell, columns, rows, left=0., top=0.):
    """Cells whose centre is inside, one integer per row, column 0 in the lowest bit."""
    out = []
    for spans in _spans(points, cell, rows, top):
        row = 0
        for a, b in spans:
            row |= _bits(max(0, math.ceil((a-left)/cell-.5)), min(columns-1, math.ceil((b-left)/cell-.5)-1))
        out.append(row)
    return out


def _touched(edges, cell, columns, rows, left=0., top=0.):
    """Every cell an edge passes through or touches."""
    out = [0]*rows
    slack = 1e-9
    for (ax, ay), (bx, by) in edges:
        ax, ay, bx, by = (ax-left)/cell, (ay-top)/cell, (bx-left)/cell, (by-top)/cell
        if ay > by:
            ax, ay, bx, by = bx, by, ax, ay
        for j in range(max(0, math.floor(ay-slack)), min(rows-1, math.floor(by+slack))+1):
            if by-ay > slack:
                u = ax+(bx-ax)*max(0, min(1, (j-ay)/(by-ay)))
                v = ax+(bx-ax)*max(0, min(1, (j+1-ay)/(by-ay)))
            else:
                u, v = ax, bx
            out[j] |= _bits(max(0, math.floor(min(u, v)-slack)), min(columns-1, math.floor(max(u, v)+slack)))
    return out


def _edges(points, closed=True):
    return list(zip(points, points[1:]+points[:1] if closed else points[1:]))


def usable_area(outline, holes, cell=.5):
    """Area in mm2 without holes. Holes may overlap each other or the outline."""
    left, top, right, bottom = bounds(outline)
    columns, rows = math.ceil((right-left)/cell), math.ceil((bottom-top)/cell)
    sheet = _filled(outline, cell, columns, rows, left, top)
    for hole in holes:
        for j, row in enumerate(_filled(hole, cell, columns, rows, left, top)):
            sheet[j] &= ~row
    return sum(row.bit_count() for row in sheet)*cell*cell


# ---------------------------------------------------------------- finding a sheet in the photo

def _side_wall(point, height):
    """How wide the cut wall of a sheet can look here, in mm. Stock camera model, not measured."""
    r = math.dist(point, (245, 145))
    s = math.hypot(r, 170)
    return height*1.175*2400*170*r/(s*(60+s)**2)*.24


def _two_levels(histogram):
    """Otsu split. Mean of the dark part, mean of the bright part, share of pixels in between."""
    total, weighted = sum(histogram), sum(v*n for v, n in enumerate(histogram))
    best, seen, dark = (-1, 0, 0), 0, 0
    for v, n in enumerate(histogram):
        seen, dark = seen+n, dark+v*n
        if 0 < seen < total:
            a, b = dark/seen, (weighted-dark)/(total-seen)
            best = max(best, (seen*(total-seen)*(a-b)**2, a, b))
    _, low, high = best
    third = (high-low)/3
    between = sum(histogram[int(low+third):int(high-third)])/total if total else 0
    return low, high, between


def _outline(shape, name):
    """Straight-sided version of a dense contour in mm, with the largest movement."""
    for tolerance in (.3, .5, .8):
        points, moved = tidy(shape, True, tolerance, sigma=1.5)
        if len(points) <= 300:
            return points, moved
    raise OffcutError(f"{name} is too ragged to outline. Mark the corners by hand.")


def detect_sheet(photo, *, thickness=0.0, beam_map=None):
    """Outlines of light sheets on the dark honeycomb, largest first. Raises when unsure."""
    from PIL import Image, ImageChops, ImageDraw, ImageFilter
    thickness = number(thickness, 0, 21, "Thickness")
    photo = load_photo(photo)
    red, green, blue = photo.split()
    light = ImageChops.lighter(red, ImageChops.lighter(green, blue))
    # Wipe out bright wires and glints narrower than 1.25 mm, keep dark cuts.
    for size in (3, 3):
        light = light.filter(ImageFilter.MinFilter(size))
    for size in (3, 3):
        light = light.filter(ImageFilter.MaxFilter(size))
    low, high, between = _two_levels(light.histogram())
    by_hand = " Mark the corners by hand."
    if high-low < 50 or high < 80:
        raise OffcutError("No sheet clearly lighter than the bed was found. Clear, black and very dark "
                          "sheets are not visible enough."+by_hand)
    if low > 70:
        raise OffcutError("No dark honeycomb is visible, so the sheet has no edge to follow."+by_hand)
    if between > .12:
        raise OffcutError("The sheet and the bed blend into each other in this photo."+by_hand)
    level = math.floor(255-(low+high)/2)+.5
    found = contours(ImageChops.invert(light), level)
    solids = [s for s in found if area(s) >= SMALLEST_PIECE*16]
    # Dust under 1 mm across is ignored.
    gaps = [s for s in found if area(s) < 0 and max(bounds(s)[2]-bounds(s)[0], bounds(s)[3]-bounds(s)[1]) >= 4]
    if not solids:
        raise OffcutError("Only small bright spots were found."+by_hand)
    if len(solids) > 40 or len(gaps) > 6*MAX_HOLES:
        raise OffcutError("This looks like bare honeycomb or a patterned sheet."+by_hand)
    solids.sort(key=area, reverse=True)
    boxes = [bounds(s) for s in solids]

    def within(shape, n):
        x, y = shape[0]
        b = boxes[n]
        return b[0] <= x <= b[2] and b[1] <= y <= b[3] and inside(solids[n], x, y)

    owned = [[] for _ in solids]
    for gap in gaps:
        owners = [n for n in range(len(solids)) if within(gap, n)]
        if owners:
            owned[owners[-1]].append(gap)         # sorted, so the last one is the smallest
    # A thin closed line leaves an island. The island is part of the same sheet.
    islands, kinds = set(), {}
    for n, holes in enumerate(owned):
        for k, hole in enumerate(holes):
            size = -area(hole)
            covered = 0
            for m in range(len(solids)):
                if m != n and inside(hole, *solids[m][0]) and not any(
                        inside(o, *solids[m][0]) and o is not hole and -area(o) < size for o in holes):
                    covered += area(solids[m])
                    if area(solids[m]) > .6*size:
                        islands.add(m)
            around = sum(math.dist(a, b) for a, b in _edges(hole))
            thin = 2*(size-covered)/around < 4 or covered > .6*size
            kinds[n, k] = "mark" if thin else "opening"

    where = beam_map.photo_to_bed if beam_map is not None else lambda x, y, _: (x, y)
    back = beam_map.bed_to_photo if beam_map is not None else where
    calibrated = bool(getattr(beam_map, "calibrated", False))
    to_mm = lambda x, y: (max(0, min(490, (x+.5)/4)), max(0, min(290, (y+.5)/4)))
    to_bed = lambda p: tuple(max(0., min(limit, v)) for v, limit in zip(where(*p, thickness), (490, 290)))
    grey = light.load()

    def edge_check(shape):
        """Share of the edge with weak contrast, and the widest side wall it may include."""
        weak = checked = 0
        wall = 0.
        n = len(shape)
        for i in range(0, n, 8):
            x, y = shape[i]
            a, b = shape[i-3], shape[(i+3) % n]
            dx, dy = b[0]-a[0], b[1]-a[1]
            size = math.hypot(dx, dy)
            if size == 0:
                continue
            nx, ny = dy/size, -dx/size            # out of the material
            u, v = x+5*nx, y+5*ny
            p, q = x-5*nx, y-5*ny
            if not all(0 <= s < SIZE[0] and 0 <= t < SIZE[1] for s, t in ((u, v), (p, q))):
                continue
            checked += 1
            weak += grey[int(p), int(q)]-grey[int(u), int(v)] < .4*(high-low)
            if nx*(980-x)+ny*(580-y) > 0:
                wall = max(wall, _side_wall(to_mm(x, y), thickness))
        return weak, checked, wall

    pieces, weakest = [], 0.
    for n, shape in enumerate(solids):
        if n in islands or len(pieces) == 12:
            continue
        weak, checked, wall = edge_check(shape)
        holes = owned[n]
        for k, hole in enumerate(holes):
            if kinds[n, k] == "opening":
                w, c, side = edge_check(hole)
                weak, checked, wall = weak+w, checked+c, max(wall, side)
        share = weak/checked if checked else 1.
        if share > .15:
            weakest = max(weakest, share)
            continue
        dense = [to_mm(*p) for p in shape]
        left, top, right, bottom = bounds(dense)
        touches = [name for name, hit in (("left", left < .2), ("top", top < .2),
                                          ("right", right > 489.8), ("bottom", bottom > 289.8)) if hit]
        outline, moved = _outline([to_bed(p) for p in dense], "The sheet")
        entries = []
        for k, hole in enumerate(holes):
            points, shift = _outline([to_bed(to_mm(*p)) for p in hole], "A hole")
            moved = max(moved, shift)
            entries.append({"points": points, "kind": kinds[n, k]})
        pieces.append({"shape": shape, "gaps": holes, "outline": outline, "holes": entries, "touches": touches, "weak": share,
                       "edge_error_mm": math.ceil(10*(.3+moved+wall))/10})
    if not pieces:
        raise OffcutError(f"The edge is unclear along {weakest:.0%} of the sheet."+by_hand)

    # Pale lines: possibly a part that was cut out and is still lying in the sheet.
    plain = photo.convert("L")
    ripple = ImageChops.difference(plain.filter(ImageFilter.GaussianBlur(.7)), plain.filter(ImageFilter.GaussianBlur(3)))
    ripple = ripple.point([255 if v >= 5 else 0 for v in range(256)])
    for piece in pieces:
        clear = Image.new("L", SIZE, 0)
        draw = ImageDraw.Draw(clear)
        draw.polygon([tuple(p) for p in piece["shape"]], fill=255)
        draw.line([tuple(p) for p in [*piece["shape"], piece["shape"][0]]], fill=0, width=24)
        for hole in piece["gaps"]:
            draw.polygon([tuple(p) for p in hole], fill=0)
            draw.line([tuple(p) for p in [*hole, hole[0]]], fill=0, width=20)
        seen = ImageChops.darker(ripple, clear).filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.MaxFilter(3))
        faint = []
        for part in components(seen.tobytes(), *SIZE):
            x0, y0, x1, y1 = extent(part)
            if max(x1-x0, y1-y0) >= 44:
                faint.append([x0, y0, x1, y1])
        # Sides of one shape rarely join up, so merge boxes that touch.
        merging = True
        while merging:
            merging = False
            for i, a in enumerate(faint):
                for b in faint[i+1:]:
                    if a[0] <= b[2]+12 and b[0] <= a[2]+12 and a[1] <= b[3]+12 and b[1] <= a[3]+12:
                        a[:] = min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])
                        faint.remove(b)
                        merging = True
                        break
                if merging:
                    break
        for x0, y0, x1, y1 in faint:
            box = [to_bed(to_mm(x, y)) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
            piece["holes"].append({"points": box, "kind": "faint"})
    warnings = _matching_notes(beam_map, [p["outline"] for p in pieces], thickness)
    result = []
    for n, piece in enumerate(pieces):
        if len(piece["holes"]) > MAX_HOLES:
            raise OffcutError("The sheet has too many holes or marks."+by_hand)
        entry = _described(piece["outline"], piece["holes"])
        entry.update(index=n, touches=piece["touches"], edge_error_mm=piece["edge_error_mm"])
        entry["overlay"] = {
            "outline": [[round(v, 2) for v in back(*p, thickness)] for p in piece["outline"]],
            "holes": [{"kind": h["kind"], "points": [[round(v, 2) for v in back(*p, thickness)] for p in h["points"]]}
                      for h in piece["holes"]]}
        notes = []
        if piece["touches"]:
            notes.append("The sheet runs out of view at the "+" and ".join(piece["touches"])
                         + ". Only the visible part is outlined.")
        if any(h["kind"] == "faint" for h in piece["holes"]):
            notes.append("Pale lines were found. A cut part may still be lying in the sheet. "
                         "Those areas are left out unless you allow them.")
        if any(h["kind"] == "mark" for h in piece["holes"]):
            notes.append("Dark lines or marks are left out. The photo cannot tell an engraving from a cut.")
        if piece["weak"] > .03:
            notes.append(f"The edge is unclear along {piece['weak']:.0%} of its length.")
        entry["warnings"] = notes
        result.append(entry)
    return {"pieces": result, "thickness": thickness, "calibrated": calibrated, "warnings": warnings}


def _matching_notes(beam_map, outlines, thickness):
    if not getattr(beam_map, "calibrated", False):
        return ["The camera has not been matched to the beam. Check sizes with a ruler."]
    if not all(beam_map.covers(x, y, thickness) for points in outlines for x, y in points):
        return ["Part of the outline is outside the area or thickness matched to the beam."]
    return []


def _described(outline, holes):
    left, top, right, bottom = bounds(outline)
    return {"outline": [[round(x, 3), round(y, 3)] for x, y in outline],
            "holes": [{"kind": h["kind"], "points": [[round(x, 3), round(y, 3)] for x, y in h["points"]]} for h in holes],
            "size_mm": [round(right-left, 1), round(bottom-top, 1)],
            "area_mm2": round(usable_area(outline, [h["points"] for h in holes]), 1)}


# ---------------------------------------------------------------- artwork

def artwork_from_segments(segments, join=.05):
    """Paths from preview["segments"], [x, y, u, v, power]. Only marked moves count."""
    paths, last = [], None
    for x, y, u, v, power in segments:
        if not all(math.isfinite(q) for q in (x, y, u, v, power)):
            raise OffcutError("The artwork has an invalid position.")
        if not power:
            last = None
            continue
        if last is None or math.dist(last, (x, y)) > 1e-6:
            paths.append([(x, y)])
        paths[-1].append((u, v))
        last = u, v
    if not paths:
        raise OffcutError("There is nothing marked in this artwork.")
    return {"paths": [{"points": p, "closed": len(p) > 3 and math.dist(p[0], p[-1]) <= join} for p in paths]}


def _hull(points):
    points = sorted(set(points))
    if len(points) < 3:
        return points
    def half(items):
        out = []
        for p in items:
            while len(out) > 1 and ((out[-1][0]-out[-2][0])*(p[1]-out[-2][1])
                                    <= (out[-1][1]-out[-2][1])*(p[0]-out[-2][0])):
                out.pop()
            out.append(p)
        return out[:-1]
    return half(points)+half(points[::-1])


class _Artwork:
    """Artwork centred on its bounding box. Closed shapes count as solid."""

    def __init__(self, data):
        self.extra, self.simplified = 0., None
        if isinstance(data, dict) and data.keys() == {"width", "height"}:
            w, h = number(data["width"], .1, 490, "Width")/2, number(data["height"], .1, 490, "Height")/2
            paths = [([(-w, -h), (w, -h), (w, h), (-w, h)], True)]
        elif isinstance(data, dict) and isinstance(data.get("paths"), (list, tuple)) and data["paths"]:
            paths = []
            for p in data["paths"]:
                try:
                    points = [(float(x), float(y)) for x, y in p["points"]]
                    closed = p["closed"]
                except (KeyError, TypeError, ValueError):
                    raise OffcutError("Artwork paths need points and closed.") from None
                if not all(math.isfinite(v) and abs(v) < 1e5 for q in points for v in q) or type(closed) is not bool:
                    raise OffcutError("The artwork has an invalid position.")
                if len(points) > 1:
                    paths.append((points, closed and len(points) > 2))
            if not paths:
                raise OffcutError("The artwork has no lines.")
        else:
            raise OffcutError("Give the artwork as paths, or as a width and height.")
        if sum(len(p) for p, _ in paths) > 1200:
            # Allow for the simplification in the margin.
            self.extra, self.simplified = .1, "simplified by up to 0.1 mm"
            paths = [([p[i] for i in simplify(p, .1, closed)], closed) for p, closed in paths]
            if sum(len(p) for p, _ in paths) > 4000:
                self.extra, self.simplified = 0., "surrounding shape only"
                paths = [(_hull([q for p, _ in paths for q in p]), True)]
        left, top, right, bottom = bounds([q for p, _ in paths for q in p])
        self.size = right-left, bottom-top
        cx, cy = (left+right)/2, (top+bottom)/2
        self.paths = [([(x-cx, y-cy) for x, y in p], closed) for p, closed in paths]

    def turned(self, degrees):
        """Rotated clockwise on screen, then centred on the new bounding box."""
        a = math.radians(degrees % 360)
        c, s = math.cos(a), math.sin(a)
        if degrees % 90 == 0:
            c, s = round(c), round(s)
        paths = [([(x*c-y*s, x*s+y*c) for x, y in p], closed) for p, closed in self.paths]
        left, top, right, bottom = bounds([q for p, _ in paths for q in p])
        dx, dy = (left+right)/2, (top+bottom)/2
        return [([(x-dx, y-dy) for x, y in p], closed) for p, closed in paths], (right-left, bottom-top)


# ---------------------------------------------------------------- placement

def _erode_run(row, low, high):
    """Columns p for which bits p+low to p+high are all set."""
    length, span = high-low+1, 1
    while span*2 <= length and row:
        row &= row >> span
        span *= 2
    if length > span:
        row &= row >> length-span
    return row >> low if low >= 0 else row << -low


class _Sheet:
    def __init__(self, outline, holes):
        self.outline, self.holes = [tuple(p) for p in outline], [[tuple(p) for p in h] for h in holes]
        self.box = bounds(self.outline)
        self.edges = [e for shape in (self.outline, *self.holes) for e in _edges(shape)]
        self.edge_boxes = [bounds(e) for e in self.edges]
        self._free = {}

    def free(self, cell):
        """Cells that lie completely on usable material."""
        if cell not in self._free:
            left, top, right, bottom = self.box
            columns, rows = math.ceil((right-left)/cell)+1, math.ceil((bottom-top)/cell)+1
            grid = columns, rows, left, top
            free = _filled(self.outline, cell, *grid)
            for hole in self.holes:
                free = [f & ~h for f, h in zip(free, _filled(hole, cell, *grid))]
            free = [f & ~t for f, t in zip(free, _touched(self.edges, cell, *grid))]
            self._free[cell] = free
        return self._free[cell]

    def with_margin(self, cell, margin):
        """Free cells at least the margin away from every edge."""
        free, rows = self.free(cell), len(self.free(cell))
        reach = math.ceil(margin/cell)+1
        result = [-1]*rows
        for dy in range(-reach, reach+1):
            gap = max(0, abs(dy)-1)*cell
            if gap >= margin:
                continue
            # Cells this far apart sideways can still be closer than the margin.
            side = math.ceil(math.sqrt(margin**2-gap**2)/cell-1e-9)
            for y in range(rows):
                if result[y]:
                    result[y] &= _erode_run(free[y+dy], -side, side) if 0 <= y+dy < rows else 0
        return result if margin else free

    def positions(self, shape, cell, margin):
        """Columns, per row, where the shape's top left may go. Always safe, may miss tight fits."""
        free = self.with_margin(cell, margin)
        rows = len(free)
        return [self._row(free, shape, y) if y+len(shape) <= rows else 0 for y in range(rows)]

    @staticmethod
    def _row(free, shape, y):
        result = -1
        for dy, low, high in shape.runs:
            result &= _erode_run(free[y+dy], low, high)
            if not result:
                return 0
        return result

    def clearance(self, paths, x, y):
        """Smallest distance from the artwork to an edge, or None if any of it is off the sheet."""
        moved = [([(u+x, v+y) for u, v in p], closed) for p, closed in paths]
        for p, closed in moved:
            if not inside(self.outline, *p[0]) or any(inside(h, *p[0]) for h in self.holes):
                return None
            if closed:
                box = bounds(p)
                for h in (self.outline, *self.holes):
                    if box[0] <= h[0][0] <= box[2] and box[1] <= h[0][1] <= box[3] and inside(p, *h[0]):
                        return None
        art = [e for p, closed in moved for e in _edges(p, closed)]
        order = sorted(range(len(art)), key=lambda i: min(art[i][0][0], art[i][1][0]))
        art = [(art[i], bounds(art[i])) for i in order]
        best = 1e9
        for (c, d), (l, t, r, b) in zip(self.edges, self.edge_boxes):
            for (p, q), (m, n, o, k) in art:
                if m-r >= best:
                    break
                if l-o >= best or n-b >= best or t-k >= best:
                    continue
                if m <= r and o >= l and n <= b and k >= t and _crosses(p, q, c, d):
                    return None
                best = min(best, to_segment(p, c, d)[0], to_segment(q, c, d)[0],
                           to_segment(c, p, q)[0], to_segment(d, p, q)[0])
        return best


class _Cells:
    """Artwork as cells, with its top left corner at the origin."""

    def __init__(self, paths, size, cell):
        columns, rows = math.floor(size[0]/cell+1e-9)+1, math.floor(size[1]/cell+1e-9)+1
        left, top = -size[0]/2, -size[1]/2
        marked = _touched([e for p, closed in paths for e in _edges(p, closed)], cell, columns, rows, left, top)
        for p, closed in paths:
            if closed:
                marked = [m | f for m, f in zip(marked, _filled(p, cell, columns, rows, left, top))]
        self.rows, self.runs = rows, []
        for dy, row in enumerate(marked):
            at = 0
            while row:
                skip = (row & -row).bit_length()-1
                row >>= skip
                at += skip
                length = (~row & row+1).bit_length()-1
                self.runs.append((dy, at, at+length-1))
                row >>= length
                at += length
        # Long runs rule out most rows at once.
        self.runs.sort(key=lambda r: r[1]-r[2])

    def __len__(self):
        return self.rows


def _middle(rows):
    """One allowed cell, central among the rows and then within the widest stretch."""
    allowed = [y for y, row in enumerate(rows) if row > 0]
    y = allowed[len(allowed)//2]
    row, at, best = rows[y], 0, (0, 0)
    while row:
        skip = (row & -row).bit_length()-1
        row >>= skip
        at += skip
        length = (~row & row+1).bit_length()-1
        best = max(best, (length, at))
        row >>= length
        at += length
    return best[1]+(best[0]-1)//2, y


def _corner(rows):
    y = next(y for y, row in enumerate(rows) if row > 0)
    return (rows[y] & -rows[y]).bit_length()-1, y


def place(outline, holes, artwork, margin, *, rotate="any", prefer="room", deadline=None):
    """Find a position inside an outline with holes, or None.

    margin   Strict minimum distance in mm to every edge and hole.
    rotate   "none", "quarter" for 90 degree turns, or "any" to try 15 degree steps as well.
    prefer   "room" for the most space all round, "corner" to keep the rest in one piece.

    A returned position has been checked with exact distances. The search uses 0.5 mm cells,
    so None is not proof: a fit with only a millimetre or two to spare can be missed.
    """
    art = artwork if isinstance(artwork, _Artwork) else _Artwork(artwork)
    margin = number(margin, 0, 100, "Margin")
    if rotate not in ("none", "quarter", "any") or prefer not in ("room", "corner"):
        raise OffcutError("Unknown rotation or placement choice.")
    sheet = _Sheet(outline, holes)
    need = margin+art.extra
    angles = [0]
    if rotate != "none":
        angles += [90, 180, 270]
    if rotate == "any":
        angles += [a for a in range(15, 360, 15) if a % 90]
    width, height = sheet.box[2]-sheet.box[0], sheet.box[3]-sheet.box[1]
    choices = []
    for angle in angles:
        paths, size = art.turned(angle)
        if size[0]+2*need < width and size[1]+2*need < height:
            choices.append((angle, paths, size))
    late = lambda: deadline is not None and time.monotonic() > deadline
    def answer(angle, paths, size, x, y, clear):
        return {"center": [round(x, 3), round(y, 3)], "rotation_deg": angle, "margin": margin,
                "bounds": [round(v, 3) for v in (x-size[0]/2, y-size[1]/2, x+size[0]/2, y+size[1]/2)],
                "clearance_mm": round(clear-art.extra, 2), "artwork": art.simplified or "true outline"}
    for cell in (1., .5):
        for angle, paths, size in choices:
            if late():
                return None
            shape = _Cells(paths, size, cell)
            rows = sheet.positions(shape, cell, need)
            if not any(rows):
                continue
            if prefer == "room":
                # Ask for more and more space until nothing is left.
                low, high = 0., min(width-size[0], height-size[1])/2-need
                while high-low > cell/2:
                    extra = (low+high)/2
                    trial = sheet.positions(shape, cell, need+extra)
                    if any(trial):
                        rows, low = trial, extra
                    else:
                        high = extra
            column, row = (_middle if prefer == "room" else _corner)(rows)
            x = sheet.box[0]+column*cell+size[0]/2
            y = sheet.box[1]+row*cell+size[1]/2
            clear = sheet.clearance(paths, x, y)
            if clear is not None and clear > need:
                return answer(angle, paths, size, x, y, clear)
    # Tight fits fall between cells. Start from looser guesses and climb to the most space.
    for angle, paths, size in choices:
        if late():
            break
        rows = sheet.positions(_Cells(paths, size, .5), .5, max(0, need-1.5))
        if not any(rows):
            continue
        for start in (_middle, _corner):
            column, row = start(rows)
            x, y, step = sheet.box[0]+column*.5+size[0]/2, sheet.box[1]+row*.5+size[1]/2, .5
            best = sheet.clearance(paths, x, y) or -1
            while step > .02 and best <= need+.02 and not late():
                top = max((sheet.clearance(paths, x+dx*step, y+dy*step) or -1, x+dx*step, y+dy*step)
                          for dx in (-1, 0, 1) for dy in (-1, 0, 1) if dx or dy)
                if top[0] > best:
                    best, x, y = top
                else:
                    step /= 2
            if best > need:
                return answer(angle, paths, size, x, y, best)
    return None


def placed(artwork, center, rotation_deg=0):
    """The artwork's paths at one position, for drawing them on the sheet."""
    paths, _ = _Artwork(artwork).turned(rotation_deg)
    return [{"points": [[round(x+center[0], 2), round(y+center[1], 2)] for x, y in p], "closed": closed}
            for p, closed in paths]


def verify(outline, holes, artwork, margin, center, rotation_deg=0):
    """Exact check of one position. Returns the clearance in mm, or None when it does not fit."""
    art = _Artwork(artwork)
    margin = number(margin, 0, 100, "Margin")
    paths, _ = art.turned(number(rotation_deg, -360, 360, "Rotation"))
    x, y = number(center[0], -1000, 1000, "Centre X"), number(center[1], -1000, 1000, "Centre Y")
    clear = _Sheet(outline, holes).clearance(paths, x, y)
    return clear-art.extra if clear is not None and clear-art.extra > margin else None


# ---------------------------------------------------------------- the shelf

def _text(value, limit, name, required=False):
    if not isinstance(value, str) or any(ord(c) < 32 and c != "\n" for c in value):
        raise OffcutError(f"{name} must be plain text.")
    value = value.strip()
    if len(value) > limit or (required and not value):
        raise OffcutError(f"{name} must have {1 if required else 0} to {limit} characters.")
    return value


class Shelf:
    """Offcuts in one private JSON file. Nothing is removed unless purge() is confirmed."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.path = self.folder/"offcuts.json"
        self._lock = threading.Lock()

    def _load(self):
        try:
            if self.path.is_symlink():
                raise PermissionError("a link")
            fd = os.open(self.path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        except FileNotFoundError:
            return {"version": 1, "next": 1, "pieces": []}
        except OSError as exc:
            raise OffcutError("The offcut list could not be opened.") from exc
        try:
            with os.fdopen(fd, "rb") as handle:
                raw = handle.read(MAX_STORE+1)
            data = json.loads(raw) if len(raw) <= MAX_STORE else None
            pieces = data["pieces"]
            ids = [p["id"] for p in pieces]
            if (data["version"] != 1 or type(data["next"]) is not int or len(set(ids)) != len(ids)
                    or any(type(i) is not int or not 0 < i < data["next"] for i in ids)):
                raise ValueError
            for p in pieces:
                polygon(p["outline"])
                for h in p["holes"]:
                    polygon(h["points"])
                if (p["status"] not in STATUSES or type(p["material"]) is not str or type(p["changes"]) is not int
                        or type(p["area_mm2"]) not in (int, float) or type(p["thickness"]) not in (int, float)):
                    raise ValueError
        except (OSError, ValueError, KeyError, TypeError) as exc:
            # Leave the file alone. Overwriting it would lose the shelf.
            raise OffcutError("The offcut list is damaged. It has been left untouched. Move "
                              f"{self.path.name} aside to start a new one.") from exc
        return data

    @contextmanager
    def _edit(self):
        """Load, change and replace the file while no other process does."""
        with self._lock:
            private_folder(self.folder)
            lock = file_lock(self.folder/".offcuts.lock")
            try:
                lock.__enter__()
            except OSError as exc:           # also a timeout
                raise OffcutError("The offcut list could not be locked. Try again.") from exc
            try:
                data = self._load()
                yield data
                raw = json.dumps(data, separators=(",", ":"), allow_nan=False).encode()
                if len(raw) > MAX_STORE:
                    raise OffcutError("The offcut list is full. Purge deleted pieces first.")
                try:
                    write_private(self.path, raw)
                except OSError as exc:
                    raise OffcutError("The offcut list could not be saved.") from exc
            finally:
                lock.__exit__(None, None, None)

    @staticmethod
    def _find(data, piece_id):
        for p in data["pieces"]:
            if type(piece_id) is int and p["id"] == piece_id:
                return p
        raise OffcutError("That offcut is not on the list.")

    def pieces(self, statuses=("shelf",)):
        """Newest first."""
        with self._lock:
            data = self._load()
        return sorted((p for p in data["pieces"] if p["status"] in statuses), key=lambda p: -p["id"])

    def get(self, piece_id):
        with self._lock:
            return self._find(self._load(), piece_id)

    def add(self, outline, holes, *, material, thickness, note="", thumbnail=None, touches=(),
            edge_error_mm=None, calibrated=False, source="manual"):
        """Store one piece, moved so that its bounding box starts at 0, 0. Returns the record."""
        material, note = _text(material, 60, "Material", True), _text(note, 300, "Note")
        thickness = number(thickness, .1, 21, "Thickness")
        left, top, _, _ = bounds(outline)
        shift = lambda points: [(x-left, y-top) for x, y in points]
        # A hole can stick out past the outline. Keep the stored numbers in range.
        keep = lambda points: [(max(0., min(490., x)), max(0., min(290., y))) for x, y in points]
        kept = [{"kind": h["kind"], "points": keep(shift(h["points"]))} for h in holes]
        record = _described(shift(outline), [h for h in kept if abs(area(h["points"])) >= .02])
        if record["area_mm2"] < SMALLEST_PIECE:
            raise OffcutError("Less than 1 square centimetre is usable. It is not worth keeping.")
        if thumbnail is not None and len(thumbnail) > MAX_THUMBNAIL:
            thumbnail = None
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self._edit() as data:
            if len(data["pieces"]) >= MAX_PIECES:
                raise OffcutError(f"The shelf holds {MAX_PIECES} records. Purge deleted pieces first.")
            record = {"id": data["next"], "material": material, "thickness": thickness, "note": note,
                      "date": now, "changed": now, "status": "shelf", "changes": 0, **record,
                      "touches": list(touches), "edge_error_mm": edge_error_mm, "calibrated": bool(calibrated),
                      "source": source, "jobs": [],
                      "thumbnail": b64encode(thumbnail).decode() if thumbnail else None}
            data["next"] += 1
            data["pieces"].append(record)
        return record

    def _touch(self, record):
        record["changes"] += 1
        record["changed"] = datetime.now().astimezone().isoformat(timespec="seconds")

    def update(self, piece_id, *, status=None, note=None, material=None):
        """Change the flag, note or material. "deleted" only hides the piece."""
        if status is not None and status not in STATUSES:
            raise OffcutError("Status must be shelf, used or deleted.")
        with self._edit() as data:
            record = self._find(data, piece_id)
            if status is not None:
                record["status"] = status
            if note is not None:
                record["note"] = _text(note, 300, "Note")
            if material is not None:
                record["material"] = _text(material, 60, "Material", True)
            self._touch(record)
        return record

    def purge(self, piece_id, *, confirm=False):
        """Erase one record that is already marked deleted."""
        with self._edit() as data:
            record = self._find(data, piece_id)
            if confirm is not True or record["status"] != "deleted":
                raise OffcutError("Only a piece already marked deleted can be erased, with a confirmation.")
            data["pieces"].remove(record)

    def subtract(self, piece_id, changes, holes, job=""):
        """Add used areas to a piece, provided nobody changed it since the preview."""
        with self._edit() as data:
            record = self._find(data, piece_id)
            if record["changes"] != changes or record["status"] != "shelf":
                raise OffcutError("This offcut has changed since the preview. Check it again.")
            entries = record["holes"]+[{"kind": "used", "points": h} for h in holes]
            if len(entries) > MAX_HOLES:
                raise OffcutError("This piece has too many holes. Photograph it again.")
            record.update(_described(record["outline"], entries))
            record["jobs"] = [*record["jobs"][-19:], {"date": datetime.now().astimezone().isoformat(timespec="seconds"),
                                                      "note": _text(job, 120, "Job"), "holes": len(holes)}]
            self._touch(record)
        return record


def used_shapes(paths):
    """Outer closed shapes, and a surrounding shape for each open line."""
    closed = [p for p, c in paths if c]
    boxes = [bounds(p) for p in closed]
    outer = [p for i, p in enumerate(closed)
             if not any(j != i and boxes[j][0] <= p[0][0] <= boxes[j][2] and inside(q, *p[0])
                        and abs(area(q)) > abs(area(p)) for j, q in enumerate(closed))]
    for p, c in paths:
        if c or any(inside(q, *p[0]) and inside(q, *p[-1]) for q in outer):
            continue
        grown = [(x+dx, y+dy) for x, y in p for dx in (-.2, .2) for dy in (-.2, .2)]
        outer.append(_hull(grown))
    if len(outer) > 60:
        outer = [_hull([q for p in outer for q in p])]
    return outer


# ---------------------------------------------------------------- dashboard calls

def _thumbnail(photo, box):
    """Small JPEG of the piece. Box in photo mm."""
    left, top, right, bottom = box
    crop = photo.crop((max(0, int(left*4)-8), max(0, int(top*4)-8),
                       min(SIZE[0], int(right*4)+8), min(SIZE[1], int(bottom*4)+8)))
    for size, quality in ((200, 75), (160, 60), (120, 50)):
        small = crop.copy()
        small.thumbnail((size, size))
        out = BytesIO()
        small.save(out, "JPEG", quality=quality)
        if out.tell() <= MAX_THUMBNAIL:
            return out.getvalue()
    return None


class OffcutDesk:
    """Detect, preview, confirm, save, search. Every reply can be sent as JSON."""

    def __init__(self, shelf):
        self.shelf = shelf
        self._drafts = Drafts()
        self._uses = Drafts()
        self._saving = threading.Lock()

    def _draft(self, result, photo):
        digest = sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
        thumbs = [_thumbnail(photo, bounds(p["overlay"]["outline"])) if photo else None for p in result["pieces"]]
        key = self._drafts.add(digest, {**result, "thumbnails": thumbs})
        return {"id": key, "digest": digest, "confirmed": False, **result}

    @reply
    def detect(self, photo, *, thickness=0.0, beam_map=None):
        """Preview only. When the photo is unclear, "reason" says why. Offer manual() then."""
        image = load_photo(photo)
        return self._draft({**detect_sheet(image, thickness=thickness, beam_map=beam_map), "source": "photo"}, image)

    @reply
    def manual(self, drawing, *, photo=None, thickness=0.0, beam_map=None):
        """Preview of corners drawn on the photo: {"outline": [[x, y], ...], "holes": [[...], ...]}."""
        thickness = number(thickness, 0, 21, "Thickness")
        if not isinstance(drawing, dict) or "outline" not in drawing or drawing.keys()-{"outline", "holes"}:
            raise OffcutError("Mark the outline, and any holes.")
        drawn = drawing.get("holes", [])
        if not isinstance(drawn, (list, tuple)) or len(drawn) > MAX_HOLES:
            raise OffcutError(f"Mark up to {MAX_HOLES} holes.")
        shapes = [simple_polygon(drawing["outline"], "Outline")]
        shapes += [simple_polygon(h, f"Hole {n}") for n, h in enumerate(drawn, 1)]
        where = beam_map.photo_to_bed if beam_map is not None else lambda x, y, _: (x, y)
        calibrated = bool(getattr(beam_map, "calibrated", False))
        bed = [[tuple(max(0., min(limit, v)) for v, limit in zip(where(*p, thickness), (490, 290))) for p in s]
               for s in shapes]
        piece = _described(bed[0], [{"kind": "opening", "points": h} for h in bed[1:]])
        piece.update(index=0, touches=[], edge_error_mm=None, warnings=[],
                     overlay={"outline": [list(p) for p in shapes[0]],
                              "holes": [{"kind": "opening", "points": [list(p) for p in h]} for h in shapes[1:]]})
        warnings = _matching_notes(beam_map, bed[:1], thickness)
        return self._draft({"pieces": [piece], "thickness": thickness, "calibrated": calibrated,
                            "warnings": warnings, "source": "manual"}, load_photo(photo) if photo else None)

    @reply
    def confirm(self, draft_id, digest, *, piece=0, allow=()):
        """Accept the preview. "allow" lists holes to treat as solid, by number: marks or faint lines only."""
        value = self._drafts.peek(draft_id)
        if type(piece) is not int or not 0 <= piece < len(value["pieces"]):
            raise OffcutError("Choose one of the outlined pieces.")
        holes = value["pieces"][piece]["holes"]
        if not isinstance(allow, (list, tuple)) or any(
                type(n) is not int or not 0 <= n < len(holes) or holes[n]["kind"] == "opening" for n in allow):
            raise OffcutError("Only marks and faint lines can be treated as solid sheet.")
        value = self._drafts.confirm(draft_id, digest)
        kept = [h for n, h in enumerate(holes) if n not in allow]
        value["chosen"] = {**value["pieces"][piece], "holes": kept, "piece": piece}
        value["chosen"].update(_described(value["chosen"]["outline"], kept))
        return {"id": draft_id, "confirmed": True, "piece": piece, "area_mm2": value["chosen"]["area_mm2"]}

    @reply
    def save(self, draft_id, details):
        """Put the confirmed piece on the shelf: {"material", "note", "thickness"}. Saves once."""
        value = self._drafts.confirmed(draft_id)
        if not isinstance(details, dict) or details.keys()-{"material", "note", "thickness"}:
            raise OffcutError("Give the material, thickness and an optional note.")
        chosen = value["chosen"]
        with self._saving:
            if "saved" in value:
                raise OffcutError(f'This sheet is already on the shelf as number {value["saved"]}.')
            record = self._add(value, chosen, details)
            value["saved"] = record["id"]
        return {"piece": record}

    def _add(self, value, chosen, details):
        return self.shelf.add(chosen["outline"], chosen["holes"], material=details.get("material", ""),
                              thickness=details.get("thickness", value["thickness"]), note=details.get("note", ""),
                              thumbnail=value["thumbnails"][chosen["piece"]], touches=chosen["touches"],
                              edge_error_mm=chosen["edge_error_mm"], calibrated=value["calibrated"],
                              source=value["source"])

    @reply
    def list(self, statuses=("shelf",)):
        if not isinstance(statuses, (list, tuple)) or set(statuses)-set(STATUSES):
            raise OffcutError("Status must be shelf, used or deleted.")
        return {"pieces": self.shelf.pieces(tuple(statuses))}

    @reply
    def update(self, piece_id, changes):
        """{"status", "note", "material"}. "deleted" only hides the piece."""
        if not isinstance(changes, dict) or not changes or changes.keys()-{"status", "note", "material"}:
            raise OffcutError("Change the status, note or material.")
        return {"piece": self.shelf.update(piece_id, **changes)}

    @reply
    def purge(self, piece_id, confirm=False):
        self.shelf.purge(piece_id, confirm=confirm)
        return {"erased": piece_id}

    @reply
    def fit(self, artwork, margin, *, material=None, thickness=None, rotate="any", prefer="room",
            limit=3, seconds=8.0):
        """Shelf pieces that fit, smallest first. Positions are measured on the piece itself."""
        art = _Artwork(artwork)
        margin = number(margin, 0, 100, "Margin")
        if type(limit) is not int or not 1 <= limit <= 50:
            raise OffcutError("Ask for 1 to 50 pieces.")
        if thickness is not None:
            thickness = number(thickness, .1, 21, "Thickness")
        if material is not None:
            material = _text(material, 60, "Material", True).casefold()
        deadline = time.monotonic()+number(seconds, .1, 60, "Time")
        pieces = [p for p in self.shelf.pieces()
                  if (material is None or p["material"].casefold() == material)
                  and (thickness is None or abs(p["thickness"]-thickness) <= .25)]
        pieces.sort(key=lambda p: (p["area_mm2"], p["id"]))
        matches, checked = [], 0
        for p in pieces:
            if len(matches) == limit or time.monotonic() > deadline:
                break
            found = place(p["outline"], [h["points"] for h in p["holes"]], art, margin,
                          rotate=rotate, prefer=prefer, deadline=deadline)
            late = time.monotonic() > deadline
            checked += found is not None or not late
            if found:
                notes = []
                if p["edge_error_mm"] and p["edge_error_mm"] > margin:
                    notes.append(f'The outline may be off by {p["edge_error_mm"]:g} mm. Use at least that margin.')
                if material is None or thickness is None:
                    notes.append("Check the material and thickness.")
                matches.append({"piece": {k: v for k, v in p.items() if k != "jobs"},
                                "placement": found, "warnings": notes})
        return {"matches": matches, "considered": len(pieces), "checked": checked,
                "complete": checked == len(pieces) or len(matches) == limit,
                "coordinates": "mm from the top left of the piece, rotation clockwise"}

    @reply
    def fit_on_bed(self, draft_id, artwork, margin, *, rotate="any", prefer="room"):
        """The same search on the confirmed outline of the sheet now on the bed, in bed mm."""
        chosen = self._drafts.confirmed(draft_id)["chosen"]
        found = place(chosen["outline"], [h["points"] for h in chosen["holes"]], artwork, margin,
                      rotate=rotate, prefer=prefer, deadline=time.monotonic()+8)
        if not found:
            raise OffcutError("No position was found with this margin.")
        error = chosen["edge_error_mm"]
        return {"placement": found, "coordinates": "bed mm, rotation clockwise", "warnings":
                [f"The outline may be off by {error:g} mm. Use at least that margin."] if error and error > margin else []}

    @reply
    def preview_use(self, piece_id, artwork, center, rotation_deg=0, job=""):
        """Show what a finished job would remove. Changes nothing until confirm_use()."""
        record = self.shelf.get(piece_id)
        if record["status"] != "shelf":
            raise OffcutError("That piece is not on the shelf.")
        if not isinstance(center, (list, tuple)) or len(center) != 2:
            raise OffcutError("Give the centre as [x, y].")
        holes = [h["points"] for h in record["holes"]]
        if verify(record["outline"], holes, artwork, 0, center, rotation_deg) is None:
            raise OffcutError("The artwork is not completely on this piece at that position.")
        paths, _ = _Artwork(artwork).turned(rotation_deg)
        shapes = [[[round(x+center[0], 3), round(y+center[1], 3)] for x, y in p] for p in used_shapes(paths)]
        shapes = [s if len(s) <= 300 else _hull([tuple(q) for q in s]) for s in shapes]
        after = usable_area(record["outline"], holes+shapes)
        use = {"piece_id": piece_id, "changes": record["changes"], "holes": shapes, "job": _text(job, 120, "Job")}
        digest = sha256(json.dumps(use, sort_keys=True).encode()).hexdigest()
        return {"id": self._uses.add(digest, use), "digest": digest, "confirmed": False, "piece_id": piece_id,
                "used": shapes, "area_before_mm2": record["area_mm2"], "area_after_mm2": round(after, 1)}

    @reply
    def confirm_use(self, use_id, digest):
        """The job is finished and the person agrees: mark that area as used."""
        use = self._uses.confirm(use_id, digest)
        record = self.shelf.subtract(use["piece_id"], use["changes"], use["holes"], use["job"])
        self._uses.discard(use_id)
        return {"piece": record}
