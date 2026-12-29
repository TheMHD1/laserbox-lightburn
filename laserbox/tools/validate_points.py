#!/usr/bin/env python3
"""Check the geometry of a Laserbox pixel grid without changing calibration."""
import argparse
import hashlib
import json
import math
from pathlib import Path


def validate_grid(data, *, image_size=None):
    if not isinstance(data, dict):
        raise ValueError("expected a calibration object")
    points = data.get("points")
    if not isinstance(points, list) or len(points) != 30 or any(
        not isinstance(row, list) or len(row) != 50 for row in points
    ):
        raise ValueError("expected a 30x50 grid")
    kind = data.get("type")
    if kind not in ("first", "second", None):
        raise ValueError("unsupported grid type")
    # The archived factory capture lacks the type field. Infer orientation
    # for geometry checks only.
    flat = [p for row in points for p in row]
    for p in flat:
        if not isinstance(p, dict) or not all(
            type(p.get(k)) in (float, int) and abs(p[k]) < 1e9 for k in ("x", "y")
        ):
            raise ValueError("invalid pixel coordinate")
        if image_size and not (0 <= p["x"] < image_size[0] and 0 <= p["y"] < image_size[1]):
            raise ValueError("pixel outside camera frame")
    direction = -1 if points[1][0]["y"] < points[0][0]["y"] else 1
    if kind and direction != {"first": -1, "second": 1}[kind]:
        raise ValueError("grid type and row orientation disagree")
    for row in points:
        if any(q["x"] <= p["x"] for p, q in zip(row, row[1:])):
            raise ValueError("grid X is not increasing")
    for top, bottom in zip(points, points[1:]):
        if any((q["y"] - p["y"]) * direction <= 0 for p, q in zip(top, bottom)):
            raise ValueError("grid Y is not monotonic")
        for i in range(49):
            quad = [top[i], top[i+1], bottom[i+1], bottom[i]]
            # A bilinear cell can fold away from the upper left corner.
            for j, p in enumerate(quad):
                q, r = quad[(j+1) % 4], quad[j-1]
                det = (q["x"]-p["x"])*(r["y"]-p["y"]) - (q["y"]-p["y"])*(r["x"]-p["x"])
                if not math.isfinite(det) or det * direction <= 0:
                    raise ValueError("folded or degenerate cell")
    report = {k: data.get(k) for k in ("type", "focus", "focusOffset", "offsetX", "offsetY")}
    for k in ("x", "y"):
        values = [p[k] for p in flat]
        report[k + "_range"] = [min(values), max(values)]
    return dict(report, rows=30, cols=50, cell_orientation=direction, monotonic=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    raw = parser.parse_args().path.read_bytes()
    try:
        report = validate_grid(json.loads(raw))
    except ValueError as exc:
        parser.error(str(exc))
    report["sha256"] = hashlib.sha256(raw).hexdigest()
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
