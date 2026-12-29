"""Find loose blanks on the dark bed and place one design on each.

    found  = detect(photo, beam, thickness, wanted={"width": 60, "height": 30})
    found  = correct(found, edits, beam)                 # add, replace, remove or accept by hand
    shown  = preview(svg, found, beam, margin_mm=2)      # draw shown["overlay"] on the photo
    record = confirm(shown, preview_id)                  # only after the person agrees
    result = export(svg, shown, record)                  # result["svg"], result["lightburn"]

Units, axes and the rules about what this module never does are those of printcut.py.
A piece that is touching another, partly hidden, shiny, clear or oddly shaped is listed
with "usable" False and a reason. It gets no design until the person accepts or redraws it.
Clear and black pieces may not be seen at all. They have to be added by hand.
"""
from __future__ import annotations

import math

from .printcut import (Artwork, PX_PER_MM, PlacementError, accuracy_warnings, apply, bounds, check_bed,
                       check_confirmed, check_job, check_seal, components, confirm, load_photo,
                       number, overlay, place, seal, similarity, thin, warning, write_export)

__all__ = ["detect", "correct", "preview", "confirm", "export", "check_job", "PlacementError"]

SMALLEST = 8.0               # mm, shorter side of a piece worth reporting
MAX_BLANKS = 60
SAME_SIZE = 1.0              # mm difference within one size group
SOLID = .965                 # outline area over the area of its convex hull
HOLE = 3.0                   # mm2, smaller dark spots are dust or engraving
STATUS = {"edge": "Runs off the edge of the camera view.",
          "touching": "Pieces touch or overlap, or this is an irregular shape.",
          "multiple": "This looks like several touching pieces.",
          "hidden_corner": "One corner is hidden, broken or cut off.",
          "shape": "Not a clear rectangle or circle.",
          "unclear": "The edges are not clear. The piece may be shiny, clear or in glare.",
          "mixed": "Uneven brightness inside. The piece may be shiny, clear or printed.",
          "inside": "Surrounded by other bright material, so it is probably part of a sheet.",
          "reflection": "The area around it is not bare bed, so this may be a reflection on a clear or dark piece.",
          "sheet": "This is a sheet with large cut-outs, not a blank."}


# --------------------------------------------------------------------- geometry

def _area(points):
    """Signed area and centroid."""
    x0, y0 = points[0]
    total = cx = cy = 0.0
    for (x, y), (u, v) in zip(points, points[1:]+points[:1]):
        x, y, u, v = x-x0, y-y0, u-x0, v-y0
        c = x*v-u*y
        total, cx, cy = total+c, cx+(x+u)*c, cy+(y+v)*c
    if abs(total) < 1e-9:
        return 0.0, points[0]
    return total/2, (x0+cx/3/total, y0+cy/3/total)


def _hull(points):
    points = sorted(set(points))
    if len(points) < 3:
        return points

    def half(ordered):
        out = []
        for p in ordered:
            while len(out) > 1 and ((out[-1][0]-out[-2][0])*(p[1]-out[-2][1])
                                    - (out[-1][1]-out[-2][1])*(p[0]-out[-2][0])) <= 0:
                out.pop()
            out.append(p)
        return out[:-1]
    return half(points)+half(reversed(points))


def _inside(point, polygon):
    x, y = point
    result = False
    for (a, b), (c, d) in zip(polygon, polygon[1:]+polygon[:1]):
        if (b > y) != (d > y) and x < a+(y-b)*(c-a)/(d-b):
            result = not result
    return result


def _distance(p, a, b):
    dx, dy = b[0]-a[0], b[1]-a[1]
    size = dx*dx+dy*dy
    t = max(0., min(1., ((p[0]-a[0])*dx+(p[1]-a[1])*dy)/size)) if size else 0.
    return math.hypot(p[0]-a[0]-t*dx, p[1]-a[1]-t*dy)


def _cross(a, b, c, d):
    def side(p, q, r):
        return (q[0]-p[0])*(r[1]-p[1])-(q[1]-p[1])*(r[0]-p[0])
    return side(a, b, c)*side(a, b, d) < 0 and side(c, d, a)*side(c, d, b) < 0


def _edges(polygon, closed=True):
    return list(zip(polygon, polygon[1:]+polygon[:1] if closed else polygon[1:]))


def _gap(a, b, c, d):
    if _cross(a, b, c, d):
        return 0.0
    return min(_distance(a, c, d), _distance(b, c, d), _distance(c, a, b), _distance(d, a, b))


def _overlaps(a, b):
    p, q = bounds(a), bounds(b)
    if p[2] < q[0] or q[2] < p[0] or p[3] < q[1] or q[3] < p[1]:
        return False
    return (_inside(a[0], b) or _inside(b[0], a) or
            any(_cross(*e, *f) for e in _edges(a) for f in _edges(b)))


def _corners(x, y, w, h, degrees):
    t = similarity(math.cos(math.radians(degrees)), math.sin(math.radians(degrees)), x, y)
    return [apply(t, u, v) for u, v in ((-w/2, -h/2), (w/2, -h/2), (w/2, h/2), (-w/2, h/2))]


def _box(hull):
    """Smallest rectangle around a convex hull: (angle, u0, v0, u1, v1) in the turned frame."""
    best = None
    for (x, y), (u, v) in _edges(hull):
        angle = math.atan2(v-y, u-x)
        c, s = math.cos(angle), math.sin(angle)
        box = bounds([(c*p+s*q, -s*p+c*q) for p, q in hull])
        size = (box[2]-box[0])*(box[3]-box[1])
        if best is None or size < best[0]:
            best = (size, angle, box)
    return best[1], *best[2]


def _circle(points):
    """Least-squares circle: (x, y, radius, rms, worst)."""
    n = len(points)
    mx, my = sum(p[0] for p in points)/n, sum(p[1] for p in points)/n
    suu = suv = svv = su = sv = 0.0
    for x, y in points:
        u, v = x-mx, y-my
        r = u*u+v*v
        suu, suv, svv, su, sv = suu+u*u, suv+u*v, svv+v*v, su+u*r, sv+v*r
    det = suu*svv-suv*suv
    if abs(det) < 1e-9:
        return None
    a, b = (su*svv-sv*suv)/det/2, (sv*suu-su*suv)/det/2
    radius = math.sqrt(a*a+b*b+(suu+svv)/n)
    errors = [math.hypot(x-mx-a, y-my-b)-radius for x, y in points]
    return mx+a, my+b, radius, math.sqrt(sum(e*e for e in errors)/n), max(map(abs, errors))


def _line(points):
    """Best line as (point, unit direction, rms), ignoring strays."""
    for _ in range(3):
        n = len(points)
        mx, my = sum(p[0] for p in points)/n, sum(p[1] for p in points)/n
        xx = sum((p[0]-mx)**2 for p in points)
        yy = sum((p[1]-my)**2 for p in points)
        xy = sum((p[0]-mx)*(p[1]-my) for p in points)
        angle = .5*math.atan2(2*xy, xx-yy)
        c, s = math.cos(angle), math.sin(angle)
        errors = [abs(-s*(p[0]-mx)+c*(p[1]-my)) for p in points]
        rms = math.sqrt(sum(e*e for e in errors)/n)
        kept = [p for p, e in zip(points, errors) if e <= max(.08, 2.2*rms)]
        if len(kept) == n or len(kept) < 5:
            break
        points = kept
    return (mx, my), (c, s), rms


def _rectangle(points, hull):
    """Fit four sides. (corners, width, height, angle in degrees, side rms, corner gaps) or None."""
    angle, u0, v0, u1, v1 = _box(hull)
    c, s = math.cos(angle), math.sin(angle)
    sides = [[], [], [], []]                                 # top, right, bottom, left
    w, h = u1-u0, v1-v0
    if min(w, h) < 1:
        return None
    for x, y in points:
        u, v = (c*x+s*y-u0)/w, (-s*x+c*y-v0)/h
        near = min((v*h, 0), ((1-u)*w, 1), ((1-v)*h, 2), (u*w, 3))
        if near[0] < 2.0 and .22 < (u if near[1] in (0, 2) else v) < .78:
            sides[near[1]].append((x, y))
    if min(map(len, sides)) < 6:
        return None
    lines = [_line(side) for side in sides]
    corners = []
    for one, two in ((3, 0), (0, 1), (1, 2), (2, 3)):
        (x, y), (a, b), _ = lines[one]
        (u, v), (d, e), _ = lines[two]
        det = a*e-b*d
        if abs(det) < math.cos(math.radians(2.0)):           # sides are not square to each other
            return None
        t = ((u-x)*e-(v-y)*d)/det
        corners.append((x+t*a, y+t*b))
    width = (math.dist(corners[0], corners[1])+math.dist(corners[3], corners[2]))/2
    height = (math.dist(corners[1], corners[2])+math.dist(corners[0], corners[3]))/2
    dx = corners[1][0]-corners[0][0]+corners[2][0]-corners[3][0]
    dy = corners[1][1]-corners[0][1]+corners[2][1]-corners[3][1]
    gaps = [min(math.dist(q, p) for p in points) for q in corners]
    return corners, width, height, math.degrees(math.atan2(dy, dx)), max(line[2] for line in lines), gaps


def _upright(corners, width, height, degrees):
    """Name the side nearest the bed's X axis the width. Rotation ends in (-45, 45]."""
    turns = math.ceil((degrees-45)/90)
    degrees -= 90*turns
    if turns % 2:
        width, height = height, width
    first = turns % 4                                         # keep corner 0 at the blank's own top left
    corners = [corners[(i-first) % 4] for i in range(4)]
    return corners, width, height, degrees


# ------------------------------------------------------------------- measuring

def _outline(runs, size, value, level):
    """Outer edge of a component as points in pixels, placed where brightness crosses level.

    Walks along the pixel borders with the piece on the right hand side.
    """
    width, height = size
    stride = width+2
    cells = bytearray(stride*(height+2))
    for y, a, b in runs:
        cells[(y+1)*stride+a+1:(y+1)*stride+b+1] = b"\1"*(b-a)

    def full(i, j):
        return cells[(j+1)*stride+i+1]
    y0, x0, _ = runs[0]
    # From the lattice corner (x, y) heading d: 0 right, 1 down, 2 left, 3 up.
    ahead = (((0, -1), (0, 0)), ((0, 0), (-1, 0)), ((-1, 0), (-1, -1)), ((-1, -1), (0, -1)))
    step = ((1, 0), (0, 1), (-1, 0), (0, -1))
    x, y, d, points = x0, y0, 0, []
    while True:
        (li, lj), (ri, rj) = ahead[d]                          # pixels left and right of the next border
        ix, iy, ox, oy = x+ri, y+rj, x+li, y+lj
        share = .5
        if 0 <= ox < width and 0 <= oy < height:
            inner, outer = value[ix, iy], value[ox, oy]
            if inner > level > outer:
                share = (inner-level)/(inner-outer)
        points.append((ix+.5+(ox-ix)*share, iy+.5+(oy-iy)*share))
        x, y = x+step[d][0], y+step[d][1]
        (li, lj), (ri, rj) = ahead[d]
        if not full(x+ri, y+rj):
            d = (d+1) % 4                                      # turn right around a corner of the piece
        elif full(x+li, y+lj):
            d = (d+3) % 4                                      # turn left into a notch
        if (x, y, d) == (x0, y0, 0):
            return points


def _percentile(counts, share):
    left = sum(counts)*share
    for i, n in enumerate(counts):
        left -= n
        if left <= 0:
            return i
    return 255


def _threshold(image):
    """(brightness of the empty bed, level that separates pieces from it).

    The bed is the darker half of an Otsu split. Each piece gets its own exact level
    later, so this one only has to be low enough for dark or badly lit pieces.
    """
    counts = image.reduce(4).histogram()
    total, weighted = sum(counts), sum(i*n for i, n in enumerate(counts))
    best, split, n0, s0 = -1.0, 0, 0, 0
    for i, n in enumerate(counts):
        n0, s0 = n0+n, s0+i*n
        if 0 < n0 < total:
            gain = (s0/n0-(weighted-s0)/(total-n0))**2*n0*(total-n0)
            if gain > best:
                best, split = gain, i
    bare = _percentile(counts[:split+1], .5)
    return bare, max(45, min(110, bare+30))


def _measure(part, gray, bright, bed_level, bare, to_bed):
    """One bright component as a blank record without id."""
    from PIL import Image, ImageChops, ImageDraw, ImageFilter
    pad = 12
    x0, y0 = max(0, part.box[0]-pad), max(0, part.box[1]-pad)
    x1, y1 = min(gray.width, part.box[2]+pad), min(gray.height, part.box[3]+pad)
    shape = Image.new("L", (x1-x0, y1-y0))
    draw = ImageDraw.Draw(shape)
    for y, a, b in part.runs:
        draw.line((a-x0, y-y0, b-1-x0, y-y0), fill=255)
    grown = shape.filter(ImageFilter.MaxFilter(7))
    core = shape.filter(ImageFilter.MinFilter(9))
    ring = ImageChops.subtract(grown.filter(ImageFilter.MaxFilter(9)), grown)
    source = None
    for image in (gray, bright):                              # colour fringes matter less in grey
        crop = image.crop((x0, y0, x1, y1))
        inside, outside = crop.histogram(core), crop.histogram(ring)
        if not sum(inside) or not sum(outside):
            continue
        high, low = _percentile(inside, .5), _percentile(outside, .5)
        source = crop, high, low, inside
        if high-low >= 60:
            break
    if source is None:
        return None
    crop, high, low, inside = source
    level = (high+low)/2
    codes = []
    around = _percentile(bright.crop((x0, y0, x1, y1)).histogram(ring), .5)
    if bare+20 < around <= bed_level:
        codes.append("reflection")
    if low > bed_level:                                       # bright on both sides, keep the first outline
        codes.append("inside")
        crop, level, fresh = bright.crop((x0, y0, x1, y1)), bed_level, shape
    else:
        fresh = crop.point(lambda v: 255 if v > level else 0)
        fresh = fresh.filter(ImageFilter.MinFilter(5)).filter(ImageFilter.MaxFilter(5))
    parts = components(ImageChops.multiply(fresh, grown), 40)
    if not parts:
        return None
    piece = max(parts, key=lambda p: p.area)
    pixels = crop.load()

    def bed(points):
        return [to_bed((x+x0)/PX_PER_MM, (y+y0)/PX_PER_MM) for x, y in points]
    contour = bed(_outline(piece.runs, crop.size, pixels, level))
    # Dark areas enclosed by the piece are holes, or marks too large to ignore.
    solid = Image.new("L", crop.size, 255)
    draw = ImageDraw.Draw(solid)
    for y, a, b in piece.runs:
        draw.line((a, y, b-1, y), fill=0)
    negative = ImageChops.invert(crop).load()
    holes = []
    for gap in components(solid, int(HOLE*PX_PER_MM**2)):
        if gap.box[0] > 0 and gap.box[1] > 0 and gap.box[2] < crop.width and gap.box[3] < crop.height:
            holes.append(bed(_outline(gap.runs, crop.size, negative, 255-level)))
    spread = _percentile(inside, .9)-_percentile(inside, .1)
    if (piece.box[0]+x0 < 3 or piece.box[1]+y0 < 3 or piece.box[2]+x0 > gray.width-3 or piece.box[3]+y0 > gray.height-3):
        codes.append("edge")
    if high-low < 45 and "inside" not in codes:
        codes.append("unclear")
    # Smooth shading across a flat piece is normal. Texture finer than about 3 mm is not.
    fine = ImageChops.difference(crop, crop.filter(ImageFilter.BoxBlur(6))).histogram(core.filter(ImageFilter.MinFilter(9)))
    if _percentile(fine, .93) > max(14, .12*(high-low)) or spread > .75*(high-low):
        codes.append("mixed")
    return _describe(contour, holes, codes)


def _describe(contour, holes, codes):
    """Shape, size and doubts of a closed outline in bed mm."""
    hull = _hull(contour)
    if len(hull) < 3:
        return None
    area, centre = _area(contour)
    area, whole = abs(area), abs(_area(hull)[0])
    cut = sum(abs(_area(h)[0]) for h in holes)
    if cut > .25*area:
        codes.append("sheet")
    if area < SOLID*whole:
        codes.append("touching")
    circle = _circle(contour)
    fit = _rectangle(contour, hull)
    size = math.sqrt(area)
    if circle and circle[3] < .3 and circle[4] < max(.8, .02*size):
        x, y, r = circle[:3]
        kind, width, height, rotation = "round", 2*r, 2*r, 0.0
        outline = [(x+r*math.cos(k*math.pi/36), y+r*math.sin(k*math.pi/36)) for k in range(72)]
    elif fit and fit[4] < .35 and max(fit[5]) < .2*min(fit[1:3])+.6:
        corners, width, height, rotation = _upright(*fit[:4])
        kind = "rect"
        x, y = (sum(p[i] for p in corners)/4 for i in (0, 1))
        if max(fit[5])-min(fit[5]) > 1.2:
            codes.append("hidden_corner")
        # Square corners: use the fitted sides. Rounded or damaged ones: use what is really there.
        outline = corners if max(fit[5]) < .6 else _close(contour)
        if area < .9*width*height and "touching" not in codes:
            codes.append("shape")
    else:
        kind, (x, y) = "other", centre
        angle, u0, v0, u1, v1 = _box(hull)
        _, width, height, rotation = _upright([(0, 0)]*4, u1-u0, v1-v0, math.degrees(angle))
        outline = _close(contour)
        if not {"touching", "sheet", "inside"} & set(codes):
            codes.append("unclear" if fit and fit[4] >= .35 else "shape")
    if "edge" in codes:
        codes = ["edge"]
    return _record(kind, (x, y), width, height, rotation, outline, [_close(h) for h in holes], codes, "camera", area)


def _close(points):
    """A thinned closed outline."""
    far = max(range(len(points)), key=lambda i: math.dist(points[0], points[i]))
    return thin(points[:far+1], .12)[:-1]+thin(points[far:]+points[:1], .12)[:-1]


def _record(kind, centre, width, height, rotation, outline, holes, codes, source, area=None):
    codes = list(dict.fromkeys(codes))

    def rounded(points):
        return [[round(x, 3), round(y, 3)] for x, y in points]
    return {"id": None, "source": source, "shape": kind, "centre": [round(v, 3) for v in centre],
            "width": round(width, 2), "height": round(height, 2), "rotation_deg": round(rotation+0.0, 2),
            "area_mm2": round(abs(_area(outline)[0]) if area is None else area, 1),
            "outline": rounded(outline), "holes": [rounded(h) for h in holes],
            "usable": not codes, "codes": codes, "reasons": [STATUS[c] for c in codes],
            "group": None, "matches": None, "selected": False}


# --------------------------------------------------------------- detect and correct

def _wanted(value):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise PlacementError("Give the wanted blank a width and height in mm.")
    kind = value.get("shape")
    if kind not in (None, "rect", "round"):
        raise PlacementError("The wanted shape must be rect or round.")
    width = number(value.get("width"), "blank width", SMALLEST, 490)
    height = width if kind == "round" else number(value.get("height"), "blank height", SMALLEST, 490)
    return {"width": width, "height": height, "shape": kind,
            "tolerance_mm": number(value.get("tolerance_mm", SAME_SIZE), "size tolerance", .1, 10)}


def _fits_size(blank, wanted, tolerance):
    """0 same way round, 90 turned, None different size."""
    if wanted.get("shape") and blank["shape"] != wanted["shape"]:
        return None
    for turn, (w, h) in ((0, (wanted["width"], wanted["height"])), (90, (wanted["height"], wanted["width"]))):
        if abs(blank["width"]-w) <= tolerance and abs(blank["height"]-h) <= tolerance:
            return turn
    return None


def _several(blank, one, tolerance):
    """Is this the size of 2 to 6 of the other piece side by side, with hardly any gap?"""
    if blank["shape"] != "rect" or one.get("shape") == "round":
        return False
    for w, h in ((blank["width"], blank["height"]), (blank["height"], blank["width"])):
        for a, b in ((one["width"], one["height"]), (one["height"], one["width"])):
            n = round(w/a)
            if 2 <= n <= 6 and abs(h-b) <= tolerance and -tolerance <= w-n*a <= tolerance*n:
                return True
    return False


def _finish(data):
    """Number, group and select. Runs again after every correction."""
    blanks, wanted = data["blanks"], data["wanted"]
    used = [b["id"] for b in blanks if b["id"]]
    following = max(used, default=0)
    for blank in blanks:
        if not blank["id"]:
            following += 1
            blank["id"] = following
    for blank in blanks:
        if blank["source"] != "camera" or blank["codes"] not in ([], ["multiple"]):
            continue
        others = [wanted] if wanted else [b for b in blanks if b is not blank and b["shape"] == "rect" and b["usable"]
                                          and b["area_mm2"] < blank["area_mm2"]]
        tolerance = wanted["tolerance_mm"] if wanted else .4
        several = any(_several(blank, one, tolerance) for one in others)
        blank["codes"] = ["multiple"] if several else []
        blank["reasons"] = [STATUS["multiple"]] if several else []
        blank["usable"] = not several
    groups = []
    for blank in sorted(blanks, key=lambda b: b["id"]):
        blank["group"] = None
        blank["matches"] = _fits_size(blank, wanted, wanted["tolerance_mm"]) is not None if wanted else None
        blank["selected"] = blank["usable"] and blank["matches"] is not False
        if not blank["usable"]:
            continue
        for group in groups:
            if group["shape"] == blank["shape"] and _fits_size(blank, {**group, "shape": None}, SAME_SIZE) is not None:
                break
        else:
            group = {"group": len(groups)+1, "shape": blank["shape"], "width": blank["width"],
                     "height": blank["height"], "ids": []}
            groups.append(group)
        group["ids"].append(blank["id"])
        blank["group"] = group["group"]
    data["groups"] = groups
    chosen = sum(b["selected"] for b in blanks)
    data["ok"] = chosen > 0
    data["reason"] = "" if chosen else (
        "No blank can be used yet. " + ("None has the wanted size." if any(b["usable"] for b in blanks) else
                                        "See the reason on each piece, or add blanks by hand." if blanks else
                                        "No separate bright pieces were found. Add clear or dark blanks by hand."))
    return seal(data, "detection_id")


def _check_found(found):
    check_seal(found, "detection_id", "The list of blanks was changed. Detect them again.")


def detect(photo, beam, thickness, *, wanted=None):
    """List every separate piece that stands out from the dark bed.

    wanted: {"width", "height"} in mm, optional "tolerance_mm" and "shape" ("rect" or "round").
    Only matching pieces are then selected.
    """
    from PIL import ImageChops, ImageFilter
    thickness = number(thickness, "material thickness", 0, 20)
    wanted = _wanted(wanted)
    colour = load_photo(photo)
    gray = colour.convert("L")
    red, green, blue = colour.split()
    bright = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    # Remove the thin bright walls of the honeycomb before looking for pieces.
    clean = bright.filter(ImageFilter.MinFilter(5)).filter(ImageFilter.MaxFilter(5))
    bare, level = _threshold(clean)
    small, blanks = 0, []
    parts = components(clean.point(lambda v: 255 if v > level else 0), 16)
    for part in sorted(parts, key=lambda p: -p.area):
        if min(part.box[2]-part.box[0], part.box[3]-part.box[1]) < SMALLEST*PX_PER_MM*.8 or part.area < 50*PX_PER_MM**2:
            small += 1
            continue
        if len(blanks) >= MAX_BLANKS:
            raise PlacementError(f"More than {MAX_BLANKS} pieces are visible. Use fewer at once.")
        blank = _measure(part, gray, bright, level, bare, lambda x, y: beam.photo_to_bed(x, y, thickness))
        if blank:
            blanks.append(blank)
    blanks.sort(key=lambda b: (round(b["centre"][1]/15), b["centre"][0]))
    notes = accuracy_warnings(beam, thickness, [p for b in blanks for p in b["outline"]])
    notes.append(warning("unseen", "Clear, black and very dark pieces may be missed. Add them by hand."))
    return _finish({"ok": False, "reason": "", "kind": "blanks", "thickness_mm": thickness, "wanted": wanted,
                    "blanks": blanks, "groups": [], "ignored_small": small, "warnings": notes})


def correct(found, edits, beam):
    """Apply changes made by the person. Returns a new detection, the given one is not changed.

    {"op": "remove", "id": 3}
    {"op": "accept", "id": 3}                      use a doubtful piece as it was outlined
    {"op": "add", "shape": "rect", "x", "y", "width", "height", "rotation_deg"}
    {"op": "add", "shape": "round", "x", "y", "width"}
    {"op": "add", "outline": [[x, y], ...]}        3 to 48 clicks around the piece
    {"op": "replace", "id": 3, ...}                as add, in place of a piece
    x and y are photo mm unless "space" is "bed". Sizes are always real mm.
    """
    _check_found(found)
    data = {**found, "blanks": [{**b} for b in found["blanks"]]}
    thickness = number(found["thickness_mm"], "material thickness", 0, 20)
    if not isinstance(edits, (list, tuple)) or len(edits) > 200:
        raise PlacementError("Expected a list of corrections.")
    for edit in edits:
        if not isinstance(edit, dict):
            raise PlacementError("Expected a list of corrections.")
        op, old = edit.get("op"), None
        if op in ("remove", "accept", "replace"):
            old = next((b for b in data["blanks"] if b["id"] == edit.get("id")), None)
            if old is None:
                raise PlacementError("That blank is no longer in the list.")
        if op == "accept":
            if {"edge", "sheet", "inside"} & set(old["codes"]):
                raise PlacementError("This piece cannot be used as outlined. Draw it by hand instead.")
            old.update(source="accepted", usable=True, codes=[], reasons=[])
        elif op == "remove":
            data["blanks"].remove(old)
        elif op in ("add", "replace"):
            blank = _by_hand(edit, beam, thickness)
            if old is not None:
                blank["id"] = old["id"]
                data["blanks"][data["blanks"].index(old)] = blank
            else:
                if len(data["blanks"]) >= MAX_BLANKS:
                    raise PlacementError(f"Use at most {MAX_BLANKS} blanks.")
                data["blanks"].append(blank)
        else:
            raise PlacementError("Unknown correction.")
    return _finish(data)


def _by_hand(edit, beam, thickness):
    space = edit.get("space", "photo")
    if space not in ("photo", "bed"):
        raise PlacementError("Positions must be in photo or bed mm.")

    def to_bed(x, y):
        x, y = number(x, "position", -50, 540), number(y, "position", -50, 340)
        return beam.photo_to_bed(x, y, thickness) if space == "photo" else (x, y)
    if "outline" in edit:
        clicks = edit["outline"]
        if not isinstance(clicks, (list, tuple)) or not 3 <= len(clicks) <= 48 or any(
                not isinstance(p, (list, tuple)) or len(p) != 2 for p in clicks):
            raise PlacementError("Mark 3 to 48 points around the blank.")
        points = [to_bed(*p) for p in clicks]
        edges = _edges(points)
        n = len(edges)
        if any(_cross(*edges[i], *edges[j]) for i in range(n) for j in range(i+2, n)) or abs(_area(points)[0]) < 30:
            raise PlacementError("Draw the outline around the blank without crossing itself.")
        if n == 4:
            lengths = [math.dist(*e) for e in edges]
            square = all(abs((b[0]-a[0])*(d[0]-c[0])+(b[1]-a[1])*(d[1]-c[1])) < .07*p*q for (a, b), (c, d), p, q in
                         zip(edges, edges[1:]+edges[:1], lengths, lengths[1:]+lengths[:1]))
            if square:
                if _area(points)[0] < 0:
                    points.reverse()
                (a, b, c, d) = points
                degrees = math.degrees(math.atan2(b[1]-a[1]+c[1]-d[1], b[0]-a[0]+c[0]-d[0]))
                corners, w, h, degrees = _upright(points, (math.dist(a, b)+math.dist(d, c))/2,
                                                  (math.dist(b, c)+math.dist(a, d))/2, degrees)
                centre = sum(p[0] for p in points)/4, sum(p[1] for p in points)/4
                return _record("rect", centre, w, h, degrees, corners, [], [], "hand")
        angle, u0, v0, u1, v1 = _box(_hull(points))
        _, w, h, degrees = _upright([(0, 0)]*4, u1-u0, v1-v0, math.degrees(angle))
        return _record("other", _area(points)[1], w, h, degrees, points, [], [], "hand")
    x, y = to_bed(edit.get("x"), edit.get("y"))
    width = number(edit.get("width"), "blank width", 3, 490)
    if edit.get("shape") == "round":
        outline = [(x+width/2*math.cos(k*math.pi/36), y+width/2*math.sin(k*math.pi/36)) for k in range(72)]
        return _record("round", (x, y), width, width, 0.0, outline, [], [], "hand")
    if edit.get("shape", "rect") != "rect":
        raise PlacementError("The shape must be rect or round.")
    height = number(edit.get("height"), "blank height", 3, 490)
    degrees = number(edit.get("rotation_deg", 0), "rotation", -360, 360)
    corners, width, height, degrees = _upright(_corners(x, y, width, height, degrees), width, height, degrees)
    return _record("rect", (x, y), width, height, degrees, corners, [], [], "hand")


# ----------------------------------------------------------- preview and export

def _clearance(lines, hull, outline, holes):
    """Smallest distance from the design to the edge or a hole of the blank. Negative when outside."""
    solid = abs(_area(outline)[0]) >= .999*abs(_area(_hull(outline))[0])
    edges = _edges(outline)
    if solid:                                                  # the hull of the design is enough here
        gaps = [min(_distance(p, a, b) for a, b in edges)*(1 if _inside(p, outline) else -1) for p in hull]
        best = min(gaps)
    else:
        best = math.inf
        for closed, points in lines:
            if not all(_inside(p, outline) for p in points):
                worst = max(min(_distance(p, a, b) for a, b in edges) for p in points if not _inside(p, outline))
                return -worst
            for e in _edges(points, closed):
                best = min(best, min(_gap(*e, *f) for f in edges))
    for hole in holes:
        x0, y0, x1, y1 = bounds(hole)
        for closed, points in lines:
            if closed and _inside(hole[0], points):
                continue                                       # a line that goes around the hole is fine
            for a, b in _edges(points, closed):
                near = max(x0-max(a[0], b[0]), min(a[0], b[0])-x1, y0-max(a[1], b[1]), min(a[1], b[1])-y1)
                if near < best:
                    best = min(best, min(_gap(a, b, *f) for f in _edges(hole)),
                               -.01 if _inside(a, hole) else math.inf)
    return best


def preview(svg, found, beam, *, margin_mm=1.0, ids=None, turns=None, offset_mm=(0, 0), anchor="design",
            cut_colours=None):
    """One copy of the design on every selected blank, at its true size.

    ids: blanks to use, all selected ones by default.
    turns: {id: 90, 180 or 270}, extra clockwise turn. A camera cannot tell which end is the top.
    anchor: "design" centres the drawn lines, "page" centres the SVG page.
    offset_mm: shift from the centre, right and down in the design.
    """
    _check_found(found)
    art = Artwork(svg, cut_colours)
    margin = number(margin_mm, "margin", 0, 100)
    thickness = number(found["thickness_mm"], "material thickness", 0, 20)
    if anchor not in ("design", "page") or not isinstance(offset_mm, (list, tuple)) or len(offset_mm) != 2:
        raise PlacementError("Use a design or page anchor and an offset of two numbers.")
    dx, dy = (number(v, "offset", -300, 300) for v in offset_mm)
    turns = {str(k): v for k, v in (turns or {}).items()}
    if any(v not in (0, 90, 180, 270) for v in turns.values()):
        raise PlacementError("Extra turns must be 0, 90, 180 or 270 degrees.")
    blanks = {b["id"]: b for b in found["blanks"]}
    chosen = [b["id"] for b in found["blanks"] if b["selected"]] if ids is None else list(ids)
    if len(set(chosen)) != len(chosen) or any(i not in blanks for i in chosen):
        raise PlacementError("Choose blanks from the current list, each once.")
    if any(not blanks[i]["usable"] for i in chosen):
        raise PlacementError("Accept or redraw a doubtful piece before using it.")
    x0, y0, x1, y1 = art.bounds if anchor == "design" else (0, 0, *art.page)
    cx, cy = (x0+x1)/2-dx, (y0+y1)/2-dy
    hull = _hull([p for _, _, lines in art.shapes for _, points in lines for p in points])

    def at(degrees, blank):
        c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
        x, y = blank["centre"]
        return similarity(c, s, x-c*cx+s*cy, y-s*cx-c*cy)

    placements, transforms, problems = [], [], []
    for i in chosen:
        blank = blanks[i]
        outline, holes = [tuple(p) for p in blank["outline"]], [[tuple(p) for p in h] for h in blank["holes"]]
        angle = blank["rotation_deg"]
        choices = [angle]
        if blank["shape"] != "round":
            quarter = angle-90 if angle > 0 else angle+90
            if found["wanted"]:                                # the design is drawn for the wanted width and height
                if _fits_size(blank, found["wanted"], found["wanted"]["tolerance_mm"]) == 90:
                    choices = [quarter]
            elif abs(blank["width"]-blank["height"]) > .5:
                choices.append(quarter)                        # use the other way round only if the first does not fit
        best = None
        for degrees in choices:
            t = at(degrees+turns.get(str(i), 0), blank)
            lines = [line for _, parts in place(art.shapes, [t]) for line in parts]
            space = _clearance(lines, [apply(t, *p) for p in hull], outline, holes)
            if best is None or space > best[0]:
                best = space, t
            if space >= margin:
                break
        space, t = best
        fits = space >= margin
        if not fits:
            problems.append(i)
        transforms.append(t)
        placements.append({"id": i, "transform": t, "clearance_mm": round(space, 2), "fits": fits,
                           "reason": "" if fits else "The design crosses the edge or a hole of this blank." if space <= 0 else
                           f"Only {space:.1f} mm is left to the edge or a hole, less than the {margin:g} mm margin."})
    clash = [(a, b) for n, a in enumerate(chosen) for b in chosen[n+1:]
             if _overlaps([tuple(p) for p in blanks[a]["outline"]], [tuple(p) for p in blanks[b]["outline"]])]
    box, inside = check_bed(place(art.shapes, transforms)) if transforms else (None, True)
    reason = ("Choose at least one blank." if not chosen else
              f"The design does not fit on blank {', '.join(map(str, problems))}." if problems else
              f"Blanks {clash[0][0]} and {clash[0][1]} overlap. Remove one of them." if clash else
              "" if inside else "Part of a design is outside the bed.")
    notes = art.warnings+[w for w in found["warnings"] if w["code"] not in ("uncalibrated", "outside_calibration")]
    notes += accuracy_warnings(beam, thickness, [tuple(p) for i in chosen for p in blanks[i]["outline"]])
    if any(blanks[i]["shape"] == "rect" for i in chosen):
        notes.append(warning("which_way_up", "The camera cannot tell which end of a blank is the top. Check each one."))
    if any(blanks[i]["source"] != "camera" for i in chosen):
        notes.append(warning("by_hand", "Some blanks were drawn or accepted by hand. Their position is only as good as that."))
    if art.skipped:
        notes.append(warning("left_out", "Not included: " + ", ".join(sorted(art.skipped)) + "."))
    return seal({
        "ok": not reason, "kind": "blanks", "reason": reason, "artwork_sha256": art.sha256,
        "cut_colours": list(art.cut_colours), "thickness_mm": thickness, "margin_mm": margin, "placements": placements,
        "warnings": notes, "bounds_mm": box, "layers": art.layers(),
        "overlay": {"space": "photo_mm", "lines": overlay(art.shapes, transforms, beam, thickness), "blanks": [
            {"id": b["id"], "usable": b["usable"], "used": b["id"] in chosen,
             "outline": [[round(v, 3) for v in beam.bed_to_photo(x, y, thickness)] for x, y in b["outline"]]}
            for b in found["blanks"]]}}, "preview_id")


def export(svg, shown, record):
    """All copies in one placed SVG. Needs the record from confirm(). The original artwork is not changed."""
    if not isinstance(shown, dict) or not shown.get("ok") or not shown.get("placements"):
        raise PlacementError((shown or {}).get("reason") or "There is no usable preview to export.")
    art = Artwork(svg, shown["cut_colours"])
    check_confirmed(shown, record, "blanks", art)
    return {**write_export(art, [p["transform"] for p in shown["placements"]], "blanks"), "warnings": shown["warnings"]}
