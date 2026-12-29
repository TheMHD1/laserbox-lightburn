"""Compare local printed-target checks in memory. No placement or settings output."""
from __future__ import annotations

from collections import defaultdict
from itertools import combinations
import math

from ..grid_camera import COLS, ROWS, GridCamera
from .sheet import MARKS

MAX_SHEETS = 24
MATCH_PX = 3
_PLANE = "Frozen printed target. Relative to A, positive X toward B and Y toward D."
_REGIONS = tuple(f"{y} {x}" for y in ("top", "middle", "bottom")
                 for x in ("left", "centre", "right"))


def _region(col, row):
    x = min(2, int(3 * col / (COLS - 1)))
    y = min(2, int(3 * row / (ROWS - 1)))
    return _REGIONS[3 * y + x]


def _validate(grid, row):
    if not isinstance(row, dict) or row.keys() != {"height_mm", "record"}:
        raise ValueError("Provide height_mm and the saved record object.")
    height, record = row["height_mm"], row["record"]
    if type(height) not in (int, float) or not 0 <= height <= 21:
        raise ValueError("Enter the surface height from 0 to 21 mm.")
    if not isinstance(record, dict) or record.get("grid_id") != grid.grid_id:
        raise ValueError("Use a sheet saved against the current camera grid.")
    size = record.get("image_size")
    if size != list(grid.image_size) or any(type(s) is not int for s in size):
        raise ValueError("The raw image size must match the camera grid.")
    if record.get("plane") != _PLANE:
        raise ValueError("Use the original Connect printed target with A as the datum.")
    tolerance = record.get("max_error_mm")
    if type(tolerance) not in (int, float) or not 0 < tolerance <= 500:
        raise ValueError("Invalid sheet tolerance.")
    anchors, checks = record.get("anchors"), record.get("checks")
    if not (isinstance(anchors, list) and len(anchors) == 4
            and isinstance(checks, list) and len(checks) == 3):
        raise ValueError("Expected four anchors A–D and three checks E–G.")
    marks = anchors + checks
    for mark in marks:
        if not isinstance(mark, dict):
            raise ValueError("Expected a marked point.")
        for key in ("pixel", "mm"):
            pair = mark.get(key)
            if not (isinstance(pair, list) and len(pair) == 2
                    and all(type(v) in (int, float) and 0 <= v < 1e9 for v in pair)):
                raise ValueError("Each mark needs finite pixel and mm pairs.")
    width, span = anchors[1]["mm"][0], anchors[3]["mm"][1]
    if not (170 <= width <= 190 and 110 <= span <= 130):
        raise ValueError("Check the measured spans A–B and A–D.")
    for mark, (x, y) in zip(marks, MARKS):
        if math.dist(mark["mm"], (x * width, y * span)) > 1e-8:
            raise ValueError("The A–G coordinates disagree with the printed target geometry.")
    pixels = tuple(tuple(m["pixel"]) for m in marks)
    # Connect uses raw sensor orientation. Rotating a sheet preserves the
    # clockwise corner order, while a crossed or reflected target does not.
    corners = [grid.pixel_to_grid(*p) for p in pixels[:4]]
    for i, (x, y) in enumerate(corners):
        a, b = corners[i - 1], corners[(i + 1) % 4]
        if (x - a[0]) * (b[1] - y) <= (y - a[1]) * (b[0] - x):
            raise ValueError("Check the corner order A–D in the raw image.")
    return (width, span), pixels


def _measure(grid, row, index):
    record = row["record"]
    tolerance = record["max_error_mm"]
    # As in sheet.assess, retain observations over the chosen tolerance.
    # AnchoredCamera validates all pixels, distinct marks and hull containment.
    plane = grid.with_anchors(dict(record, max_error_mm=1e6))
    checks = []
    for letter, mark in zip("EFG", record["checks"]):
        pixel = mark["pixel"]
        x, y = plane.pixel_to_mm(*pixel)
        dx, dy = x - mark["mm"][0], y - mark["mm"][1]
        checks.append(dict(mark=letter, region=_region(*grid.pixel_to_grid(*pixel)),
                           dx_mm=dx, dy_mm=dy, error_mm=math.hypot(dx, dy)))
    anchor_max = plane.fit_mm["max"]
    return dict(index=index, height_mm=row["height_mm"], duplicate_of=None, checks=checks,
                anchor_max_mm=anchor_max, max_mm=plane.check_mm["max"], rms_mm=plane.check_mm["rms"],
                tolerance_mm=tolerance, within_tolerance=max(anchor_max, plane.check_mm["max"]) <= tolerance)


def _stats(errors):
    return dict(check_count=len(errors), max_mm=max(errors),
                rms_mm=math.sqrt(math.fsum(e * e for e in errors) / len(errors)))


def _summary(sheets):
    regions = defaultdict(list)
    for sheet in sheets:
        for check in sheet["checks"]:
            regions[check["region"]].append(check["error_mm"])
    by_region = [dict(region=name, **_stats(regions[name])) for name in _REGIONS if name in regions]
    return dict(sheet_count=len(sheets), anchor_max_mm=max(s["anchor_max_mm"] for s in sheets),
                exceeded_count=sum(not s["within_tolerance"] for s in sheets), by_region=by_region,
                **_stats([v for values in regions.values() for v in values]))


def _repeatability(sheets, corners):
    # Compare like marks only. Half the mean squared difference estimates
    # the sum of X and Y variances for repeats at a common pose.
    squared = []
    for a, b in combinations(sheets, 2):
        if any(math.dist(p, q) > MATCH_PX for p, q in zip(corners[a["index"]], corners[b["index"]])):
            continue
        for u, v in zip(a["checks"], b["checks"]):
            squared.append((u["dx_mm"] - v["dx_mm"]) ** 2 + (u["dy_mm"] - v["dy_mm"]) ** 2)
    return dict(repeat_pairs=len(squared) // 3,
                repeat_sd_mm=math.sqrt(math.fsum(squared) / (2 * len(squared))) if squared else None)


def review_sheets(grid: GridCamera, data: dict) -> dict:
    """Recompute the E–G residuals from 1–24 Connect sheet downloads."""
    if not isinstance(data, dict) or data.keys() != {"sheets"}:
        raise ValueError("Expected a sheets array.")
    rows = data["sheets"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_SHEETS:
        raise ValueError(f"Provide 1 to {MAX_SHEETS} sheets.")
    spans = None
    sheets, unique, corners = [], {}, {}
    groups = defaultdict(list)
    for index, row in enumerate(rows, 1):
        try:
            dims, pixels = _validate(grid, row)
            if spans is not None and dims != spans:
                raise ValueError("Use the same measured target spans throughout the comparison.")
            spans = dims
            sheet = _measure(grid, row, index)
            if pixels in unique:
                first = unique[pixels]
                if any(first[key] != sheet[key] for key in ("height_mm", "tolerance_mm")):
                    raise ValueError("Identical clicks have conflicting heights or tolerances.")
                sheet["duplicate_of"] = first["index"]
            else:
                unique[pixels] = sheet
                corners[index] = pixels[:4]
                groups[sheet["height_mm"]].append(sheet)
            sheets.append(sheet)
        except ValueError as exc:
            raise ValueError(f"Sheet {index} · {exc}") from exc

    summary = _summary(unique.values())
    by_height = [dict(height_mm=height, **_summary(group), **_repeatability(group, corners))
                 for height, group in sorted(groups.items())]
    duplicates = len(rows) - len(unique)
    findings = [
        "E–G check a separate A–D fit on each sheet. A common shift, rotation or scale can disappear in the fit.",
        "Regions follow the raw grid. Results apply only at the sampled marks and entered heights. "
        "They give no bound elsewhere or between heights.",
        "Older Connect versions saved only passing sheets. Any selected files may omit failed observations. Saved files cannot establish a pass rate.",
    ]
    if duplicates:
        findings.append(f"Excluded {duplicates} exact copies of seven clicks from the statistics.")
    if summary["exceeded_count"]:
        findings.append("At least one anchor or check exceeds its sheet tolerance. Review the print and clicks.")
    if len({s["tolerance_mm"] for s in unique.values()}) > 1:
        findings.append("Tolerances differ across sheets. Compare measured errors directly.")
    if len(by_height) == 1:
        findings.append("Only one surface height was sampled.")
    else:
        findings.append("Different placements and print or click errors can obscure any height effect. "
                        "Compare the same regions across heights.")
    if any(h["repeat_pairs"] == 0 for h in by_height):
        findings.append("For a repeat estimate, take distinct captures at the same height "
                        f"with each corner within {MATCH_PX} raw pixels of its counterpart.")
    if any(h["repeat_pairs"] for h in by_height):
        findings.append("Repeat scatter compares signed errors at matching marks. "
                        "The files cannot establish independent captures or instrument accuracy.")
    findings.append("Printed sheet distances describe the sampled sheet only.")
    return dict(grid_id=grid.grid_id, image_size=list(grid.image_size), span_mm=list(spans),
                sheets=sheets, duplicate_count=duplicates, by_height=by_height, findings=findings,
                **summary)
