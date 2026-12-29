"""Offline Laserbox active-mesh interpolation. Grid units have no assumed scale."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Sequence

from .camera import AffineCalibration, CameraError
from .geometry import Point2D

Pair = tuple[float, float]
ROWS, COLS = 30, 50
DEFAULT_SIZE = (2592, 1944)


def _number(value: object) -> float:
    if type(value) not in (int, float) or not -1e9 < value < 1e9:
        raise CameraError("expected a finite coordinate of magnitude below 1e9")
    return float(value)


def _pair(value: object) -> Pair:
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise CameraError("expected a coordinate pair")
    return _number(value[0]), _number(value[1])


def _cross(a: Pair, b: Pair, p: Pair) -> float:
    return (b[0]-a[0]) * (p[1]-a[1]) - (b[1]-a[1]) * (p[0]-a[0])


def _mix(a: Pair, b: Pair, t: float) -> Pair:
    return a[0] + (b[0]-a[0])*t, a[1] + (b[1]-a[1])*t


def _inside(polygon: Sequence[Pair], p: Pair) -> bool:
    return all(_cross(a, b, p) >= -1e-9 for a, b in zip(polygon, (*polygon[1:], polygon[0])))


def _stats(errors: list[float]) -> dict:
    return {"count": len(errors), "max": max(errors),
            "rms": math.sqrt(math.fsum(e*e for e in errors) / len(errors))}


class GridCamera:
    """Piecewise bilinear active mesh. Pairs are always (column, row) or (x, y)."""

    @classmethod
    def load(cls, path: str | Path, *, image_size=DEFAULT_SIZE) -> GridCamera:
        try:
            data = json.loads(Path(path).read_bytes())
        except ValueError as exc:
            raise CameraError("invalid grid JSON") from exc
        return cls.from_dict(data, image_size=image_size)

    @classmethod
    def from_dict(cls, data: dict, *, image_size=DEFAULT_SIZE) -> GridCamera:
        return cls(data, image_size=image_size)

    def __init__(self, data: dict, *, image_size=DEFAULT_SIZE):
        if not (isinstance(image_size, (list, tuple)) and len(image_size) == 2
                and all(type(i) is int and 0 < i < 1e9 for i in image_size)):
            raise CameraError("expected positive integer frame width and height")
        self.image_size = tuple(image_size)
        if not isinstance(data, dict) or data.get("type") != "second":
            raise CameraError("expected active grid of type second")
        # Only the separate desktop projection model uses this metadata.
        # A missing focus leaves the raw interpolation functions usable.
        self.focus = data.get("focus")
        rows = data.get("points")
        if not (isinstance(rows, list) and len(rows) == ROWS
                and all(isinstance(row, list) and len(row) == COLS for row in rows)):
            raise CameraError("expected a 30x50 grid")

        def node(item: dict) -> Pair:
            if not isinstance(item, dict):
                raise CameraError("invalid grid node")
            return self._pixel(item.get("x"), item.get("y"))

        self.points = tuple(tuple(node(p) for p in row) for row in rows)
        try:
            encoded = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except (ValueError, TypeError) as exc:
            raise CameraError("invalid grid metadata") from exc
        self.grid_id = hashlib.sha256(encoded.encode("ascii")).hexdigest()
        self._bins: dict[tuple[int, int], list] = {}
        for j, (top, bottom) in enumerate(zip(self.points, self.points[1:])):
            for i in range(COLS-1):
                a, b, c, d = top[i], top[i+1], bottom[i+1], bottom[i]
                quad = (a, b, c, d)
                if not (a[0] < b[0] and d[0] < c[0] and a[1] < d[1] and b[1] < c[1]):
                    raise CameraError(f"non-monotone grid at {i}, {j}")
                # The Jacobian determinant is affine within a bilinear cell.
                # All four corners must preserve orientation, including the far corner.
                if any(_cross(p, quad[(k+1)%4], quad[k-1]) <= 1e-8
                       for k, p in enumerate(quad)):
                    raise CameraError(f"folded or degenerate grid at {i}, {j}")
                xs, ys = zip(*(self._bin(x, y) for x, y in quad))
                for bx in range(min(xs), max(xs)+1):
                    for by in range(min(ys), max(ys)+1):
                        self._bins.setdefault((bx, by), []).append((i, j, quad))

    def _bin(self, x: float, y: float) -> tuple[int, int]:
        return int(x * COLS / self.image_size[0]), int(y * ROWS / self.image_size[1])

    def _pixel(self, x: float, y: float) -> Pair:
        x, y = _number(x), _number(y)
        if not (0 <= x < self.image_size[0] and 0 <= y < self.image_size[1]):
            raise CameraError("pixel outside raw frame")
        return x, y

    def grid_to_pixel(self, col: float, row: float) -> Pair:
        col, row = _number(col), _number(row)
        if not (0 <= col <= COLS-1 and 0 <= row <= ROWS-1):
            raise CameraError("outside calibrated grid")
        i, j = min(int(col), COLS-2), min(int(row), ROWS-2)
        top, bottom = self.points[j], self.points[j+1]
        u, v = col-i, row-j
        return _mix(_mix(top[i], top[i+1], u), _mix(bottom[i], bottom[i+1], u), v)

    def pixel_to_grid(self, x: float, y: float) -> Pair:
        point = self._pixel(x, y)
        for i, j, quad in self._bins.get(self._bin(*point), ()):
            if not _inside(quad, point):
                continue
            a, b, c, d = quad
            # Each constant-v segment joins the left and right edges. The
            # unique containing segment is bracketed even on trapezoid edges.
            low, high = 0.0, 1.0
            for _ in range(48):
                v = (low + high) / 2
                left, right = _mix(a, d, v), _mix(b, c, v)
                if _cross(left, right, point) > 0:
                    low = v
                else:
                    high = v
            dx, dy = right[0]-left[0], right[1]-left[1]
            u = ((x-left[0])*dx + (y-left[1])*dy) / (dx*dx + dy*dy)
            result = (i + max(0.0, min(1.0, u)), j + v)
            if math.dist(self.grid_to_pixel(*result), point) <= 1e-7:
                return result
        raise CameraError("pixel outside calibrated mesh")

    def verify(self) -> dict:
        """Report numerical closure and leave-one-out interpolation in raw pixels."""
        grid_errors, pixel_errors, holdouts = [], [], []

        def check(col, row, pixel):
            result = self.pixel_to_grid(*pixel)
            grid_errors.append(math.dist(result, (col, row)))
            pixel_errors.append(math.dist(self.grid_to_pixel(*result), pixel))

        for j, row in enumerate(self.points):
            for i, point in enumerate(row):
                check(i, j, point)
                if i < COLS-1 and j < ROWS-1:
                    check(i+.37, j+.61, self.grid_to_pixel(i+.37, j+.61))
                if 0 < i < COLS-1 and 0 < j < ROWS-1:
                    # Predict without the node under test, using the four
                    # diagonally adjacent nodes of the double-width cell.
                    top, bottom = self.points[j-1], self.points[j+1]
                    prediction = _mix(_mix(top[i-1], top[i+1], .5),
                                      _mix(bottom[i-1], bottom[i+1], .5), .5)
                    holdouts.append(math.dist(prediction, point))
        return {"grid_id": self.grid_id, "image_size": list(self.image_size),
                "rows": ROWS, "cols": COLS, "cells": (ROWS-1)*(COLS-1),
                "round_trip_grid_units": _stats(grid_errors),
                "round_trip_px": _stats(pixel_errors),
                "interior_holdout_px": _stats(holdouts)}

    def with_anchors(self, measurements: dict) -> AnchoredCamera:
        return AnchoredCamera(self, measurements)


def _hull(points: list[Pair]) -> list[Pair]:
    """Monotone chain, dropping collinear interior points."""
    def chain(ordered):
        result = []
        for p in ordered:
            while len(result) >= 2 and _cross(result[-2], result[-1], p) <= 1e-9:
                result.pop()
            result.append(p)
        return result[:-1]

    ordered = sorted(points)
    hull = chain(ordered) + chain(reversed(ordered))
    if len(hull) < 3:
        raise CameraError("need at least three non-collinear measurements per set")
    return hull


class AnchoredCamera:
    """Affine grid-to-plane fit. Reject extrapolation and require independent checks."""

    def __init__(self, camera: GridCamera, measurements: dict):
        self.camera = camera
        if not (isinstance(measurements, dict) and measurements.get("grid_id") == camera.grid_id
                and measurements.get("image_size") == list(camera.image_size)):
            raise CameraError("anchor measurements must match the calibration and image size")
        self.plane = measurements.get("plane")
        if not isinstance(self.plane, str) or not self.plane.strip():
            raise CameraError("describe the measured plane and datum")
        tolerance = _number(measurements.get("max_error_mm"))
        if tolerance <= 0:
            raise CameraError("expected positive max_error_mm")
        pixels, targets = set(), set()

        def mark_set(key):
            items = measurements.get(key)
            if not isinstance(items, list) or len(items) < 3:
                raise CameraError(f"at least three {key} required")
            grid, mm = [], []
            for item in items:
                if not isinstance(item, dict):
                    raise CameraError(f"invalid {key}")
                pixel, target = _pair(item.get("pixel")), _pair(item.get("mm"))
                if pixel in pixels or target in targets:
                    raise CameraError("anchors and checks must be distinct")
                pixels.add(pixel)
                targets.add(target)
                grid.append(camera.pixel_to_grid(*pixel))
                mm.append(target)
            _hull(mm)
            _hull(grid)
            return grid, mm

        source, target = mark_set("anchors")
        checks, expected = mark_set("checks")
        self._domain = _hull(source)
        self._fit = AffineCalibration.from_points([Point2D(*p) for p in source],
                                                  [Point2D(*p) for p in target])
        t = self._fit
        self._det = t.a*t.e - t.b*t.d
        if not math.isfinite(self._det) or abs(self._det) < 1e-12:
            raise CameraError("singular grid-to-plane fit")

        def residuals(grid, mm):
            return _stats([math.dist(self._project(p), q) for p, q in zip(grid, mm)])

        self.fit_mm = residuals(source, target)
        self.check_mm = residuals(checks, expected)
        if max(self.fit_mm["max"], self.check_mm["max"]) > tolerance:
            raise CameraError(
                f"error exceeds max_error_mm {tolerance:g} "
                f"(anchor max {self.fit_mm['max']:.6g}, independent max {self.check_mm['max']:.6g})"
            )

    def _project(self, grid: Pair) -> Pair:
        if not _inside(self._domain, grid):
            raise CameraError("outside measured anchor region")
        result = self._fit.project(Point2D(*grid))
        return _number(result.x), _number(result.y)

    def pixel_to_mm(self, x: float, y: float) -> Pair:
        return self._project(self.camera.pixel_to_grid(x, y))

    def mm_to_pixel(self, x: float, y: float) -> Pair:
        t = self._fit
        dx, dy = _number(x)-t.c, _number(y)-t.f
        col = (t.e*dx - t.b*dy) / self._det
        row = (t.a*dy - t.d*dx) / self._det
        if not _inside(self._domain, (col, row)):
            raise CameraError("outside measured anchor region")
        # Undo floating-point drift at the outermost nodes only.
        return self.camera.grid_to_pixel(max(0., min(COLS-1., col)), max(0., min(ROWS-1., row)))
