"""Print and cut: find printed marks on the bed photo and place the cut lines on them.

    sheet   = make_sheet(svg, cut_colours=["#ff0000"])       # sheet["svg"] is printed at 100 %
    found   = detect(photo, sheet["layout"], beam, thickness) # or detect_marks + solve
    shown   = preview(svg, sheet["layout"], found, beam)      # draw shown["overlay"] on the photo
    record  = confirm(shown, preview_id)                      # only after the person agrees
    result  = export(svg, shown, record)                      # result["svg"], result["lightburn"]

Every result is JSON-ready. Nothing here reads or writes files, contacts LightBurn
or the machine, or imports anything. The caller does that after a separate click.

Lengths are millimetres, X right and Y down. "photo" is the corrected editor view
(1960 x 1160, 4 px/mm) as defined in align.py. "bed" is LightBurn's position with
Absolute Coords and a top-left origin. Rotation is clockwise as seen on screen.
"""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from itertools import combinations, permutations, product
import json
import math
import re
import xml.etree.ElementTree as ET

from ..live_job import HEIGHT, WIDTH

PX_PER_MM = 4
PHOTO_SIZE = (int(WIDTH*PX_PER_MM), int(HEIGHT*PX_PER_MM))
MAX_SVG = 8*1024*1024
MAX_POINTS = 400_000
CHORD = 0.01                 # mm between a curve and the straight lines that replace it
TURN = math.radians(3)       # the controller only joins moves that turn less than 6 degrees

# Registration mark: a ring around a dot. Radii as a share of the outer radius.
DOT, GAP = .3, .6
MAX_ERROR = 0.8              # largest accepted distance between a mark and the fit, mm
SCALE_LIMIT = 0.03           # printers are usually within 1 %
DISTINCT = 5.0               # any wrong match must be off by at least this much, mm
PAPER = {"letter": (215.9, 279.4), "a4": (210.0, 297.0), "legal": (215.9, 355.6),
         "a3": (297.0, 420.0), "tabloid": (279.4, 431.8)}
PAPER_BORDER = 6.0           # most printers cannot reach the last few millimetres


class PlacementError(ValueError):
    """The request cannot be used. The message says why, in plain words."""


# ---------------------------------------------------------------- small helpers

def number(value, name="value", low=-1e6, high=1e6):
    if type(value) not in (int, float) or not low <= value <= high:
        raise PlacementError(f"The {name} must be a number from {low:g} to {high:g}.")
    return float(value)


def digest(value):
    """Stable id of JSON data. A browser may turn 1.0 into 1, so all numbers become text."""
    def plain(v):
        if isinstance(v, bool) or v is None or isinstance(v, str):
            return v
        if isinstance(v, (int, float)):
            return f"{v+0.0:.6f}".replace("-0.000000", "0.000000")
        if isinstance(v, dict):
            return {str(k): plain(x) for k, x in v.items()}
        return [plain(x) for x in v]
    return sha256(json.dumps(plain(value), sort_keys=True).encode()).hexdigest()


def seal(data, key):
    """Add an id over everything else in the data, so a changed copy is noticed."""
    data[key] = digest({k: v for k, v in data.items() if k != key})
    return data


def check_seal(data, key, message):
    try:
        if data[key] == digest({k: v for k, v in data.items() if k != key}):
            return
    except (KeyError, TypeError, AttributeError, RecursionError):
        pass
    raise PlacementError(message)


def warning(code, text):
    return {"code": code, "text": text}


def accuracy_warnings(beam, thickness, points=()):
    """What the person must know about camera accuracy before trusting a placement."""
    if not getattr(beam, "calibrated", False):
        return [warning("uncalibrated",
                        "The camera has not been matched to the beam. The cut may land 1 to 2 mm or more "
                        "from the outline shown. Run the camera check first, or test on scrap.")]
    covers = getattr(beam, "covers", None)
    if covers and any(not covers(x, y, thickness) for x, y in points):
        return [warning("outside_calibration",
                        "Part of this placement, or this material thickness, is outside what the camera "
                        "check measured. Expect a larger error there.")]
    return []


def similarity(a, b, tx, ty):
    """x' = a x - b y + tx, y' = b x + a y + ty."""
    return {"a": round(a, 10), "b": round(b, 10), "tx": round(tx, 6), "ty": round(ty, 6),
            "scale": round(math.hypot(a, b), 6), "rotation_deg": round(math.degrees(math.atan2(b, a)), 4)}


def apply(t, x, y):
    return t["a"]*x - t["b"]*y + t["tx"], t["b"]*x + t["a"]*y + t["ty"]


def load_photo(photo):
    """An RGB copy of the corrected editor view. Takes JPEG or PNG bytes, or a Pillow image."""
    from PIL import Image
    try:
        if isinstance(photo, (bytes, bytearray)):
            with Image.open(BytesIO(photo), formats=("JPEG", "PNG")) as image:
                if image.size != PHOTO_SIZE:
                    raise PlacementError("Use the corrected 1960 x 1160 bed photo.")
                return image.convert("RGB")
        if photo.size != PHOTO_SIZE:
            raise PlacementError("Use the corrected 1960 x 1160 bed photo.")
        return photo.convert("RGB")
    except (OSError, SyntaxError, AttributeError, Image.DecompressionBombError) as exc:
        raise PlacementError("The bed photo could not be read.") from exc


class Component:
    """One connected area of a mask, kept as horizontal runs (y, x0, x1), x1 excluded."""
    __slots__ = ("runs", "area", "x", "y", "box")

    def __init__(self, runs):
        self.runs = runs
        self.area = sum(b-a for _, a, b in runs)
        self.x = sum((b-a)*(a+b)/2 for _, a, b in runs)/self.area
        self.y = sum((b-a)*(y+.5) for y, a, b in runs)/self.area
        self.box = (min(r[1] for r in runs), runs[0][0], max(r[2] for r in runs), runs[-1][0]+1)


def components(mask, smallest=1):
    """Areas of 255 in a strictly 0/255 "L" image, joined along edges, not corners."""
    width, height = mask.size
    data = mask.tobytes()
    parent, runs = [], []

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    above = range(0)
    for y in range(height):
        row = data[y*width:(y+1)*width]
        first, k = len(runs), above.start
        x = row.find(b"\xff")
        while x >= 0:
            end = row.find(b"\0", x)
            end = width if end < 0 else end
            me = len(runs)
            runs.append((y, x, end))
            parent.append(me)
            while k < above.stop and runs[k][2] <= x:
                k += 1
            j = k
            while j < above.stop and runs[j][1] < end:
                a, b = root(j), root(me)
                parent[max(a, b)] = min(a, b)
                j += 1
            x = row.find(b"\xff", end)
        above = range(first, len(runs))
    groups = {}
    for i, run in enumerate(runs):
        groups.setdefault(root(i), []).append(run)
    return [c for c in map(Component, groups.values()) if c.area >= smallest]


def thin(points, tolerance):
    """Douglas-Peucker. Keeps both ends."""
    if len(points) < 3:
        return list(points)
    keep = {0, len(points)-1}
    todo = [(0, len(points)-1)]
    while todo:
        i, j = todo.pop()
        (ax, ay), (bx, by) = points[i], points[j]
        dx, dy = bx-ax, by-ay
        size = dx*dx+dy*dy
        worst, at = tolerance*tolerance, 0
        for k in range(i+1, j):
            px, py = points[k][0]-ax, points[k][1]-ay
            t = max(0., min(1., (px*dx+py*dy)/size)) if size else 0.
            d = (px-t*dx)**2 + (py-t*dy)**2
            if d > worst:
                worst, at = d, k
        if at:
            keep.add(at)
            todo += [(i, at), (at, j)]
    return [points[i] for i in sorted(keep)]


# ------------------------------------------------------------------ SVG artwork

SVG, XLINK = "http://www.w3.org/2000/svg", "http://www.w3.org/1999/xlink"
_UNIT = {"": 25.4/96, "px": 25.4/96, "mm": 1.0, "cm": 10.0, "in": 25.4, "pt": 25.4/72,
         "pc": 25.4/6, "q": .25}
_LENGTH = re.compile(r"\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*(px|mm|cm|in|pt|pc|q)?\s*$", re.I)
_FLOAT = re.compile(r"[\s,]*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)")
_FLAG = re.compile(r"[\s,]*([01])")
_COMMAND = re.compile(r"[\s,]*([MmZzLlHhVvCcSsQqTtAa])")
_ARGS = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7}
_SHAPES = {"path", "rect", "circle", "ellipse", "line", "polyline", "polygon"}
_STYLED = ("stroke", "fill", "display", "visibility", "color", "clip-path", "mask")
_SKIP = {"defs", "symbol", "clipPath", "mask", "pattern", "marker", "linearGradient", "radialGradient",
         "filter", "metadata", "title", "desc", "style", "script", "namedview", "foreignObject"}


def _multiply(m, n):
    a, b, c, d, e, f = m
    g, h, i, j, k, q = n
    return (a*g+c*h, b*g+d*h, a*i+c*j, b*i+d*j, a*k+c*q+e, b*k+d*q+f)


def _transform(text):
    m = (1, 0, 0, 1, 0, 0)
    rest = re.sub(r"(\w+)\s*\(([^)]*)\)", "", text or "").strip(" ,\t\r\n")
    if rest:
        raise PlacementError("A transform in the SVG could not be read.")
    for name, body in re.findall(r"(\w+)\s*\(([^)]*)\)", text or ""):
        try:
            v = [float(x) for x in re.split(r"[\s,]+", body.strip()) if x]
            if name == "matrix" and len(v) == 6:
                n = tuple(v)
            elif name == "translate" and len(v) in (1, 2):
                n = (1, 0, 0, 1, v[0], v[1] if len(v) == 2 else 0)
            elif name == "scale" and len(v) in (1, 2):
                n = (v[0], 0, 0, v[-1], 0, 0)
            elif name == "rotate" and len(v) in (1, 3):
                c, s = math.cos(math.radians(v[0])), math.sin(math.radians(v[0]))
                n = (c, s, -s, c, 0, 0)
                if len(v) == 3:
                    n = _multiply(_multiply((1, 0, 0, 1, v[1], v[2]), n), (1, 0, 0, 1, -v[1], -v[2]))
            elif name == "skewX" and len(v) == 1:
                n = (1, 0, math.tan(math.radians(v[0])), 1, 0, 0)
            elif name == "skewY" and len(v) == 1:
                n = (1, math.tan(math.radians(v[0])), 0, 1, 0, 0)
            else:
                raise ValueError
        except ValueError:
            raise PlacementError("A transform in the SVG could not be read.") from None
        m = _multiply(m, n)
    return m


def _length(text, default=None):
    if text is None:
        return default
    match = _LENGTH.match(text)
    if not match:
        raise PlacementError(f"The SVG uses a size that cannot be read: {text[:20]!r}.")
    return float(match[1])*_UNIT[(match[2] or "").lower()]/_UNIT[""]      # in user units (px)


def _arc(x0, y0, rx, ry, phi, large, sweep, x, y):
    """SVG arc as cubic Bezier pieces of at most 45 degrees."""
    rx, ry = abs(rx), abs(ry)
    if (x0, y0) == (x, y):
        return []
    if not rx or not ry:
        return [(x0, y0, x, y, x, y)]
    c, s = math.cos(math.radians(phi)), math.sin(math.radians(phi))
    dx, dy = (x0-x)/2, (y0-y)/2
    u, v = c*dx+s*dy, -s*dx+c*dy
    grow = u*u/rx/rx + v*v/ry/ry
    if grow > 1:
        rx, ry = rx*math.sqrt(grow), ry*math.sqrt(grow)
    q = rx*rx*v*v + ry*ry*u*u
    k = math.sqrt(max(0., (rx*rx*ry*ry-q)/q))*(1 if large != sweep else -1)
    cu, cv = k*rx*v/ry, -k*ry*u/rx
    cx, cy = c*cu-s*cv+(x0+x)/2, s*cu+c*cv+(y0+y)/2
    start = math.atan2((v-cv)/ry, (u-cu)/rx)
    turn = math.atan2((-v-cv)/ry, (-u-cu)/rx) - start
    if sweep and turn <= 0:
        turn += 2*math.pi
    elif not sweep and turn >= 0:
        turn -= 2*math.pi
    n = max(1, math.ceil(abs(turn)/(math.pi/4)-1e-9))
    h = 4/3*math.tan(turn/n/4)

    def at(ex, ey):
        return c*rx*ex-s*ry*ey+cx, s*rx*ex+c*ry*ey+cy
    pieces = []
    for i in range(n):
        p, r = start+turn*i/n, start+turn*(i+1)/n
        cp, sp, cr, sr = math.cos(p), math.sin(p), math.cos(r), math.sin(r)
        end = (x, y) if i == n-1 else at(cr, sr)
        pieces.append((*at(cp-h*sp, sp+h*cp), *at(cr+h*sr, sr-h*cr), *end))
    return pieces


def _path(d):
    """[(closed, start, pieces)]. A piece is (x, y) or (x1, y1, x2, y2, x, y)."""
    result, pieces, pos, command = [], None, 0, None
    x = y = sx = sy = 0.0
    last = None                                     # previous control point and its kind
    bad = PlacementError("A path in the SVG could not be read.")

    def finish(closed):
        if pieces:
            result.append((closed, (sx, sy), pieces))

    while pos < len(d):
        match = _COMMAND.match(d, pos)
        if match:
            command, pos = match[1], match.end()
        elif not d[pos:].strip(" ,\t\r\n"):
            break
        elif command is None or command in "Zz":
            raise bad
        if command in "Zz":
            finish(True)
            pieces, x, y, last = [], sx, sy, None
            continue
        kind, relative = command.upper(), command.islower()
        v = []
        for i in range(_ARGS[kind]):
            match = (_FLAG if kind == "A" and i in (3, 4) else _FLOAT).match(d, pos)
            if not match:
                raise bad
            v.append(float(match[1]))
            pos = match.end()
        if not all(map(math.isfinite, v)):
            raise bad
        if kind == "M":
            finish(False)
            x, y = (x+v[0], y+v[1]) if relative else v
            sx, sy, pieces, last = x, y, [], None
            command = "l" if relative else "L"       # further pairs are lines
            continue
        if pieces is None:
            raise bad
        if not pieces:
            sx, sy = x, y                             # drawing on after Z
        if relative and kind not in "HVA":
            v = [n+(y if i % 2 else x) for i, n in enumerate(v)]
        if kind in "HV":
            n = v[0]
            if kind == "H":
                x = x+n if relative else n
            else:
                y = y+n if relative else n
            pieces.append((x, y))
            last = None
        elif kind == "L":
            x, y = v
            pieces.append((x, y))
            last = None
        elif kind == "A":
            ex, ey = (x+v[5], y+v[6]) if relative else v[5:]
            pieces += _arc(x, y, v[0], v[1], v[2], bool(v[3]), bool(v[4]), ex, ey)
            x, y, last = ex, ey, None
        elif kind in "CS":
            if kind == "S":
                first = (2*x-last[1], 2*y-last[2]) if last and last[0] == "C" else (x, y)
                v = [*first, *v]
            pieces.append(tuple(v))
            last, (x, y) = ("C", v[2], v[3]), v[4:]
        else:
            if kind == "T":
                q = (2*x-last[1], 2*y-last[2]) if last and last[0] == "Q" else (x, y)
                v = [*q, *v]
            qx, qy, ex, ey = v
            pieces.append((x+2/3*(qx-x), y+2/3*(qy-y), ex+2/3*(qx-ex), ey+2/3*(qy-ey), ex, ey))
            last, x, y = ("Q", qx, qy), ex, ey
    finish(False)
    return result


def _element_path(tag, get):
    def size(name, default="0"):
        return _length(get(name, default))
    if tag == "path":
        return _path(get("d", ""))
    if tag == "line":
        return _path(f"M{size('x1')} {size('y1')}L{size('x2')} {size('y2')}")
    if tag in ("polyline", "polygon"):
        text = get("points", "").strip()
        return _path(f"M{text}{'Z' if tag == 'polygon' else ''}") if text else []
    if tag == "rect":
        x, y, w, h = size("x"), size("y"), size("width"), size("height")
        rx, ry = get("rx"), get("ry")
        rx, ry = (None if v in (None, "auto") else _length(v) for v in (rx, ry))
        rx, ry = (ry or 0) if rx is None else rx, (rx or 0) if ry is None else ry
        rx, ry = min(rx, w/2), min(ry, h/2)
        if w <= 0 or h <= 0:
            return []
        if not rx or not ry:
            return _path(f"M{x} {y}H{x+w}V{y+h}H{x}Z")
        a = f"A{rx} {ry} 0 0 1 "
        return _path(f"M{x+rx} {y}H{x+w-rx}{a}{x+w} {y+ry}V{y+h-ry}{a}{x+w-rx} {y+h}"
                     f"H{x+rx}{a}{x} {y+h-ry}V{y+ry}{a}{x+rx} {y}Z")
    cx, cy = size("cx"), size("cy")
    rx, ry = (size("r"),)*2 if tag == "circle" else (size("rx"), size("ry"))
    if rx <= 0 or ry <= 0:
        return []
    return _path(f"M{cx+rx} {cy}A{rx} {ry} 0 0 1 {cx-rx} {cy}A{rx} {ry} 0 0 1 {cx+rx} {cy}Z")


def _flatten(start, pieces, m):
    """Straight lines within CHORD of the curve, in mm."""
    a, b, c, d, e, f = m

    def at(x, y):
        return a*x+c*y+e, b*x+d*y+f
    points = [at(*start)]
    for piece in pieces:
        p0 = points[-1]
        end = at(*piece[-2:])
        if len(piece) == 6:
            p1, p2 = at(*piece[:2]), at(*piece[2:4])
            bend = 6*max(math.hypot(p0[0]-2*p1[0]+p2[0], p0[1]-2*p1[1]+p2[1]),
                         math.hypot(p1[0]-2*p2[0]+end[0], p1[1]-2*p2[1]+end[1]))
            legs = [(q[0]-p[0], q[1]-p[1]) for p, q in ((p0, p1), (p1, p2), (p2, end)) if math.dist(p, q) > 1e-9]
            turn = sum(abs(math.atan2(u[0]*v[1]-u[1]*v[0], u[0]*v[0]+u[1]*v[1])) for u, v in zip(legs, legs[1:]))
            if bend > 1e-9:
                n = min(400, max(math.ceil(math.sqrt(bend/(8*CHORD))), math.ceil(turn/TURN), 1))
                for i in range(1, n):
                    t, s = i/n, 1-i/n
                    k = (s*s*s, 3*s*s*t, 3*s*t*t, t*t*t)
                    points.append((k[0]*p0[0]+k[1]*p1[0]+k[2]*p2[0]+k[3]*end[0],
                                   k[0]*p0[1]+k[1]*p1[1]+k[2]*p2[1]+k[3]*end[1]))
        if end != points[-1]:
            points.append(end)
    return points


def colour(text, current="#000000"):
    """"#rrggbb", or None for no paint."""
    from PIL import ImageColor
    text = (text or "").strip()
    if text.lower() in ("none", "transparent"):
        return None
    if text.lower() == "currentcolor":
        return current
    try:
        return "#%02x%02x%02x" % ImageColor.getrgb(text)[:3]
    except ValueError:
        return "#000000"                                # gradients and unknown paints


def _local(element):
    tag = element.tag
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _parse(data):
    if isinstance(data, str):
        data = data.encode()
    if not isinstance(data, (bytes, bytearray)) or not 0 < len(data) <= MAX_SVG:
        raise PlacementError("Choose an SVG file up to 8 MB.")
    if b"<!ENTITY" in bytes(data).replace(b"\0", b""):
        raise PlacementError("This SVG defines entities. Save it again as a plain SVG.")
    try:
        root = ET.fromstring(bytes(data))
    except (ET.ParseError, ValueError, LookupError):
        raise PlacementError("This file is not a readable SVG.") from None
    if _local(root) != "svg":
        raise PlacementError("This file is not an SVG.")
    return root


class _Styles:
    def __init__(self, root):
        self.rules, self.complex = {}, False
        for element in root.iter():
            if _local(element) != "style":
                continue
            text = re.sub(r"/\*.*?\*/|<!--|-->", "", "".join(element.itertext()), flags=re.S)
            if "@media" in text:
                self.complex = True
            for names, body in re.findall(r"([^{}]+)\{([^{}]*)\}", text):
                for name in map(str.strip, names.split(",")):
                    if re.fullmatch(r"[.#]?[\w-]+", name):
                        self.rules.setdefault(name, {}).update(self.read(body))
                    elif any(k in _STYLED for k in self.read(body)):
                        self.complex = True

    @staticmethod
    def read(text):
        pairs = (p.split(":", 1) for p in (text or "").split(";") if ":" in p)
        return {k.strip().lower(): v.replace("!important", "").strip() for k, v in pairs}

    def of(self, element, parent):
        own = {k: element.get(k) for k in _STYLED if element.get(k) is not None}
        names = [_local(element), *("."+c for c in (element.get("class") or "").split())]
        if element.get("id"):
            names.append("#"+element.get("id"))
        for name in names:
            own.update(self.rules.get(name, {}))
        own.update(self.read(element.get("style")))
        style = dict(parent)
        for key in _STYLED:
            if key in own and own[key] != "inherit":
                style[key] = own[key]
            elif key in ("clip-path", "mask"):
                style[key] = style.get(key)
        if own.get("display") == "none" or parent.get("hidden"):
            style["hidden"] = True
        return style


class Artwork:
    """The laser lines of one SVG, in mm from the top left of its page.

    shapes   [(colour, filled, [(closed, points), ...]), ...] in drawing order
    page     (width, height) in mm
    skipped  names of things that are not laser lines, such as text and images
    """

    def __init__(self, data, cut_colours=None):
        self.data = data.encode() if isinstance(data, str) else bytes(data or b"")
        self.root = _parse(self.data)
        self.sha256 = sha256(self.data).hexdigest()
        self.cut_colours = clean_colours(cut_colours)
        self.styles = _Styles(self.root)
        self.warnings = []
        self.shapes, self.other, self.skipped = [], [], {}
        self.count = 0
        self.ids = {e.get("id"): e for e in self.root.iter() if e.get("id")}
        self.matrix = self._page()
        base = {"fill": "black", "stroke": "none"}
        self._walk(self.root, self.matrix, base, 0, True)
        if self.styles.complex:
            self.warnings.append(warning("css", "Some style rules in this SVG were not understood. "
                                                "Check that every line shown has the right colour."))
        if not self.shapes:
            raise PlacementError("No laser lines were found" + (
                " in the chosen cut colour." if self.cut_colours else
                ". Convert text to paths and trace images first."))
        if self.skipped and not self.cut_colours:
            raise PlacementError("This design contains " + ", ".join(sorted(self.skipped)) +
                                 ". Convert it to paths, or choose which colour is the cut line.")

    def _page(self):
        root = self.root
        box = root.get("viewBox")
        if box:
            try:
                x, y, w, h = map(float, re.split(r"[\s,]+", box.strip()))
                if not (w > 0 and h > 0 and all(map(math.isfinite, (x, y, w, h)))):
                    raise ValueError
            except ValueError:
                raise PlacementError("The page size in this SVG could not be read.") from None
        sizes = [root.get(k) for k in ("width", "height")]
        real = all(s and _LENGTH.match(s) for s in sizes)
        if real:
            pw, ph = (_length(s)*_UNIT[""] for s in sizes)
            if not (pw > 0 and ph > 0):
                raise PlacementError("The page size in this SVG could not be read.")
        elif box:
            pw, ph = w*_UNIT[""], h*_UNIT[""]
        else:
            raise PlacementError("This SVG has no page size. Save it again with a width and height in mm.")
        self.page = (pw, ph)
        if not real or not all(re.search(r"(mm|cm|in|pt|pc|q)\s*$", s, re.I) for s in sizes):
            self.warnings.append(warning("size", f"This SVG gives no size in mm. It was read as {pw:.1f} x "
                                                 f"{ph:.1f} mm (96 dots per inch). Check the size."))
        if not box:
            return (_UNIT[""], 0, 0, _UNIT[""], 0, 0)
        sx, sy = pw/w, ph/h
        fit = (root.get("preserveAspectRatio") or "xMidYMid meet").split()
        if fit[0] == "none":
            return (sx, 0, 0, sy, -x*sx, -y*sy)
        s = max(sx, sy) if fit[-1] == "slice" else min(sx, sy)
        ax, ay = ({"Min": 0, "Mid": .5, "Max": 1}.get(k, .5) for k in (fit[0][1:4], fit[0][5:8]))
        return (s, 0, 0, s, (pw-w*s)*ax-x*s, (ph-h*s)*ay-y*s)

    def _walk(self, element, m, parent, depth, top=False):
        tag = _local(element)
        if not tag or tag in _SKIP or depth > 60:
            return
        style = self.styles.of(element, parent)
        if style.get("hidden"):
            return
        m = m if top else _multiply(m, _transform(element.get("transform")))
        if tag in ("svg", "g", "a", "switch"):
            if tag == "svg" and not top:
                self._skip("a nested SVG")
                return
            for child in element:
                self._walk(child, m, style, depth+1)
        elif tag == "use":
            name = (element.get("href") or element.get(f"{{{XLINK}}}href") or "")
            target = self.ids.get(name[1:]) if name.startswith("#") else None
            if target is None or _local(target) in ("symbol", "svg"):
                self._skip("linked symbols")
                return
            shift = (1, 0, 0, 1, _length(element.get("x"), 0), _length(element.get("y"), 0))
            self._walk(target, _multiply(m, shift), style, depth+10)
        elif tag in _SHAPES:
            self._shape(element, tag, m, style)
        elif tag in ("text", "image", "flowRoot"):
            self._skip({"image": "pictures"}.get(tag, "text"))

    def _skip(self, name):
        self.skipped[name] = self.skipped.get(name, 0)+1

    def _shape(self, element, tag, m, style):
        if style.get("visibility") in ("hidden", "collapse"):
            return
        current = colour(style.get("color") or "black")
        stroke, fill = (colour(style.get(k), current) for k in ("stroke", "fill"))
        paint = stroke or fill
        if paint is None:
            return
        cut = not self.cut_colours or stroke in self.cut_colours
        if cut and any((style.get(k) or "none") != "none" for k in ("clip-path", "mask")):
            raise PlacementError("A laser line is clipped or masked. Apply the clip in the drawing program first.")
        lines = []
        for closed, start, pieces in _element_path(tag, element.get):
            points = _flatten(start, pieces, m)
            if closed and len(points) > 2 and math.dist(points[0], points[-1]) < 1e-6:
                points.pop()
            if len(points) > 1:
                lines.append((closed and len(points) > 2, points))
                self.count += len(points)
        if self.count > MAX_POINTS:
            raise PlacementError("This design is too detailed. Simplify its paths first.")
        if not all(math.isfinite(v) and abs(v) < 1e5 for _, ps in lines for p in ps for v in p):
            raise PlacementError("This design contains positions far outside its page.")
        if lines:
            (self.shapes if cut else self.other).append((paint, fill is not None, lines))

    @staticmethod
    def _bounds(shapes):
        return bounds(p for _, _, lines in shapes for _, points in lines for p in points)

    @property
    def bounds(self):
        return self._bounds(self.shapes)

    @property
    def area(self):
        """What a printed sheet has to leave free: all drawn lines, or the page if it holds text or images."""
        box = self._bounds(self.shapes+self.other)
        if self.skipped:
            box = (min(0, box[0]), min(0, box[1]), max(self.page[0], box[2]), max(self.page[1], box[3]))
        return box

    def layers(self):
        """One entry per colour. LightBurn picks the layer from the colour."""
        found = {}
        for paint, filled, lines in self.shapes:
            entry = found.setdefault(paint, {"colour": paint, "shapes": 0, "filled_shapes": 0})
            entry["shapes"] += 1
            entry["filled_shapes"] += filled
        return list(found.values())


def clean_colours(values):
    from PIL import ImageColor
    if not values:
        return ()
    if isinstance(values, str):
        values = [values]
    try:
        return tuple(sorted({"#%02x%02x%02x" % ImageColor.getrgb(v)[:3] for v in values}))
    except (ValueError, AttributeError, TypeError):
        raise PlacementError("Give cut colours such as #ff0000.") from None


def bounds(points):
    xs, ys = zip(*points)
    return min(xs), min(ys), max(xs), max(ys)


# --------------------------------------------------------------- printable sheet

def _marks(box, radius):
    """Four marks around the box, spread unevenly until no turned or mirrored match is close.

    Small or square designs need marks further out on one side to tell the directions apart.
    """
    x0, y0, x1, y1 = box
    shares = (0, .15, .3, .45)
    best = None
    for extra in range(0, 90, 10):
        for wide, high in ((extra, 0), (0, extra)):
            w, h = x1+wide-x0, y1+high-y0
            for p, q, r in sorted(product(shares, repeat=3), key=sum):      # nearest the corners first
                points = [(x0, y0+r*h), (x0+w, y0), (x0+w-p*w, y0+h), (x0, y0+h-q*h)]
                if min(math.dist(a, b) for a, b in combinations(points, 2)) < 2.8*radius:
                    continue
                gap = _separation(points)
                if best is None or gap > best[0]:
                    best = gap, points
                if gap >= DISTINCT:
                    break
        if best and best[0] >= DISTINCT:
            return best
    raise PlacementError("The marks would look the same when the sheet is turned. Use a larger gap around the design.")


def _separation(points):
    """Smallest worst-mark error, in mm, of any wrong way to match three or more marks."""
    smallest = math.inf
    for chosen in combinations(range(len(points)), 3):
        for other in permutations(range(len(points)), 3):
            for mirror in (False, True):
                if other == chosen and not mirror:
                    continue
                a = [(points[i][0], -points[i][1]) if mirror else points[i] for i in chosen]
                fit = _fit(a, [points[i] for i in other])
                if fit and .92 < math.hypot(fit[0], fit[1]) < 1.08:
                    smallest = min(smallest, fit[5])
    return min(smallest, 999.0)


def _mark_svg(x, y, r):
    ring = (1+GAP)/2*r
    return (f'<circle cx="{x:.4f}" cy="{y:.4f}" r="{1.45*r:.4f}" fill="#ffffff" stroke="none"/>'
            f'<circle cx="{x:.4f}" cy="{y:.4f}" r="{ring:.4f}" fill="none" stroke="#000000" stroke-width="{(1-GAP)*r:.4f}"/>'
            f'<circle cx="{x:.4f}" cy="{y:.4f}" r="{DOT*r:.4f}" fill="#000000" stroke="none"/>')


def make_sheet(svg, *, cut_colours=None, mark_mm=10.0, gap_mm=4.0, paper=None):
    """A printable copy of the artwork with registration marks, and the layout that finds them again.

    cut_colours: stroke colours that are cut lines. They are left off the print, and only
    they are cut. Without it every line is both printed and cut.
    paper: "letter", "a4", "legal", "a3", "tabloid", or None for a page as large as the sheet.
    """
    art = Artwork(svg, cut_colours)
    radius = number(mark_mm, "mark size", 8, 20)/2
    gap = number(gap_mm, "gap", 2, 50)
    out = gap+radius
    x0, y0, x1, y1 = art.area
    separation, points = _marks((x0-out, y0-out, x1+out, y1+out), radius)
    spread = bounds(points)
    rim = 1.45*radius                                         # white paper around each mark
    sheet = (spread[0]-rim, spread[1]-rim, spread[2]+rim, spread[3]+rim)
    w, h = sheet[2]-sheet[0], sheet[3]-sheet[1]
    if min(w, h) > HEIGHT-10 or max(w, h) > WIDTH-10:
        raise PlacementError(f"The design with marks is {w:.0f} x {h:.0f} mm, too large for the {WIDTH:g} x {HEIGHT:g} mm bed.")
    page = sheet
    if paper is not None:
        if paper not in PAPER:
            raise PlacementError("Paper must be one of " + ", ".join(PAPER) + ".")
        pw, ph = PAPER[paper]
        if w > h:
            pw, ph = ph, pw
        if w+2*PAPER_BORDER > pw+1e-6 or h+2*PAPER_BORDER > ph+1e-6:
            raise PlacementError(f"The design with marks is {w:.0f} x {h:.0f} mm and does not fit on {paper} paper.")
        cx, cy = (sheet[0]+sheet[2])/2, (sheet[1]+sheet[3])/2
        page = cx-pw/2, cy-ph/2, cx+pw/2, cy+ph/2
    layout = {"version": 1, "artwork_sha256": art.sha256, "cut_colours": list(art.cut_colours),
              "mark_mm": 2*radius, "separation_mm": round(separation, 2),
              "sheet_mm": [round(v, 4) for v in sheet],
              "marks": [{"id": name, "x": round(x, 4), "y": round(y, 4)} for name, (x, y) in zip("ABCD", points)]}
    seal(layout, "layout_id")
    pw, ph = page[2]-page[0], page[3]-page[1]
    body = _printed(art)
    text = (f'<svg xmlns="{SVG}" xmlns:xlink="{XLINK}" width="{pw:.4f}mm" height="{ph:.4f}mm" '
            f'viewBox="{page[0]:.4f} {page[1]:.4f} {pw:.4f} {ph:.4f}"><title>Print at 100 %</title>'
            f'{body}<g id="laserbox-registration-marks">'
            + "".join(_mark_svg(m["x"], m["y"], radius) for m in layout["marks"]) + "</g></svg>")
    notes = list(art.warnings)
    if not art.cut_colours:
        notes.append(warning("all_cut", "No cut colour was chosen, so every printed line is also a laser line."))
    return {"svg": text, "layout": layout, "page_mm": [round(pw, 2), round(ph, 2)], "warnings": notes,
            "layers": art.layers(),
            "instructions": ["Print at 100 %. Turn off 'fit to page'.",
                             "Use matt white paper or film. Do not trim or cover the four round marks.",
                             "Lay the sheet flat, printed side up, and hold down the corners."]}


def _printed(art):
    """The artwork as a nested SVG without cut lines, scripts and outside links."""
    root = _parse(art.data)
    styles = art.styles

    def clean(element, parent):
        style = styles.of(element, parent)
        for key in list(element.attrib):
            name, value = key.rsplit("}", 1)[-1].lower(), element.get(key).strip()
            if name.startswith("on") or name in ("href", "src") and not re.match(r"#|data:image/", value, re.I):
                del element.attrib[key]
        for child in list(element):
            tag = _local(child)
            if (not tag or tag in ("script", "foreignObject", "namedview", "metadata")
                    or tag == "style" and re.search(r"@import|url\(\s*['\"]?(?!#|data:)", "".join(child.itertext()), re.I)):
                element.remove(child)
                continue
            inner = clean(child, style)
            if tag in _SHAPES and art.cut_colours and colour(inner.get("stroke")) in art.cut_colours:
                element.remove(child)
        return style

    clean(root, {"fill": "black", "stroke": "none"})
    w, h = art.page
    if not root.get("viewBox"):
        root.set("viewBox", f"0 0 {w/_UNIT['']:.6f} {h/_UNIT['']:.6f}")
    for key, value in (("x", "0"), ("y", "0"), ("width", f"{w:.6f}"), ("height", f"{h:.6f}"), ("overflow", "visible")):
        root.set(key, value)
    ET.register_namespace("", SVG)
    ET.register_namespace("xlink", XLINK)
    return ET.tostring(root, encoding="unicode")


def check_layout(layout):
    """Validate a layout that may have travelled through a browser or a file."""
    check_seal(layout, "layout_id", "This is not the unchanged mark layout of a printed sheet. Make the sheet again.")
    if layout.get("version") != 1:
        raise PlacementError("This mark layout is from another version. Make the sheet again.")
    return layout["marks"]


# ------------------------------------------------------------------ finding marks

def _levels(gray, reach):
    """Local darkest and brightest value, from about reach pixels around."""
    from PIL import Image, ImageFilter
    half = gray.reduce(2)
    size = max(3, int(reach/2)|1)
    result = []
    for kind in (ImageFilter.MinFilter, ImageFilter.MaxFilter):
        image = half.filter(kind(size)).filter(kind(size))
        result.append(image.resize(gray.size, Image.Resampling.BILINEAR))
    return result


def detect_marks(photo, mark_mm=10.0):
    """Ring-and-dot marks in the corrected photo: [{"x", "y", "contrast"}] in photo mm."""
    from PIL import Image, ImageChops
    gray = load_photo(photo).convert("L")
    radius = number(mark_mm, "mark size", 8, 20)/2*PX_PER_MM
    low, high = _levels(gray, .7*radius)
    middle = Image.blend(low, high, .5)
    dark = ImageChops.subtract(middle, gray).point(lambda v: 255 if v else 0)
    clear = ImageChops.subtract(high, low).point(lambda v: 255 if v >= 45 else 0)
    dot_area, ring_area = math.pi*(DOT*radius)**2, math.pi*(1-GAP*GAP)*radius**2
    dots, rings = [], []
    for part in components(ImageChops.multiply(dark, clear), int(.4*dot_area)):
        w, h = part.box[2]-part.box[0], part.box[3]-part.box[1]
        if part.area < 1.9*dot_area and max(w, h) < 1.5*min(w, h):
            dots.append(part)
        elif (.55*ring_area < part.area < 1.5*ring_area
              and all(1.55*radius < v < 2.45*radius for v in (w, h)) and max(w, h) < 1.2*min(w, h)):
            rings.append(part)
    g, lo, hi = gray.load(), low.load(), high.load()
    width, height = gray.size

    def ink(x, y):
        i, j = int(x), int(y)
        if not (0 <= i < width and 0 <= j < height):
            return .5
        return (hi[i, j]-g[i, j])/max(1, hi[i, j]-lo[i, j])

    found = []
    for ring in rings:
        inside = [d for d in dots if math.dist((d.x, d.y), (ring.x, ring.y)) < .14*radius]
        if len(inside) != 1:
            continue
        x, y = (ring.x+inside[0].x)/2, (ring.y+inside[0].y)/2

        def share(r, wanted):
            around = [ink(x+r*radius*math.cos(k*math.pi/16), y+r*radius*math.sin(k*math.pi/16)) for k in range(32)]
            return sum((v > .5) == wanted for v in around)
        # A complete ring, a white gap and white paper outside. Half a ring in glare is not enough.
        if share(.8, True) < 31 or share(.45, False) < 30 or share(1.2, False) < 29:
            continue
        reach = 1.18*radius
        for _ in range(3):
            total = sx = sy = 0.0
            for j in range(max(0, int(y-reach)), min(height, int(y+reach)+2)):
                for i in range(max(0, int(x-reach)), min(width, int(x+reach)+2)):
                    # Fade the edge of the window so a moving centre does not jump.
                    near = min(1.0, reach+.5-math.hypot(i+.5-x, j+.5-y))
                    if near > 0:
                        v = near*max(0.0, min(1.0, (ink(i, j)-.2)/.6))
                        total, sx, sy = total+v, sx+v*(i+.5), sy+v*(j+.5)
            x, y = sx/total, sy/total
        if math.dist((x, y), (ring.x, ring.y)) > .15*radius:
            continue
        i, j = int(x), int(y)
        found.append({"x": round(x/PX_PER_MM, 4), "y": round(y/PX_PER_MM, 4), "contrast": hi[i, j]-lo[i, j]})
    return found


# ---------------------------------------------------------------- solving position

def _fit(source, target):
    """Least-squares shift, turn and even scale. (a, b, tx, ty, rms, worst) or None."""
    n = len(source)
    mx, my = sum(p[0] for p in source)/n, sum(p[1] for p in source)/n
    ux, uy = sum(p[0] for p in target)/n, sum(p[1] for p in target)/n
    dot = cross = size = 0.0
    for (x, y), (u, v) in zip(source, target):
        x, y, u, v = x-mx, y-my, u-ux, v-uy
        dot += x*u+y*v
        cross += x*v-y*u
        size += x*x+y*y
    if size < 1e-9:
        return None
    a, b = dot/size, cross/size
    tx, ty = ux-a*mx+b*my, uy-b*mx-a*my
    errors = [math.hypot(a*x-b*y+tx-u, b*x+a*y+ty-v) for (x, y), (u, v) in zip(source, target)]
    return a, b, tx, ty, math.sqrt(sum(e*e for e in errors)/n), max(errors)


def _search(marks, points, reach, scale_limit, worst):
    """Different placements that explain three or more points: [(fit, {mark: point})], best first."""
    found = {}
    for i, j in combinations(range(len(marks)), 2):
        span = math.dist(marks[i], marks[j])
        slack = scale_limit+2*worst/span
        for p, q in permutations(range(len(points)), 2):
            if abs(math.dist(points[p], points[q])/span-1) > slack:
                continue
            fit = _fit([marks[i], marks[j]], [points[p], points[q]])
            match = {}
            for _ in range(3):
                pairs = []
                for k, (x, y) in enumerate(marks):
                    at = fit[0]*x-fit[1]*y+fit[2], fit[1]*x+fit[0]*y+fit[3]
                    pairs += [(math.dist(at, c), k, n) for n, c in enumerate(points)]
                match, used = {}, set()
                for d, k, n in sorted(pairs):
                    if d <= reach and k not in match and n not in used:
                        match[k] = n
                        used.add(n)
                if len(match) < 3:
                    break
                fit = _fit([marks[k] for k in match], [points[n] for n in match.values()])
            if (len(match) >= 3 and fit[5] <= worst and abs(math.hypot(fit[0], fit[1])-1) <= scale_limit):
                found[tuple(sorted(match.items()))] = fit
    ordered = sorted(found.items(), key=lambda kv: (-len(kv[0]), kv[1][5]))
    result = []
    for match, fit in ordered:
        spots = [(fit[0]*x-fit[1]*y+fit[2], fit[1]*x+fit[0]*y+fit[3]) for x, y in marks]
        if all(max(map(math.dist, spots, other)) > 2 for _, _, other in result):
            result.append((fit, dict(match), spots))
    return [(fit, match) for fit, match, _ in result]


def solve(layout, points, *, max_error_mm=MAX_ERROR, scale_limit=SCALE_LIMIT):
    """Match bed positions of found marks to the layout.

    Returns {"ok", "code", "reason", "transform", "fit", "matched", "missing"}.
    points: [(x, y)] in bed mm, in any order, possibly with extra ones.
    """
    layout_marks = check_layout(layout)
    marks = [(m["x"], m["y"]) for m in layout_marks]
    worst = number(max_error_mm, "largest mark error", .05, 3)
    scale_limit = number(scale_limit, "scale limit", .001, .05)
    points = [(number(x, "mark position"), number(y, "mark position")) for x, y in points]

    def refuse(code, reason):
        return {"ok": False, "code": code, "reason": reason, "transform": None, "fit": None, "matched": {}, "missing": []}

    if len(points) < 3:
        return refuse("too_few", f"Only {len(points)} of 4 marks can be seen. At least 3 are needed. "
                                 "Check for glare, a covered mark or a mark outside the camera view.")
    if len(points) > 24:
        return refuse("too_many", "Too many round marks are visible. Remove other printed sheets.")
    flipped = [(x, -y) for x, y in marks]
    good = _search(marks, points, max(3., 2*worst), scale_limit, 2*worst)
    mirrored = _search(flipped, points, max(3., 2*worst), scale_limit, 2*worst)
    if len(good) > 1 and not mirrored and all(good[0][1].get(k, n) == n for _, match in good[1:] for k, n in match.items()):
        return refuse("poor_fit", "The marks do not agree with each other. Flatten the sheet and check that the right "
                                  "thickness is set.")
    if len(good) > 1 or good and mirrored:
        return refuse("ambiguous", "The marks fit in more than one way. Leave only one printed sheet on the bed "
                                   "and make sure all four marks are visible.")
    if mirrored:
        return refuse("mirrored", "The print is mirrored. Print it again without mirroring, or turn the sheet over.")
    if not good:
        resized = _search(marks, points, max(3., 2*worst), .2, 2*worst)
        if resized:
            scale = math.hypot(*resized[0][0][:2])
            return refuse("scale", f"The print is {abs(scale-1)*100:.1f} % too {'large' if scale > 1 else 'small'}. "
                                   "Print it again at 100 %, without fit to page.")
        near = _search(marks, points, 10., scale_limit, 6.)
        if near:
            return refuse("poor_fit", f"The marks disagree by up to {near[0][0][5]:.1f} mm. Flatten the sheet, check the "
                                      "thickness setting and check that this is the sheet printed for this design.")
        return refuse("no_match", "The marks do not belong to this design. Check that this is the sheet you printed for it.")
    fit, match = good[0]
    if fit[5] > worst:
        return refuse("poor_fit", f"The marks disagree by up to {fit[5]:.1f} mm, more than the {worst:g} mm allowed. "
                                  "Flatten the sheet and check that the right thickness is set.")
    a, b, tx, ty = fit[:4]
    missing = []
    for k, m in enumerate(layout_marks):
        if k in match:
            continue
        x, y = a*m["x"]-b*m["y"]+tx, b*m["x"]+a*m["y"]+ty
        off = min((math.dist((x, y), p) for n, p in enumerate(points) if n not in match.values()), default=99)
        if off < 10:
            return refuse("poor_fit", f"Mark {m['id']} is {off:.1f} mm from where the other three put it. Flatten the sheet.")
        missing.append({"id": m["id"], "bed": [round(x, 3), round(y, 3)]})
    left_out = []
    for k in match:                                # how well do the others predict this one?
        others = [i for i in match if i != k]
        test = _fit([marks[i] for i in others], [points[match[i]] for i in others])
        x, y = marks[k]
        left_out.append(math.dist((test[0]*x-test[1]*y+test[2], test[1]*x+test[0]*y+test[3]), points[match[k]]))
    return {"ok": True, "code": "ok", "reason": "", "transform": similarity(a, b, tx, ty),
            "fit": {"marks": len(match), "rms_mm": round(fit[4], 4), "max_mm": round(fit[5], 4),
                    "left_out_max_mm": round(max(left_out), 4)},
            "matched": {layout_marks[k]["id"]: n for k, n in sorted(match.items())}, "missing": missing}


def detect(photo, layout, beam, thickness, *, max_error_mm=MAX_ERROR):
    """Find the printed sheet. "ok" is False with a plain "reason" when it must not be used."""
    check_layout(layout)
    thickness = number(thickness, "material thickness", 0, 20)
    seen = detect_marks(photo, layout["mark_mm"])
    bed = [beam.photo_to_bed(m["x"], m["y"], thickness) for m in seen]
    result = solve(layout, bed, max_error_mm=max_error_mm)
    names = {n: name for name, n in result["matched"].items()}
    result["marks"] = [{"id": names.get(n), "photo": [m["x"], m["y"]], "bed": [round(v, 4) for v in p],
                        "contrast": m["contrast"]} for n, (m, p) in enumerate(zip(seen, bed))]
    for m in result["missing"]:
        m["photo"] = [round(v, 3) for v in beam.bed_to_photo(*m["bed"], thickness)]
    result["thickness_mm"] = thickness
    result["layout_id"] = layout["layout_id"]
    result["warnings"] = accuracy_warnings(beam, thickness, bed)
    if result["missing"]:
        result["warnings"].append(warning("missing_mark", "One mark was not seen, so a bent sheet or a wrong mark is harder "
                                                          "to notice. Check the outline in that corner."))
    if result["ok"]:
        size = result["transform"]["scale"]
        if abs(size-1) > .01:
            result["warnings"].append(warning("print_scale", f"The print is {abs(size-1)*100:.1f} % too "
                                              f"{'large' if size > 1 else 'small'}. The cut is resized to match."))
        # Largest mark error seen plus the camera check's own error. None until that check is done.
        camera = (getattr(beam, "residuals", None) or {}).get("left_out_max") if beam.calibrated else None
        result["expected_error_mm"] = round(result["fit"]["left_out_max_mm"]+camera, 2) if camera is not None else None
    return seal(result, "detection_id")


# ------------------------------------------------------ preview, confirm and export

def overlay(shapes, transforms, beam, thickness, limit=20_000):
    """Simplified polylines in photo mm, for drawing over the photo. Never used for cutting."""
    tolerance = .05
    while True:
        lines, total = [], 0
        for index, t in enumerate(transforms):
            for paint, _, parts in shapes:
                for closed, points in parts:
                    points = points+points[:1] if closed else points
                    points = [beam.bed_to_photo(*apply(t, x, y), thickness) for x, y in thin(points, tolerance)]
                    total += len(points)
                    lines.append({"colour": paint, "copy": index, "points": [[round(x, 3), round(y, 3)] for x, y in points]})
        if total <= limit or tolerance > 2:
            return lines
        tolerance *= 2.5


def place(shapes, transforms):
    """Artwork copies in bed mm, rounded as they are written: [(colour, [(closed, points)])]."""
    return [(paint, [(closed, [tuple(round(v, 4) for v in apply(t, x, y)) for x, y in points]) for closed, points in lines])
            for t in transforms for paint, _, lines in shapes]


def check_bed(placed):
    box = bounds(p for _, lines in placed for _, points in lines for p in points)
    inside = box[0] >= 0 and box[1] >= 0 and box[2] <= WIDTH and box[3] <= HEIGHT
    return [round(v, 4) for v in box], inside


def confirm(shown, preview_id):
    """Record that the person accepted this exact preview. Call it only from their click."""
    if not isinstance(shown, dict) or not shown.get("ok"):
        raise PlacementError((shown or {}).get("reason") or "There is nothing to confirm.")
    changed = "The preview changed. Look at it again before confirming."
    check_seal(shown, "preview_id", changed)
    if preview_id != shown["preview_id"]:
        raise PlacementError(changed)
    return {"confirmed": True, "kind": shown["kind"], "preview_id": preview_id}


def check_confirmed(shown, record, kind, art):
    if not isinstance(record, dict) or record.get("confirmed") is not True or record.get("kind") != kind:
        raise PlacementError("Confirm the preview first.")
    if confirm(shown, record.get("preview_id"))["kind"] != kind:
        raise PlacementError("This confirmation is for something else.")
    if shown["artwork_sha256"] != art.sha256:
        raise PlacementError("The artwork changed after the preview. Preview it again.")


def write_export(art, transforms, name):
    """The placed SVG and exact instructions for keeping its position in LightBurn."""
    placed = place(art.shapes, transforms)
    box, inside = check_bed(placed)
    if not inside:
        raise PlacementError("Part of the placed design is outside the bed.")
    body = []
    for paint, lines in placed:
        d = " ".join("M"+" L".join(f"{x:.4f} {y:.4f}" for x, y in points)+(" Z" if closed else "")
                     for closed, points in lines)
        body.append(f'<path fill="none" stroke="{paint}" stroke-width="0.1" d="{d}"/>')
    text = (f'<svg xmlns="{SVG}" width="{WIDTH:g}mm" height="{HEIGHT:g}mm" viewBox="0 0 {WIDTH:g} {HEIGHT:g}">'
            "<title>Placed on the Laserbox bed</title>" + "".join(body) + "</svg>")
    x, y = round((box[0]+box[2])/2, 4), round((box[1]+box[3])/2, 4)
    w, h = round(box[2]-box[0], 4), round(box[3]-box[1], 4)
    return {"svg": text, "filename": f"{name}-{sha256(text.encode()).hexdigest()[:8]}.svg", "bounds_mm": box,
            "layers": art.layers(),
            "lightburn": {
                # Keyword arguments for LightBurnClient.upload_file(svg_bytes, **upload).
                # "center" is the one anchor LightBurn 2.2 does not mirror on a top-left origin.
                "upload": {"replace": False, "position_x": x, "position_y": y, "coordinates": "workspace",
                           "origin": "center", "group_shapes": True},
                "by_hand": {"anchor": "centre", "x": x, "y": y, "width": w, "height": h},
                "requires": ["The Laserbox device is selected, with a 490 x 290 mm bed and its origin at the top left.",
                             "Start From is Absolute Coords.",
                             "Do not move, scale or centre the imported group."],
                "steps_by_hand": ["Import the file and keep everything selected.",
                                  f"Check that the size is {w:.2f} x {h:.2f} mm.",
                                  "Choose the centre point in the position control.",
                                  f"Type X {x:.3f} and Y {y:.3f} mm."]}}


def check_job(result, marked, tolerance_mm=.5):
    """Compare a job the driver received with an export. marked is Job.marked, (x0, y0, x1, y1).

    The live driver's GET /jobs/{id}/outline returns the same thing as "bounds". LightBurn 2.2
    cannot report where it put the shapes, so this is the only automatic check.
    Kerf offset, lead-ins and overscan change these bounds on purpose.
    """
    tolerance = number(tolerance_mm, "tolerance", .01, 5)
    if not isinstance(marked, (list, tuple)) or len(marked) != 4:
        raise PlacementError("The job has no laser lines to compare.")
    off = max(abs(number(a, "job bounds")-b) for a, b in zip(marked, result["bounds_mm"]))
    return {"ok": off <= tolerance, "difference_mm": round(off, 3),
            "reason": "" if off <= tolerance else
            f"The job is {off:.1f} mm from the confirmed placement. Do not start it. Import the placed file again."}


def preview(svg, layout, found, beam):
    """The cut lines where they will land. "ok" is False with a reason if they must not be used."""
    check_layout(layout)
    art = Artwork(svg, layout["cut_colours"])
    if art.sha256 != layout["artwork_sha256"]:
        raise PlacementError("This is not the artwork the sheet was made from.")
    check_seal(found, "detection_id", "The found marks were changed. Detect them again.")
    if found["layout_id"] != layout["layout_id"]:
        raise PlacementError("These marks were found for another sheet.")
    data = {"ok": False, "kind": "print_and_cut", "reason": found["reason"], "artwork_sha256": art.sha256,
            "cut_colours": list(art.cut_colours), "layout_id": layout["layout_id"],
            "thickness_mm": found["thickness_mm"], "transform": None,
            "fit": found["fit"], "warnings": art.warnings+found["warnings"], "bounds_mm": None, "layers": art.layers(),
            "overlay": {"space": "photo_mm", "lines": [], "marks": found["marks"], "missing": found["missing"]}}
    if found["ok"]:
        t = found["transform"]
        thickness = found["thickness_mm"]
        data["transform"] = t
        data["bounds_mm"], inside = check_bed(place(art.shapes, [t]))
        x0, y0, x1, y1 = data["bounds_mm"]
        data["overlay"]["lines"] = overlay(art.shapes, [t], beam, thickness)
        data["ok"] = inside
        if not inside:
            data["reason"] = "Part of the cut is outside the bed. Move the sheet and take a new photo."
        extra = accuracy_warnings(beam, thickness, [(x0, y0), (x1, y0), (x1, y1), (x0, y1)])
        data["warnings"] += [w for w in extra if w not in data["warnings"]]
    return seal(data, "preview_id")


def export(svg, shown, record):
    """The placed cut lines. Needs the record from confirm(). The original artwork is not changed."""
    if not isinstance(shown, dict) or not shown.get("ok") or not shown.get("transform"):
        raise PlacementError((shown or {}).get("reason") or "There is no usable preview to export.")
    art = Artwork(svg, shown["cut_colours"])
    check_confirmed(shown, record, "print_and_cut", art)
    return {**write_export(art, [shown["transform"]], "print-and-cut"), "warnings": shown["warnings"]}
