"""Offline geometry helpers for Laserbox jobs.

These helpers do not send motion. They validate LightBurn paths, generate a
laser-disabled frame path, and provide explicit rotary coordinate transforms.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Iterable, Sequence

from .parser import GCodeCommand, GCodeParseError, parse_line


class GeometryError(ValueError):
    """Raised when a job cannot be represented by a configured geometry."""


@dataclass(frozen=True)
class Point2D:
    x: float
    y: float


@dataclass(frozen=True)
class Rect:
    xmin: float
    ymin: float
    xmax: float
    ymax: float

    def __post_init__(self) -> None:
        values = (self.xmin, self.ymin, self.xmax, self.ymax)
        if not all(math.isfinite(value) for value in values):
            raise GeometryError("rectangle coordinates must be finite")
        if self.xmax <= self.xmin or self.ymax <= self.ymin:
            raise GeometryError("rectangle must have positive width and height")

    def expanded(self, margin: float) -> "Rect":
        if not math.isfinite(margin) or margin < 0:
            raise GeometryError("overscan margin must be finite and non-negative")
        return Rect(self.xmin - margin, self.ymin - margin, self.xmax + margin, self.ymax + margin)

    def contains(self, point: Point2D, *, epsilon: float = 1e-9) -> bool:
        return (
            self.xmin - epsilon <= point.x <= self.xmax + epsilon
            and self.ymin - epsilon <= point.y <= self.ymax + epsilon
        )


@dataclass(frozen=True)
class MotionBounds:
    workspace: Rect
    overscan_margin: float = 0.0

    @property
    def allowed(self) -> Rect:
        return self.workspace.expanded(self.overscan_margin)

    def validate_points(self, points: Iterable[Point2D]) -> None:
        for index, point in enumerate(points, start=1):
            if not self.allowed.contains(point):
                raise GeometryError(
                    f"motion point {index} ({point.x:g}, {point.y:g}) exceeds allowed bounds"
                )


@dataclass(frozen=True)
class FramePlan:
    commands: tuple[str, ...]
    bounds: Rect


def frame_plan(bounds: Rect, *, feed: float = 1000.0) -> FramePlan:
    """Generate a laser-disabled rectangular frame as G-code lines."""
    if not math.isfinite(feed) or feed <= 0:
        raise GeometryError("frame feed must be positive and finite")
    commands = (
        "M5",
        f"G0 X{bounds.xmin:g} Y{bounds.ymin:g}",
        f"G1 X{bounds.xmax:g} Y{bounds.ymin:g} F{feed:g} S0",
        f"G1 X{bounds.xmax:g} Y{bounds.ymax:g} F{feed:g} S0",
        f"G1 X{bounds.xmin:g} Y{bounds.ymax:g} F{feed:g} S0",
        f"G1 X{bounds.xmin:g} Y{bounds.ymin:g} F{feed:g} S0",
        "M5",
    )
    return FramePlan(commands, bounds)


def extract_xy_path(lines: Iterable[str]) -> tuple[Point2D, ...]:
    """Extract absolute XY positions from a strict G-code stream.

    The bridge profile uses absolute coordinates. Lines without XY words keep
    the current point. Relative-coordinate and unsupported commands are
    rejected by the parser before geometry validation.
    """
    x = 0.0
    y = 0.0
    points: list[Point2D] = []
    for line_number, line in enumerate(lines, start=1):
        parsed = parse_line(line, line_number)
        if parsed is None:
            continue
        if not isinstance(parsed, GCodeCommand):
            continue
        if parsed.code not in {"G0", "G1"}:
            continue
        if "X" in parsed.words:
            x = parsed.words["X"]
        if "Y" in parsed.words:
            y = parsed.words["Y"]
        points.append(Point2D(x, y))
    return tuple(points)


@dataclass(frozen=True)
class RotaryTransform:
    """Map planar Y distance to a rotary angle.

    ``circumference_mm`` describes the material circumference. A LightBurn
    Y-distance becomes an angular position around the cylinder. The returned
    coordinates are ``(x_mm, angle_degrees)`` as a planning transform.
    """

    circumference_mm: float
    y_origin_mm: float = 0.0
    angle_origin_deg: float = 0.0
    reverse: bool = False

    def __post_init__(self) -> None:
        if not math.isfinite(self.circumference_mm) or self.circumference_mm <= 0:
            raise GeometryError("rotary circumference must be positive and finite")
        if not math.isfinite(self.y_origin_mm) or not math.isfinite(self.angle_origin_deg):
            raise GeometryError("rotary origins must be finite")

    def forward(self, x_mm: float, y_mm: float) -> Point2D:
        delta = (y_mm - self.y_origin_mm) * 360.0 / self.circumference_mm
        if self.reverse:
            delta = -delta
        return Point2D(x_mm, self.angle_origin_deg + delta)

    def inverse(self, x_mm: float, angle_deg: float) -> Point2D:
        delta = angle_deg - self.angle_origin_deg
        if self.reverse:
            delta = -delta
        return Point2D(x_mm, self.y_origin_mm + delta * self.circumference_mm / 360.0)


@dataclass(frozen=True)
class FocusProfile:
    """Planning profile for fixed, manual, or autofocus operation."""

    mode: str = "disabled"
    focus_constant_mm: float = 21.0
    min_material_mm: float = 0.0
    max_material_mm: float = 22.0

    def __post_init__(self) -> None:
        if self.mode not in {"disabled", "manual", "autofocus"}:
            raise GeometryError("focus mode must be disabled, manual, or autofocus")
        if not all(math.isfinite(value) for value in (self.focus_constant_mm, self.min_material_mm, self.max_material_mm)):
            raise GeometryError("focus profile values must be finite")
        if self.max_material_mm < self.min_material_mm:
            raise GeometryError("focus material range is invalid")

    def manual_command(self, material_thickness_mm: float) -> str:
        if self.mode != "manual":
            raise GeometryError("manual focus is disabled for this profile")
        if not self.min_material_mm <= material_thickness_mm <= self.max_material_mm:
            raise GeometryError("material thickness is outside the focus profile")
        value = self.focus_constant_mm - material_thickness_mm
        return f"G0 Z-{value:g}"
