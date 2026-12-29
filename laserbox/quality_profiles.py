"""Pure, deterministic quality profiles and LightBurn job planning.

A profile is bound to both a machine identity and a calibration manifest hash.
That binding is checked before a job is accepted, including frame-only jobs.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from typing import Any, Iterable, Mapping

from .parser import GCodeCommand, ModalControl, parse_line


class QualityProfileError(ValueError):
    """A profile or job cannot be planned."""


MODES = frozenset({"vector", "raster", "frame"})


def _finite(value: Any, name: str, *, minimum: float | None = None) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise QualityProfileError(f"{name} must be numeric") from exc
    if not math.isfinite(number):
        raise QualityProfileError(f"{name} must be finite")
    if minimum is not None and number < minimum:
        raise QualityProfileError(f"{name} must be at least {minimum:g}")
    return number


def _required_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise QualityProfileError(f"{name} must be a non-empty string")
    return value.strip()


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class QualityProfile:
    """A machine and calibration-bound planning profile.

    The default geometry follows the imported Laserbox profile.  Capabilities
    are deliberately empty unless explicitly enabled by the caller.  A profile
    with ``mode='raster'`` therefore remains disabled by default.
    """

    name: str
    machine_identity_hash: str
    calibration_hash: str
    mode: str = "vector"
    width_mm: float = 500.0
    height_mm: float = 300.0
    mirror_y: bool = True
    z_enabled: bool = False
    units: str = "mm"
    absolute: bool = True
    power_scale: float = 1000.0
    max_power: float = 1000.0
    max_feed: float | None = None
    margin_mm: float = 0.0
    overscan_mm: float = 0.0
    frame_feed: float = 1000.0
    capabilities: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _required_text(self.name, "name"))
        object.__setattr__(self, "machine_identity_hash", _required_text(self.machine_identity_hash, "machine_identity_hash"))
        object.__setattr__(self, "calibration_hash", _required_text(self.calibration_hash, "calibration_hash"))
        if self.mode not in MODES:
            raise QualityProfileError(f"mode must be one of {sorted(MODES)}")
        if self.units != "mm":
            raise QualityProfileError("only millimetre units are supported")
        if not self.absolute:
            raise QualityProfileError("relative coordinates are disabled")
        for field_name in ("width_mm", "height_mm"):
            object.__setattr__(self, field_name, _finite(getattr(self, field_name), field_name, minimum=0.000001))
        for field_name in ("power_scale", "max_power", "frame_feed"):
            object.__setattr__(self, field_name, _finite(getattr(self, field_name), field_name, minimum=0.000001))
        if self.max_power > self.power_scale:
            raise QualityProfileError("max_power cannot exceed power_scale")
        for field_name in ("margin_mm", "overscan_mm"):
            object.__setattr__(self, field_name, _finite(getattr(self, field_name), field_name, minimum=0.0))
        if self.margin_mm * 2 >= min(self.width_mm, self.height_mm):
            raise QualityProfileError("margin leaves no usable workspace")
        if self.max_feed is not None:
            object.__setattr__(self, "max_feed", _finite(self.max_feed, "max_feed", minimum=0.000001))
        if self.overscan_mm and "overscan" not in self.capabilities:
            raise QualityProfileError("overscan capability is disabled")
        if "z" in self.capabilities and not self.z_enabled:
            raise QualityProfileError("z capability cannot be enabled while z_enabled is false")
        object.__setattr__(self, "capabilities", frozenset(str(x) for x in self.capabilities))

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "QualityProfile":
        if not isinstance(value, Mapping):
            raise QualityProfileError("profile must be an object")
        data = dict(value)
        if "machine_identity_hash" not in data:
            data["machine_identity_hash"] = data.pop("identity_hash", data.get("machine_identity", ""))
        if "calibration_hash" not in data:
            data["calibration_hash"] = data.pop("calibration_manifest_hash", data.get("calibration", ""))
        if "capabilities" in data:
            data["capabilities"] = frozenset(data["capabilities"])
        return cls(**data)

    def to_dict(self) -> dict[str, Any]:
        return {
            "absolute": self.absolute,
            "calibration_hash": self.calibration_hash,
            "capabilities": sorted(self.capabilities),
            "frame_feed": self.frame_feed,
            "height_mm": self.height_mm,
            "machine_identity_hash": self.machine_identity_hash,
            "margin_mm": self.margin_mm,
            "max_feed": self.max_feed,
            "max_power": self.max_power,
            "mirror_y": self.mirror_y,
            "mode": self.mode,
            "name": self.name,
            "overscan_mm": self.overscan_mm,
            "power_scale": self.power_scale,
            "units": self.units,
            "width_mm": self.width_mm,
            "z_enabled": self.z_enabled,
        }

    @property
    def digest(self) -> str:
        return _digest(self.to_dict())


@dataclass(frozen=True)
class PlannedJob:
    profile: QualityProfile
    mode: str
    source_lines: tuple[str, ...]
    planned_lines: tuple[str, ...]
    envelope: tuple[float, float, float, float]
    positive_power_lines: int
    max_power_seen: float
    max_feed_seen: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "envelope": {
                "xmin": self.envelope[0], "ymin": self.envelope[1],
                "xmax": self.envelope[2], "ymax": self.envelope[3],
            },
            "max_feed_seen": self.max_feed_seen,
            "max_power_seen": self.max_power_seen,
            "mode": self.mode,
            "planned_lines": list(self.planned_lines),
            "positive_power_lines": self.positive_power_lines,
            "profile": self.profile.to_dict(),
            "profile_digest": self.profile.digest,
            "source_lines": list(self.source_lines),
        }

    @property
    def report(self) -> dict[str, Any]:
        result = self.to_dict()
        result["report_sha256"] = _digest(result)
        return result


def _check_binding(profile: QualityProfile, machine_identity_hash: str, calibration_hash: str) -> None:
    if machine_identity_hash != profile.machine_identity_hash:
        raise QualityProfileError("machine identity does not match profile")
    if calibration_hash != profile.calibration_hash:
        raise QualityProfileError("calibration hash does not match profile")


def _transform_y(profile: QualityProfile, y: float) -> float:
    return profile.height_mm - y if profile.mirror_y else y


def _bounds(profile: QualityProfile) -> tuple[float, float, float, float]:
    lower = max(0.0, profile.margin_mm - profile.overscan_mm)
    upper_x = profile.width_mm - lower
    upper_y = profile.height_mm - lower
    return lower, lower, upper_x, upper_y


def _check_point(profile: QualityProfile, x: float, y: float, line_number: int) -> None:
    xmin, ymin, xmax, ymax = _bounds(profile)
    if not (xmin <= x <= xmax and ymin <= y <= ymax):
        raise QualityProfileError(
            f"line {line_number} point ({x:g}, {y:g}) exceeds profile bounds "
            f"({xmin:g}, {ymin:g})..({xmax:g}, {ymax:g})"
        )


def _canonical_command(profile: QualityProfile, command: GCodeCommand, y: float | None) -> str:
    words = dict(command.words)
    if y is not None and "Y" in words:
        words["Y"] = _transform_y(profile, y)
    return GCodeCommand(command.code, words, command.raw, command.line_number).as_laserbox()


def plan_job(
    lines: Iterable[str],
    profile: QualityProfile,
    *,
    machine_identity_hash: str,
    calibration_hash: str,
    frame_only: bool = False,
) -> PlannedJob:
    """Validate and canonicalize a job without machine access."""

    _check_binding(profile, machine_identity_hash, calibration_hash)
    source = tuple(str(line).rstrip("\r\n") for line in lines)
    mode = "frame" if frame_only else profile.mode
    if mode not in MODES:
        raise QualityProfileError("invalid planning mode")
    if mode == "raster" and "raster" not in profile.capabilities:
        raise QualityProfileError("raster capability is disabled")
    x = 0.0
    y = 0.0
    points: list[tuple[float, float]] = []
    planned: list[str] = []
    positive = 0
    max_power = 0.0
    max_feed: float | None = None
    raster_segments = 0
    power = 0.0
    for line_number, raw in enumerate(source, start=1):
        parsed = parse_line(raw, line_number)
        if parsed is None:
            continue
        if isinstance(parsed, ModalControl):
            if parsed.code != "G90":
                raise QualityProfileError(f"line {line_number} modal command {parsed.code} is not allowed")
            continue
        if not isinstance(parsed, GCodeCommand):
            raise QualityProfileError(f"line {line_number} control is not a job command")
        if "Z" in parsed.words and not profile.z_enabled:
            raise QualityProfileError(f"line {line_number} uses disabled Z axis")
        if parsed.code not in {"G0", "G1", "M3", "M4", "M5", "G4"}:
            raise QualityProfileError(f"line {line_number} command {parsed.code} is not allowed by quality planner")
        if "U" in parsed.words:
            raise QualityProfileError(f"line {line_number} uses unconfigured rotary axis")
        if parsed.code == "M5":
            power = 0.0
        if parsed.code in {"G0", "G1"}:
            if "X" in parsed.words:
                x = parsed.words["X"]
            if "Y" in parsed.words:
                y = parsed.words["Y"]
            tx = x
            ty = _transform_y(profile, y)
            _check_point(profile, tx, ty, line_number)
            if mode != "frame" and profile.overscan_mm:
                active = parsed.words.get("S", power)
                if active > 0:
                    margin = profile.margin_mm
                    for px, py in [*points[-1:], (tx, ty)]:
                        if not (margin <= px <= profile.width_mm - margin and
                                margin <= py <= profile.height_mm - margin):
                            raise QualityProfileError(f"line {line_number} powered move enters overscan")
            points.append((tx, ty))
            if parsed.code == "G1" and mode != "frame" and "S" not in parsed.words:
                raise QualityProfileError(f"line {line_number} requires explicit S power")
            if parsed.code == "G1" and parsed.words.get("S", 0) > 0:
                raster_segments += 1
        if "S" in parsed.words:
            power = parsed.words["S"]
            if mode != "frame" and power > 0 and parsed.code == "G0":
                raise QualityProfileError(f"line {line_number} powered rapid move")
            if mode != "frame" and power > 0 and parsed.code in {"M3", "M4"} and profile.overscan_mm:
                margin = profile.margin_mm
                if not points or not (margin <= points[-1][0] <= profile.width_mm - margin and
                                      margin <= points[-1][1] <= profile.height_mm - margin):
                    raise QualityProfileError(f"line {line_number} cannot enable power in overscan")
            if power > profile.max_power:
                raise QualityProfileError(f"line {line_number} power {power:g} exceeds profile maximum {profile.max_power:g}")
            max_power = max(max_power, power)
            positive += int(power > 0)
        if "F" in parsed.words:
            feed = parsed.words["F"]
            if profile.max_feed is not None and feed > profile.max_feed:
                raise QualityProfileError(f"line {line_number} feed {feed:g} exceeds profile maximum {profile.max_feed:g}")
            max_feed = feed if max_feed is None else max(max_feed, feed)
        planned.append(_canonical_command(profile, parsed, y if "Y" in parsed.words else None))
    if not points:
        raise QualityProfileError("job has no XY motion")
    if mode == "raster" and raster_segments == 0:
        raise QualityProfileError("raster job has no powered G1 segments")
    xmin = min(point[0] for point in points)
    ymin = min(point[1] for point in points)
    xmax = max(point[0] for point in points)
    ymax = max(point[1] for point in points)
    if mode == "frame":
        if profile.max_feed is not None and profile.frame_feed > profile.max_feed:
            raise QualityProfileError("frame_feed exceeds profile maximum feed")
        planned = [
            "M5",
            f"G0 X{xmin:g} Y{ymin:g}",
            f"G1 X{xmax:g} Y{ymin:g} F{profile.frame_feed:g} S0",
            f"G1 X{xmax:g} Y{ymax:g} F{profile.frame_feed:g} S0",
            f"G1 X{xmin:g} Y{ymax:g} F{profile.frame_feed:g} S0",
            f"G1 X{xmin:g} Y{ymin:g} F{profile.frame_feed:g} S0",
            "M5",
        ]
        positive = 0
        max_power = 0.0
    return PlannedJob(profile, mode, source, tuple(planned), (xmin, ymin, xmax, ymax), positive, max_power, max_feed)


def deterministic_report(job: PlannedJob) -> str:
    """Return canonical JSON with no time, host, or random fields."""
    return json.dumps(job.report, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n"


def default_profile(machine_identity_hash: str, calibration_hash: str, *, mode: str = "vector") -> QualityProfile:
    """Create the conservative 500 x 300 mm Laserbox baseline profile."""
    capabilities = frozenset({"vector", "frame"}) if mode == "vector" else frozenset()
    return QualityProfile(
        name="vector-safe" if mode == "vector" else mode,
        machine_identity_hash=machine_identity_hash,
        calibration_hash=calibration_hash,
        mode=mode,
        capabilities=capabilities,
    )
