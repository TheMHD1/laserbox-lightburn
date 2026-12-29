"""Check a frozen image of the printed target without changing machine calibration."""
from __future__ import annotations

import math

from ..camera import CameraError

MARKS = ((0,0), (1,0), (1,1), (0,1), (.20,.30), (.75,.35), (.45,.80))


def assess(grid, params):
    if not isinstance(params, dict) or params.get("grid_id") != grid.grid_id:
        raise ValueError("Use the current camera grid.")
    marks = params.get("points")
    if not isinstance(marks, list) or len(marks) != len(MARKS):
        raise ValueError("Mark the centres of A through G in order.")
    width, height, tolerance = (params.get(k) for k in ("width", "height", "tolerance"))
    if not all(type(v) in (float, int) and 0 < v <= 500 for v in (width, height, tolerance)):
        raise ValueError("Provide measured dimensions and a positive tolerance.")
    if not (170 <= width <= 190 and 110 <= height <= 130):
        raise ValueError("Check sheet scale and measure the two spans again.")
    measurements = []
    for pixel, (x,y) in zip(marks, MARKS):
        if not isinstance(pixel, list) or len(pixel) != 2:
            raise ValueError("Expected image coordinate pairs.")
        grid.pixel_to_grid(*pixel)
        measurements.append({"pixel": pixel, "mm": [x*width, y*height]})
    proof = {"grid_id": grid.grid_id, "image_size": list(grid.image_size),
             "plane": "Frozen printed target. Relative to A, positive X toward B and Y toward D.",
             "max_error_mm": tolerance, "anchors": measurements[:4], "checks": measurements[4:]}
    # Derive an unconstrained residual report even when tolerance is exceeded.
    plane = grid.with_anchors(dict(proof, max_error_mm=1e6))
    checks = [round(math.dist(plane.pixel_to_mm(*r["pixel"]), r["mm"]), 4) for r in measurements[4:]]
    within = max(plane.fit_mm["max"],plane.check_mm["max"]) <= tolerance
    result = {"within_tolerance": within, "anchor_stats": plane.fit_mm,
              "check_stats": plane.check_mm, "residuals": checks,
              "relative_mm": None}
    if not within:
        result["failed_observation"]=proof
    if within:
        result["record"] = proof
        point = params.get("inspect")
        if isinstance(point, list) and len(point) == 2:
            try:
                result["relative_mm"] = plane.pixel_to_mm(*point)
            except CameraError:
                pass
    return result
