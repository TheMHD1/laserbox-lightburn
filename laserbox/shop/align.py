"""Match the bed photo to where the beam really marks.

Interface for other modules (stable):

    beam = BeamMap.open(path, grid.grid_id)      # never raises, may be uncalibrated
    x, y = beam.photo_to_bed(px, py, thickness)  # click on the photo -> G-code position
    px, py = beam.bed_to_photo(x, y, thickness)  # artwork -> where to draw it on the photo
    beam.calibrated, beam.covers(x, y, thickness), beam.describe()

"Photo" is the corrected editor view, StockPlane(grid, thickness).jpeg(..., editor=True),
in millimetres from its top left. The 1960 x 1160 image spans 490 x 290 mm, so the
centre of pixel (i, j) is ((i+.5)/4, (j+.5)/4). "Bed" is the LightBurn position with
Absolute Coords. Nothing here contacts, starts or moves the machine.

Making a calibration:

    marks = plan_marks()                          # crosses spread over a scrap sheet
    text = job_gcode(marks, "acrylic")            # LightBurn style, for live_job.convert
    view = corrected_view(jpeg, grid, thickness)  # the photo after the job
    beam = fit(find_marks(view, marks, thickness), grid.grid_id)
    beam.save(path)

Standard library only, plus Pillow in corrected_view. The method and its limits
are in analysis/live/align.md.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
from statistics import fmean, median
import tempfile
import time

from ..grid_camera import _hull, _inside
from ..stock_camera import SIZE, VIEW_MM

FORMAT, VERSION = "laserbox-beam-map", 1
PX = SIZE[0] / VIEW_MM[0]        # corrected-view pixels per mm
BED = VIEW_MM

SEARCH_MM = 4.0                  # furthest a mark may be from where it is expected
MARK_MM = 10.0                   # cross size
MIN_MARKS = 6
MIN_SPAN = (60.0, 40.0)          # smallest area worth calling a calibration, mm
MAX_REJECTED = .25               # share of marks that may be thrown away
MAX_ERROR_MM = 1.0               # largest left-out error that is still accepted
THICKNESS_SLACK = .5             # assumed: how far a correction carries past the measured height
MODELS = {"offset": 3, "similarity": 4, "affine": 6, "smooth": 12}   # marks needed
SMOOTHING = .1                   # chosen on simulated height errors, see align.md

# power %, speed mm/s
MATERIALS = {"acrylic": (30, 15),    # left a thin line on 3 mm acrylic on 29 December 2026
             "card": (35, 60)}       # stock engraving power for card, not yet tried here


class AlignError(ValueError):
    """The calibration, photo or job cannot be used. The message says why."""


def _finite(value, limit=1e6):
    return type(value) in (int, float) and -limit < value < limit


class BeamMap:
    """Photo position <-> beam position, in corrected-view and bed millimetres.

    Attributes
      calibrated       False means both mappings are the identity.
      reason           Why it is not calibrated, "" when it is.
      grid_id          Camera grid this belongs to (GridCamera.grid_id), or None.
      model            "identity", "offset", "similarity", "affine" or "smooth".
      area             (x0, y0, x1, y1) bed mm the marks covered, or None.
      thickness_range  (low, high) material mm that was measured, or None.
      residuals        {"count", "rms", "max", "left_out_rms", "left_out_max",
                        "before_rms", "before_max"} in mm, {} when uncalibrated.
                       Quote "left_out_*" as the expected error.
    """

    calibrated = False
    reason = "The camera has not been matched to the beam yet."
    grid_id = None
    model = "identity"
    area = None
    thickness_range = None

    def __init__(self):
        self.residuals = {}
        self.height = {"tested": False, "changes_error": None, "mm_per_mm": None, "text": ""}
        self.marks, self.rejected, self.trials = [], [], {}
        self.created = ""
        self._terms = None       # fitted correction, see _displace
        self._hull = ()          # photo mm, the measured area

    @classmethod
    def identity(cls, grid_id=None, reason=None) -> BeamMap:
        """An uncalibrated map."""
        self = cls()
        self.grid_id = grid_id
        self.reason = reason or cls.reason
        return self

    @classmethod
    def open(cls, path, grid_id) -> BeamMap:
        """load(), or an identity map with .reason set. Never raises."""
        try:
            if not Path(path).exists():
                return cls.identity(grid_id)
            return cls.load(path, grid_id)
        except (AlignError, OSError, TypeError, ValueError) as exc:
            return cls.identity(grid_id, str(exc) or "The calibration could not be read.")

    @classmethod
    def load(cls, path, grid_id) -> BeamMap:
        """Read a saved map. AlignError if damaged or made for another camera grid."""
        try:
            raw = Path(path).read_bytes()
            data = json.loads(raw) if len(raw) <= 1_000_000 else None
        except (OSError, ValueError, RecursionError) as exc:
            raise AlignError("The calibration file could not be read.") from exc
        if not isinstance(data, dict) or data.get("format") != FORMAT:
            raise AlignError("This is not a camera to beam calibration.")
        if data.get("version") != VERSION:
            raise AlignError("The calibration was saved by a different version. Calibrate again.")
        if not grid_id or data.get("grid_id") != grid_id:
            raise AlignError("The camera grid has changed since this calibration. Calibrate again.")
        if data.get("view") != [*SIZE, *VIEW_MM]:
            raise AlignError("The calibration was made for a different photo size. Calibrate again.")
        self = cls()
        try:
            self._restore(data)
        except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError) as exc:
            raise AlignError("The calibration file is damaged. Calibrate again.") from exc
        return self

    def _restore(self, data):
        def numbers(values, count):
            if not (isinstance(values, list) and len(values) == count and all(map(_finite, values))):
                raise ValueError
            return [float(v) for v in values]

        if data["model"] not in MODELS:
            raise ValueError
        terms = data["terms"]
        knots = [numbers(k, 4) for k in terms["knots"]]
        if len(knots) > 1000 or bool(knots) != (data["model"] == "smooth"):
            raise ValueError
        self._terms = {"flat": [numbers(r, 3) for r in terms["flat"]],
                       "tall": [numbers(r, 3) for r in terms["tall"]],
                       "middle": numbers([terms["middle"]], 1)[0], "knots": knots}
        if len(self._terms["flat"]) != 2 or len(self._terms["tall"]) != 2:
            raise ValueError
        self._hull = tuple(_hull([tuple(numbers(p, 2)) for p in data["hull"]]))
        self.area = tuple(numbers(data["area"], 4))
        self.thickness_range = tuple(numbers(data["thickness_range"], 2))
        self.model, self.grid_id = data["model"], data["grid_id"]
        self.residuals = {k: float(data["residuals"][k]) for k in
                          ("count", "rms", "max", "left_out_rms", "left_out_max",
                           "before_rms", "before_max")}
        if not all(0 <= v < 1e3 for v in self.residuals.values()):
            raise ValueError
        self.residuals["count"] = int(self.residuals["count"])
        self.height, self.trials = dict(data["height"]), dict(data["trials"])
        self.marks, self.rejected = list(data["marks"]), list(data["rejected"])
        self.created = str(data["created"])
        self.calibrated, self.reason = True, ""
        self._check()

    def save(self, path) -> None:
        """Write versioned JSON, replacing the file in one step."""
        if not self.calibrated:
            raise AlignError("Only a calibrated map can be saved.")
        if not self.grid_id:
            raise AlignError("The calibration is not tied to a camera grid.")
        data = {"format": FORMAT, "version": VERSION, "grid_id": self.grid_id,
                "view": [*SIZE, *VIEW_MM], "created": self.created, "model": self.model,
                "area": self.area, "thickness_range": self.thickness_range, "hull": self._hull,
                "terms": self._terms, "residuals": self.residuals, "height": self.height,
                "trials": self.trials, "marks": self.marks, "rejected": self.rejected}
        path = Path(path)
        handle, name = tempfile.mkstemp(dir=path.parent, prefix=".align-")
        try:
            with os.fdopen(handle, "w", encoding="ascii") as out:
                json.dump(data, out, indent=1, allow_nan=False)
            os.replace(name, path)
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise

    def _check(self):
        """The correction must stay small and smooth, or the two directions disagree."""
        x0, y0 = map(min, zip(*self._hull))
        x1, y1 = map(max, zip(*self._hull))
        for t in self.thickness_range:
            for i in range(9):
                for j in range(9):
                    p = x0 + (x1-x0)*i/8, y0 + (y1-y0)*j/8
                    here = self._displace(p, t)
                    for q in ((p[0]+1, p[1]), (p[0], p[1]+1)):
                        if math.dist(self._displace(q, t), here) > .15:
                            raise AlignError("The marks imply an impossible distortion. "
                                             "Check the thickness and that the sheet lies flat.")

    def _displace(self, p, thickness):
        """Correction in mm at a photo position inside the measured area."""
        u, v = _unit(p)
        t = thickness - self._terms["middle"]
        out = [flat[0]+flat[1]*u+flat[2]*v + t*(tall[0]+tall[1]*u+tall[2]*v)
               for flat, tall in zip(self._terms["flat"], self._terms["tall"])]
        for ku, kv, wx, wy in self._terms["knots"]:
            k = _bend(u-ku, v-kv)
            out[0] += wx*k
            out[1] += wy*k
        return out

    def _measured(self, thickness):
        if not self.calibrated or not _finite(thickness):
            return False
        low, high = self.thickness_range
        return low-THICKNESS_SLACK-1e-9 <= thickness <= high+THICKNESS_SLACK+1e-9

    def _shift(self, x, y, thickness):
        low, high = self.thickness_range
        return self._displace(_nearest(self._hull, (x, y)), min(max(thickness, low), high))

    def photo_to_bed(self, x: float, y: float, thickness: float) -> tuple[float, float]:
        """Bed position under a corrected-view position, for this material thickness.

        Unchanged when uncalibrated, or when the thickness was not measured
        (more than 0.5 mm outside thickness_range). Outside the measured area the
        correction of the nearest measured point is used, so the map stays
        continuous. covers() is False in all of these cases. The result is not
        clipped to the bed.
        """
        x, y = float(x), float(y)
        if not self._measured(thickness):
            return x, y
        dx, dy = self._shift(x, y, thickness)
        return x+dx, y+dy

    def bed_to_photo(self, x: float, y: float, thickness: float) -> tuple[float, float]:
        """Inverse of photo_to_bed to better than 0.001 mm."""
        x, y = float(x), float(y)
        if not self._measured(thickness):
            return x, y
        px, py = x, y
        for _ in range(60):              # each step shrinks the error at least 4 times
            dx, dy = self._shift(px, py, thickness)
            old, (px, py) = (px, py), (x-dx, y-dy)
            if math.dist(old, (px, py)) < 1e-7:
                break
        return px, py

    def covers(self, x: float, y: float, thickness: float) -> bool:
        """True when this bed position and thickness lie inside what was measured.

        The area is the outline around the used marks, which can be smaller than
        the .area rectangle if a corner mark was rejected.
        """
        if not self._measured(thickness) or not (_finite(x) and _finite(y)):
            return False
        p = self.bed_to_photo(x, y, thickness)
        return math.dist(p, _nearest(self._hull, p)) < 1e-3

    def describe(self) -> dict:
        """JSON-ready status for the dashboard, including "text", one plain sentence."""
        text = self.reason
        if self.calibrated:
            r, (x0, y0, x1, y1), (low, high) = self.residuals, self.area, self.thickness_range
            text = (f"Matched to the beam with {r['count']} marks. Expect about "
                    f"{r['left_out_rms']:.2f} mm error, {r['left_out_max']:.2f} mm at worst, inside "
                    f"X{x0:.0f}-{x1:.0f} Y{y0:.0f}-{y1:.0f} on "
                    f"{max(0, low-THICKNESS_SLACK):g}-{high+THICKNESS_SLACK:g} mm material.")
        return {"calibrated": self.calibrated, "reason": self.reason, "model": self.model,
                "area": self.area, "thickness_range": self.thickness_range,
                "thickness_slack": THICKNESS_SLACK, "created": self.created,
                "residuals": dict(self.residuals), "height": dict(self.height),
                "rejected": list(self.rejected), "text": text}


# --------------------------------------------------------------------- the job

@dataclass(frozen=True)
class Mark:
    """One cross at a requested bed position."""
    name: str
    x: float
    y: float
    size: float = MARK_MM


def plan_marks(sheet=(300.0, 200.0), at=None, *, columns=5, rows=4, inset=20.0) -> list[Mark]:
    """Crosses spread evenly over a sheet. `at` is its top left, centred if None.

    Mark centres sit `inset` mm inside the sheet, and at least 20 mm inside the bed.
    """
    w, h = sheet
    if not (_finite(w) and _finite(h) and 0 < w <= BED[0] and 0 < h <= BED[1]):
        raise AlignError(f"The sheet must fit the {BED[0]} x {BED[1]} mm bed.")
    left, top = at if at is not None else ((BED[0]-w)/2, (BED[1]-h)/2)
    if not (_finite(left) and _finite(top) and left >= 0 and top >= 0
            and left+w <= BED[0] and top+h <= BED[1]):
        raise AlignError("The sheet would hang off the bed.")
    if not _finite(inset) or inset < 15:
        raise AlignError("Marks must stay at least 15 mm inside the sheet.")
    if not (type(columns) is type(rows) is int and 3 <= columns <= 8 and 3 <= rows <= 6):
        raise AlignError("Use 3-8 columns and 3-6 rows of marks.")
    x0, x1 = max(left+inset, 20), min(left+w-inset, BED[0]-20)
    y0, y1 = max(top+inset, 20), min(top+h-inset, BED[1]-20)
    if x1-x0 < MIN_SPAN[0] or y1-y0 < MIN_SPAN[1]:
        raise AlignError("The sheet is too small. Use at least 100 x 80 mm.")
    step_x, step_y = (x1-x0)/(columns-1), (y1-y0)/(rows-1)
    size = min(MARK_MM, step_x-2*SEARCH_MM-2, step_y-2*SEARCH_MM-2)
    if size < 8:
        raise AlignError("The marks would be too close together. Use fewer rows or columns.")
    marks = []
    for j in range(rows):
        line = [Mark(f"{chr(65+j)}{i+1}", round(x0+i*step_x, 3), round(y0+j*step_y, 3), size)
                for i in range(columns)]
        marks += line[::-1] if j % 2 else line       # back and forth, less travel
    return marks


def job_gcode(marks, material="acrylic", *, power=None, speed=None) -> str:
    """The crosses as a LightBurn style GRBL program in Absolute Coords.

    Every stroke runs the same way, left to right and then top to bottom, so
    belt slack is the same in all of them. power is percent, speed is mm/s.
    """
    if material not in MATERIALS:
        raise AlignError(f"Choose a material: {', '.join(MATERIALS)}.")
    power = MATERIALS[material][0] if power is None else power
    speed = MATERIALS[material][1] if speed is None else speed
    if not (_finite(power) and 10 <= power <= 50 and _finite(speed) and 10 <= speed <= 200):
        raise AlignError("Light marks need 10-50 % power and 10-200 mm/s.")
    if not marks:
        raise AlignError("There are no marks.")
    out = ["; Laserbox camera to beam alignment marks", "G21 G90 G94", "G00 G17 G40 G21 G54",
           "G90", "M4", f"; Cut @ {speed:g} mm/sec, {power:g}% power", "M8"]
    s, f = f"{power*10:g}", f"{speed*60:g}"
    for m in marks:
        r = m.size / 2
        if not (15 <= m.x-r and m.x+r <= BED[0]-15 and 15 <= m.y-r and m.y+r <= BED[1]-15):
            raise AlignError(f"Mark {m.name} is too close to the edge of the bed.")
        out += [f"; {m.name}", f"G0 X{m.x-r:.3f}Y{m.y:.3f}", f"G1 X{m.x+r:.3f}S{s}F{f}",
                f"G0 X{m.x:.3f}Y{m.y-r:.3f}", f"G1 Y{m.y+r:.3f}S{s}F{f}"]
    return "\n".join([*out, "M9", "G1 S0", "M5", "G90", "M2", ""])


# ----------------------------------------------------------- finding the marks

def corrected_view(data: bytes, grid, thickness: float):
    """Greyscale editor view of one camera JPEG, without a second JPEG round."""
    from io import BytesIO
    from PIL import Image
    from ..camera import CameraError
    from ..stock_camera import StockPlane
    try:
        with Image.open(BytesIO(data), formats=("JPEG",)) as photo:
            view = StockPlane(grid, thickness).render(photo.convert("RGB"))
    except CameraError as exc:
        raise AlignError(str(exc)) from exc
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise AlignError("The camera photo could not be read.") from exc
    return view.transpose(Image.Transpose.ROTATE_180).convert("L")


@dataclass(frozen=True)
class Found:
    """One mark as seen in the photo. photo is None when it was rejected."""
    name: str
    bed: tuple[float, float]
    photo: tuple[float, float] | None
    thickness: float
    spread: float = 0.0          # scatter of the edge readings along the strokes, mm
    contrast: float = 0.0        # grey levels between the line and its surroundings
    reason: str = ""


@dataclass(frozen=True)
class Line:
    """A straight marked line in photo mm, from where the ink starts to where it ends."""
    start: tuple[float, float]
    end: tuple[float, float]
    middle: tuple[float, float]  # on the line, level with the middle of the expected line
    slope: float                 # turn from the expected direction, radians
    spread: float
    contrast: float


class _View:
    def __init__(self, image):
        if image.size != SIZE or image.mode != "L":
            raise AlignError("Expected the corrected greyscale view.")
        self.w, self.h = image.size
        self.data = image.tobytes()

    def at(self, x, y):
        i, j = math.floor(x), math.floor(y)
        if not (0 <= i < self.w-1 and 0 <= j < self.h-1):
            raise AlignError("It is too close to the edge of the photo.")
        u, v, p, d = x-i, y-j, j*self.w+i, self.data
        return ((1-v)*((1-u)*d[p]+u*d[p+1]) + v*((1-u)*d[p+self.w]+u*d[p+self.w+1]))


class _Stroke:
    """Finds one drawn line near an expected one. Works in corrected-view pixels."""

    SIDE = 4                     # px from a line's centre to clean background

    def __init__(self, view, a, b, search, gap):
        self.view = view
        ax, ay, bx, by = (c*PX-.5 for c in (*a, *b))
        self.length = math.hypot(bx-ax, by-ay)
        self.a, self.u = (ax, ay), ((bx-ax)/self.length, (by-ay)/self.length)
        half = self.length/2
        self.stations = [s-half for s in range(math.ceil(PX), int(self.length-PX)+1)
                         if abs(s-half) >= gap*PX]
        self.offset = self.slope = 0.0
        self._coarse(int(search*PX))
        self._refine()

    def point(self, s, o=0.0):
        """Station s from the middle, o across, following the line found so far."""
        s0, o = s+self.length/2, self.offset + self.slope*s + o
        (ax, ay), (ux, uy) = self.a, self.u
        return ax+ux*s0-uy*o, ay+uy*s0+ux*o

    def grey(self, s, o):
        return self.view.at(*self.point(s, o))

    def _coarse(self, reach):
        side, shifts = self.SIDE, range(-2*(reach+self.SIDE), 2*(reach+self.SIDE)+1)
        profile = [fmean(self.grey(s, k/2) for s in self.stations) for k in shifts]
        peaks = []
        for k in range(2*side, len(profile)-2*side):
            here, left, right = profile[k], profile[k-2*side], profile[k+2*side]
            dark, light = min(left, right)-here, here-max(left, right)   # an edge scores nothing
            peaks.append((max(dark, light), shifts[k]/2, dark > light))
        best = max(peaks)
        if best[0] < 5:
            if fmean(v > 245 for v in profile) > .3:
                raise AlignError("Glare hides it.")
            raise AlignError("No mark was found there.")
        if any(p[0] > .6*best[0] and abs(p[1]-best[1]) > side for p in peaks):
            raise AlignError("More than one line was found there.")
        self.offset, self.sign = best[1], 1 if best[2] else -1

    def _depth(self, s, o):
        """Line strength at one point against clean background on both sides."""
        side = self.SIDE+1
        return self.sign*((self.grey(s, -side)+self.grey(s, side))/2-self.grey(s, o))

    def _refine(self):
        for _ in range(4):
            read = []
            for s in self.stations:
                left = fmean(self.grey(s, o) for o in (-6, -5, -4))
                right = fmean(self.grey(s, o) for o in (4, 5, 6))
                total = moment = 0.0
                for k in range(-14, 15):
                    o = k/4
                    ink = max(0.0, self.sign*(left+(right-left)*(o+5)/10-self.grey(s, o)))
                    total += ink
                    moment += ink*o
                if total:
                    read.append((s, self.offset+self.slope*s+moment/total, total))
            typical = median(r[2] for r in read) if read else 0
            good = [r for r in read if .4*typical < r[2] < 2.5*typical]
            for _ in range(4):
                if len(good) < .6*len(self.stations):
                    raise AlignError("Too much of the mark is missing.")
                ms, mo = fmean(r[0] for r in good), fmean(r[1] for r in good)
                self.slope = (sum((r[0]-ms)*(r[1]-mo) for r in good)
                              / sum((r[0]-ms)**2 for r in good))
                self.offset = mo-self.slope*ms
                left_over = [abs(r[1]-self.offset-self.slope*r[0]) for r in good]
                self.spread = math.sqrt(fmean(e*e for e in left_over))
                kept = [r for r, e in zip(good, left_over) if e <= max(2.5*self.spread, .2)]
                if len(kept) == len(good):
                    break
                good = kept
        self.contrast = median(self._depth(s, 0) for s in self.stations)
        if self.contrast < 10:
            raise AlignError("The mark is too faint.")
        if self.spread > .15*PX:
            raise AlignError("The line is not straight.")
        if abs(self.slope) > .06:
            raise AlignError("The line runs at the wrong angle.")

    def ends(self):
        """Where the ink stops, in px from the middle, at half its usual strength."""
        found = []
        for way in (-1, 1):
            s = way*(self.length/2+SEARCH_MM*PX)
            if fmean(self._depth(s-way*k, 0) for k in range(5)) > .4*self.contrast:
                raise AlignError("The line carries on past the mark.")
            run = 0
            while run < 6:                       # half a mm of ink, so a speck is ignored
                s -= way*.25
                if abs(s) < 1:
                    raise AlignError("The end of the line was not found.")
                run = run+1 if self._depth(s, 0) >= self.contrast/2 else 0
            found.append(s+way*.25*5)
        return found


def _mm(p):
    return (p[0]+.5)/PX, (p[1]+.5)/PX


def measure_line(image, start, end, *, search=3.0) -> Line:
    """Measure one straight line whose requested ends are known. AlignError if unsure."""
    stroke = _Stroke(_View(image), start, end, search, 0)
    a, b = stroke.ends()
    return Line(_mm(stroke.point(a)), _mm(stroke.point(b)), _mm(stroke.point(0)),
                stroke.slope, stroke.spread/PX, stroke.contrast)


def _crossing(p, q):
    """Where two strokes meet, in px."""
    a, b = p.point(0), q.point(0)
    ux, uy = p.point(1)[0]-a[0], p.point(1)[1]-a[1]
    vx, vy = q.point(1)[0]-b[0], q.point(1)[1]-b[1]
    k = ((b[0]-a[0])*vy-(b[1]-a[1])*vx)/(ux*vy-uy*vx)
    return a[0]+k*ux, a[1]+k*uy


def _find_cross(view, mark, expected=None):
    expected = expected or (mark.x, mark.y)
    (x, y), r = expected, mark.size/2
    search = SEARCH_MM
    for _ in range(3):                           # look again from where it was found
        flat = _Stroke(view, (x-r, y), (x+r, y), search, 1.25)
        tall = _Stroke(view, (x, y-r), (x, y+r), search, 1.25)
        x, y = _mm(_crossing(flat, tall))
        search = 1.0
    if math.dist((x, y), expected) > SEARCH_MM*1.5:
        raise AlignError("It is too far from where it was expected.")
    if abs(flat.slope-tall.slope) > .06:
        raise AlignError("Its two lines do not meet squarely.")
    if not .25 < flat.contrast/tall.contrast < 4 or flat.sign != tall.sign:
        raise AlignError("Its two lines do not look alike.")
    for stroke in (flat, tall):
        a, b = stroke.ends()
        if abs((b-a)/PX-mark.size) > 1.5 or abs(a+b)/2/PX > .75:
            raise AlignError("It has the wrong size.")
    return (x, y), max(flat.spread, tall.spread)/PX, min(flat.contrast, tall.contrast)


def find_marks(image, marks, thickness: float) -> list[Found]:
    """Look for every planned cross in the corrected view.

    image is corrected_view(...) for this same thickness. Rejected marks stay in
    the list with photo None and a reason.
    """
    if not _finite(thickness) or not 0 <= thickness <= 20:
        raise AlignError("Material thickness must be 0 to 20 mm.")
    view = _View(image)

    def look(m, expected=None):
        try:
            photo, spread, contrast = _find_cross(view, m, expected)
            return Found(m.name, (m.x, m.y), photo, float(thickness), spread, contrast)
        except AlignError as exc:
            return Found(m.name, (m.x, m.y), None, float(thickness), reason=str(exc))

    marks = list(marks)
    out = [look(m) for m in marks]
    good = [f for f in out if f.photo]
    if MIN_MARKS <= len(good) < len(out):
        # Far from the camera axis a mark can sit beyond the search. Look once
        # more for the missing ones where the marks that were found put them.
        probe = BeamMap()
        try:
            probe._terms = _fit_terms(good, "similarity", False)
        except AlignError:
            return out
        for i, (m, f) in enumerate(zip(marks, out)):
            if f.photo is None:
                dx, dy = probe._displace((m.x, m.y), 0)
                if math.hypot(dx, dy) < 3*SEARCH_MM:
                    again = look(m, (m.x-dx, m.y-dy))
                    out[i] = again if again.photo else f
    return out


# --------------------------------------------------------------------- fitting

def _unit(p):
    return (p[0]-BED[0]/2)/(BED[0]/2), (p[1]-BED[1]/2)/(BED[0]/2)


def _bend(du, dv):
    r2 = du*du+dv*dv
    return .5*r2*math.log(r2) if r2 > 0 else 0.0


def _nearest(hull, p):
    """p itself inside the outline, otherwise the closest point on it."""
    if _inside(hull, p):
        return p
    best = None
    for a, b in zip(hull, (*hull[1:], hull[0])):
        dx, dy = b[0]-a[0], b[1]-a[1]
        k = max(0.0, min(1.0, ((p[0]-a[0])*dx+(p[1]-a[1])*dy)/(dx*dx+dy*dy)))
        q = a[0]+k*dx, a[1]+k*dy
        if best is None or math.dist(p, q) < math.dist(p, best):
            best = q
    return best


def _solve(matrix, right):
    """Gaussian elimination with row swaps. right holds one list per row."""
    rows, n = [list(a)+list(b) for a, b in zip(matrix, right)], len(matrix)
    for i in range(n):
        k = max(range(i, n), key=lambda r: abs(rows[r][i]))
        if abs(rows[k][i]) < 1e-10:
            raise AlignError("The marks do not spread enough to fit a correction.")
        rows[i], rows[k] = rows[k], rows[i]
        for r in range(i+1, n):
            f = rows[r][i]/rows[i][i]
            if f:
                rows[r] = [a-f*b for a, b in zip(rows[r], rows[i])]
    out = [None]*n
    for i in reversed(range(n)):
        out[i] = [(rows[i][n+c]-sum(rows[i][j]*out[j][c] for j in range(i+1, n)))/rows[i][i]
                  for c in range(len(rows[i])-n)]
    return out


def _least_squares(rows, right):
    n, m = len(rows[0]), len(right[0])
    return _solve([[sum(r[i]*r[j] for r in rows) for j in range(n)] for i in range(n)],
                  [[sum(r[i]*v[c] for r, v in zip(rows, right)) for c in range(m)]
                   for i in range(n)])


def _fit_terms(found, model, tall):
    """The correction bed - photo. With tall it also changes linearly with thickness."""
    middle = fmean(f.thickness for f in found) if tall else 0.0
    places = [(*_unit(f.photo), f.thickness-middle) for f in found]
    move = [[f.bed[0]-f.photo[0], f.bed[1]-f.photo[1]] for f in found]
    if model == "similarity":
        rows, right = [], []
        for (u, v, t), d in zip(places, move):
            for row, value in (([1, 0, u, -v], d[0]), ([0, 1, v, u], d[1])):
                rows.append(row+[t*c for c in row] if tall else row)
                right.append([value])
        c = [r[0] for r in _least_squares(rows, right)]+[0]*4
        pair = [[[k[0], k[2], -k[3]], [k[1], k[3], k[2]]] for k in (c[:4], c[4:8])]
        return {"flat": pair[0], "tall": pair[1], "middle": middle, "knots": []}
    base = [[1.0] if model == "offset" else [1.0, u, v] for u, v, _ in places]
    rows = [b+[p[2]*c for c in b] if tall else b for b, p in zip(base, places)]
    knots = []
    if model == "smooth":
        n, m = len(rows), len(rows[0])
        matrix = [[_bend(p[0]-q[0], p[1]-q[1])+(SMOOTHING if i == j else 0)
                   for j, q in enumerate(places)]+rows[i] for i, p in enumerate(places)]
        matrix += [[r[k] for r in rows]+[0.0]*m for k in range(m)]
        answer = _solve(matrix, move+[[0.0, 0.0]]*m)
        knots = [[p[0], p[1], *w] for p, w in zip(places, answer[:n])]
        coefficients = answer[n:]
    else:
        coefficients = _least_squares(rows, move)
    size = len(base[0])
    def part(rows_):
        return [[*(r[axis] for r in rows_), *[0.0]*(3-len(rows_))] for axis in (0, 1)]
    return {"flat": part(coefficients[:size]), "tall": part(coefficients[size:]),
            "middle": middle, "knots": knots}


def _errors(terms, found):
    probe = BeamMap()
    probe._terms = terms
    out = []
    for f in found:
        dx, dy = probe._displace(f.photo, f.thickness)
        out.append(math.dist((f.photo[0]+dx, f.photo[1]+dy), f.bed))
    return out


def _left_out(found, model, tall):
    """Error at each mark when every reading of that bed position is left out."""
    return [_errors(_fit_terms([g for g in found if g.bed != f.bed], model, tall), [f])[0]
            for f in found]


def _rms(errors):
    return math.sqrt(fmean(e*e for e in errors))


def _choose(found, tall_allowed):
    """Simplest correction, unless a richer one clearly predicts left-out marks better."""
    places = len({f.bed for f in found})
    trials, best = {}, None

    def better(new, old):
        return old is None or (new[0] < .9*old[0] and new[0] < old[0]-.02)

    for tall in (False, True) if tall_allowed else (False,):
        own = None
        for model, need in MODELS.items():
            if places < need:
                continue
            try:
                errors = _left_out(found, model, tall)
            except AlignError:
                continue
            new = _rms(errors), model, tall, errors
            trials[model+(" + height" if tall else "")] = round(new[0], 4)
            if better(new, own):
                own = new
        if own and better(own, best):
            best = own
    if best is None:
        raise AlignError("The marks do not spread enough to fit a correction.")
    return best, trials


def fit(found, grid_id, *, max_error=MAX_ERROR_MM) -> BeamMap:
    """Fit the simplest correction the marks support. AlignError if they are not good enough.

    found may join several photos, including other thicknesses. Pass everything
    find_marks returned, so rejected marks are counted and reported.
    """
    if not isinstance(grid_id, str) or not grid_id:
        raise AlignError("The calibration needs the camera grid it was measured with.")
    found = list(found)
    rejected = [(f, f.reason) for f in found if f.photo is None]
    used = [f for f in found if f.photo is not None]

    def enough():
        if len({f.bed for f in used}) < MIN_MARKS:
            why = f" First problem, {rejected[0][0].name}: {rejected[0][1]}" if rejected else ""
            raise AlignError(f"Only {len(used)} usable marks were found. At least "
                             f"{MIN_MARKS} are needed.{why}")
        if len(rejected) > MAX_REJECTED*len(found):
            raise AlignError(f"{len(rejected)} of {len(found)} marks were rejected. First problem, "
                             f"{rejected[0][0].name}: {rejected[0][1]}")

    while True:
        enough()
        heights = sorted({f.thickness for f in used})
        groups = [len({f.bed for f in used if f.thickness == t}) for t in heights]
        several = heights[-1]-heights[0] >= .8 and sum(n >= MIN_MARKS for n in groups) >= 2
        (score, model, tall, errors), trials = _choose(used, several)
        worst = max(range(len(used)), key=errors.__getitem__)
        if errors[worst] <= max(.4, 5*median(errors)):
            break
        bad = used.pop(worst)
        rejected.append((bad, f"It disagrees with the other marks by {errors[worst]:.2f} mm."))
    xs, ys = zip(*(f.bed for f in used))
    if max(xs)-min(xs) < MIN_SPAN[0] or max(ys)-min(ys) < MIN_SPAN[1]:
        raise AlignError(f"The usable marks cover too little of the bed. They need "
                         f"{MIN_SPAN[0]:g} x {MIN_SPAN[1]:g} mm.")
    if max(errors) > max_error:
        raise AlignError(f"The marks do not agree well enough. A mark left out of the fit was "
                         f"{max(errors):.2f} mm off, the limit is {max_error:g} mm.")

    beam = BeamMap()
    beam.grid_id, beam.model, beam.trials = grid_id, model, trials
    beam._terms = _fit_terms(used, model, tall)
    beam._hull = tuple(_hull([f.photo for f in used]))
    beam.area = min(xs), min(ys), max(xs), max(ys)
    beam.thickness_range = heights[0], heights[-1]
    after, before = _errors(beam._terms, used), [math.dist(f.photo, f.bed) for f in used]
    beam.residuals = {"count": len(used), "rms": _rms(after), "max": max(after),
                      "left_out_rms": score, "left_out_max": max(errors),
                      "before_rms": _rms(before), "before_max": max(before)}
    beam.marks = [{"name": f.name, "bed": f.bed, "photo": f.photo, "thickness": f.thickness,
                   "left_out": round(e, 4)} for f, e in zip(used, errors)]
    beam.rejected = [{"name": f.name, "bed": f.bed, "thickness": f.thickness, "reason": why}
                     for f, why in rejected]
    beam.created = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    beam.calibrated, beam.reason = True, ""
    beam.height = _height_report(beam, several, tall, heights)
    beam._check()
    return beam


def _height_report(beam, several, tall, heights):
    if not several:
        return {"tested": False, "changes_error": None, "mm_per_mm": None,
                "text": f"Only {heights[0]:g} mm material was measured, so the effect of "
                        "thickness is unknown."}
    rate = 0.0
    if tall:
        low, high = heights[0], heights[-1]
        rate = max(math.dist(beam._displace(p, low), beam._displace(p, high))
                   for p in beam._hull)/(high-low)
    text = (f"Thickness changes the error by up to {rate:.2f} mm per mm. This is corrected."
            if tall else "Thickness made no measurable difference to the error.")
    return {"tested": True, "changes_error": tall, "mm_per_mm": round(rate, 3), "text": text}
