"""Offline camera endpoint and calibration helpers."""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Sequence

from .geometry import Point2D


class CameraError(ValueError):
    """Raised when camera calibration data is invalid."""


@dataclass(frozen=True)
class CameraEndpoint:
    host: str = "201.234.3.1"
    port: int = 8329
    snapshot_path: str = "/snap?stream=0"

    @property
    def snapshot_url(self) -> str:
        return f"http://{self.host}:{self.port}{self.snapshot_path}"


@dataclass(frozen=True)
class AffineCalibration:
    """Map camera pixels to machine coordinates using an affine transform."""

    a: float
    b: float
    c: float
    d: float
    e: float
    f: float

    def project(self, pixel: Point2D) -> Point2D:
        return Point2D(self.a * pixel.x + self.b * pixel.y + self.c, self.d * pixel.x + self.e * pixel.y + self.f)

    @classmethod
    def from_points(cls, pixels: Sequence[Point2D], machine: Sequence[Point2D]) -> "AffineCalibration":
        if len(pixels) != len(machine) or len(pixels) < 3:
            raise CameraError("at least three paired camera and machine points are required")
        # Solve the least-squares normal equations for six affine coefficients.
        matrix = [[0.0] * 7 for _ in range(6)]
        for source, target in zip(pixels, machine):
            equations = [
                ([source.x, source.y, 1.0, 0.0, 0.0, 0.0], target.x),
                ([0.0, 0.0, 0.0, source.x, source.y, 1.0], target.y),
            ]
            for vector, value in equations:
                for i in range(6):
                    for j in range(6):
                        matrix[i][j] += vector[i] * vector[j]
                    matrix[i][6] += vector[i] * value
        coefficients = _solve(matrix)
        return cls(*coefficients)


def _solve(matrix: list[list[float]]) -> list[float]:
    size = len(matrix)
    for column in range(size):
        pivot = max(range(column, size), key=lambda row: abs(matrix[row][column]))
        if abs(matrix[pivot][column]) < 1e-12:
            raise CameraError("camera calibration points are degenerate")
        matrix[column], matrix[pivot] = matrix[pivot], matrix[column]
        scale = matrix[column][column]
        matrix[column] = [value / scale for value in matrix[column]]
        for row in range(size):
            if row == column:
                continue
            factor = matrix[row][column]
            if factor:
                matrix[row] = [a - factor * b for a, b in zip(matrix[row], matrix[column])]
    result = [matrix[index][size] for index in range(size)]
    if not all(math.isfinite(value) for value in result):
        raise CameraError("camera calibration produced non-finite coefficients")
    return result
