#!/usr/bin/env python3
"""Offline motion-profile and PID-candidate optimizer.

This tool ranks measured candidates using recorded motion observations. The
original Laserbox artifacts expose motion configuration names such as
acceleration, maximum speed, line fitting and axis compensation, but they do
not provide a plant model or PID values.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Iterable, Mapping


class TuningError(ValueError):
    """Invalid tuning candidate or insufficient data."""


def finite(value: Any, name: str, *, minimum: float = 0.0) -> float:
    if isinstance(value, bool):
        raise TuningError(f"{name} must be numeric")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise TuningError(f"{name} must be numeric") from exc
    if not math.isfinite(result) or result < minimum:
        raise TuningError(f"{name} must be finite and >= {minimum:g}")
    return result


@dataclass(frozen=True)
class MotionCandidate:
    """One bounded motion/PID setting set to test on hardware later."""

    max_speed: float
    acceleration: float
    jerk: float
    kp: float | None = None
    ki: float | None = None
    kd: float | None = None
    s_curve: float = 0.0

    def __post_init__(self) -> None:
        for name in ("max_speed", "acceleration", "jerk", "s_curve"):
            value = finite(getattr(self, name), name)
            if name == "s_curve" and value > 1:
                raise TuningError("s_curve must be between 0 and 1")
            object.__setattr__(self, name, value)
        for name in ("kp", "ki", "kd"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, finite(value, name))

    @property
    def key(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class MotionObservation:
    candidate: MotionCandidate
    commanded_speed: float
    tracking_error_mm: float
    vibration_rms: float
    settle_ms: float
    thermal_delta_c: float = 0.0
    missed_steps: bool = False
    repeat: int = 1
    trial_id: str | None = None
    path_id: str | None = None
    elapsed_ms: float | None = None

    def __post_init__(self) -> None:
        for name in ("commanded_speed", "tracking_error_mm", "vibration_rms", "settle_ms", "thermal_delta_c"):
            object.__setattr__(self, name, finite(getattr(self, name), name))
        if self.elapsed_ms is not None:
            object.__setattr__(self, "elapsed_ms", finite(self.elapsed_ms, "elapsed_ms", minimum=0.000001))
        for field in (self.trial_id, self.path_id):
            if field is not None and (not isinstance(field, str) or not field.strip()):
                raise TuningError("trial and path IDs must be non-empty strings")
        if not isinstance(self.missed_steps, bool):
            raise TuningError("missed_steps must be boolean")
        if type(self.repeat) is not int or self.repeat <= 0:
            raise TuningError("repeat must be a positive integer")


@dataclass(frozen=True)
class TuningLimits:
    max_tracking_error_mm: float = 0.10
    max_vibration_rms: float = 1.0
    max_settle_ms: float = 250.0
    max_thermal_delta_c: float = 20.0
    min_repeats: int = 3

    def __post_init__(self) -> None:
        for name in ("max_tracking_error_mm", "max_vibration_rms", "max_settle_ms", "max_thermal_delta_c"):
            object.__setattr__(self, name, finite(getattr(self, name), name, minimum=0.000001))
        if isinstance(self.min_repeats, bool) or int(self.min_repeats) != self.min_repeats or self.min_repeats <= 0:
            raise TuningError("min_repeats must be a positive integer")


def candidate_grid(
    baseline: MotionCandidate,
    *,
    speed_multipliers: Iterable[float] = (0.8, 0.9, 1.0, 1.1),
    acceleration_multipliers: Iterable[float] = (0.8, 1.0, 1.1),
    jerk_multipliers: Iterable[float] = (0.8, 1.0),
    s_curves: Iterable[float] | None = None,
) -> tuple[MotionCandidate, ...]:
    """Create a bounded deterministic exploration grid around a known baseline."""
    speeds = tuple(finite(value, "speed multiplier", minimum=0.000001) for value in speed_multipliers)
    accelerations = tuple(finite(value, "acceleration multiplier", minimum=0.000001) for value in acceleration_multipliers)
    jerks = tuple(finite(value, "jerk multiplier", minimum=0.000001) for value in jerk_multipliers)
    curves = (baseline.s_curve,) if s_curves is None else tuple(s_curves)
    candidates = {}
    for speed in speeds:
        for acceleration in accelerations:
            for jerk in jerks:
                for curve in curves:
                    candidate = MotionCandidate(
                        baseline.max_speed * speed, baseline.acceleration * acceleration,
                        baseline.jerk * jerk, baseline.kp, baseline.ki, baseline.kd, curve)
                    candidates[candidate.key] = candidate
    return tuple(candidates[key] for key in sorted(candidates))


def score_observation(observation: MotionObservation, limits: TuningLimits) -> float:
    """Score one measured run. Higher is better, and failed runs score -inf."""
    if (observation.missed_steps or not 0 < observation.commanded_speed <= observation.candidate.max_speed
            or observation.tracking_error_mm > limits.max_tracking_error_mm
            or observation.vibration_rms > limits.max_vibration_rms
            or observation.settle_ms > limits.max_settle_ms
            or observation.thermal_delta_c > limits.max_thermal_delta_c):
        return float("-inf")
    # Elapsed time is compared on one fixed path in optimize().
    # The single-observation score measures quality independent of requested feed.
    error_term = observation.tracking_error_mm / limits.max_tracking_error_mm
    vibration_term = observation.vibration_rms / limits.max_vibration_rms
    settle_term = observation.settle_ms / limits.max_settle_ms
    thermal_term = observation.thermal_delta_c / limits.max_thermal_delta_c
    return 100.0 - 30.0 * error_term - 20.0 * vibration_term - 15.0 * settle_term - 10.0 * thermal_term


def optimize(observations: Iterable[MotionObservation], *, limits: TuningLimits = TuningLimits(), baseline: MotionCandidate | None = None) -> dict[str, Any]:
    """Rank observed candidates and report whether the data is sufficient."""
    values = tuple(observations)
    if not values:
        return {"schema": 1, "status": "insufficient-data", "recommendation_allowed": False, "observations": 0, "ranked": []}
    grouped: dict[str, list[MotionObservation]] = {}
    for observation in values:
        grouped.setdefault(observation.candidate.key, []).append(observation)
    trial_ids = {item.trial_id for item in values}
    comparable = (
        None not in trial_ids and len(trial_ids) == len(values)
        and len({item.path_id for item in values}) == 1
        and all(item.path_id and item.elapsed_ms is not None and item.repeat == 1 for item in values)
    )
    baseline_key = baseline.key if baseline is not None else None
    reference = grouped.get(baseline_key, [])
    def average_time(group):
        return math.fsum(item.elapsed_ms / len(group) for item in group) if group and comparable else None

    baseline_time = average_time(reference)
    ranked = []
    for key, group in grouped.items():
        scores = [score_observation(item, limits) for item in group]
        valid = all(math.isfinite(score) for score in scores)
        elapsed = average_time(group)
        quality = math.fsum(scores) / len(scores) if valid else None
        speed_gain = 100 * (1 - elapsed / baseline_time) if baseline_time and elapsed else None
        score = quality + (speed_gain or 0) if valid else None
        if score is not None and not math.isfinite(score):
            raise TuningError("invalid elapsed time ratio")
        ranked.append({
            "candidate": asdict(group[0].candidate), "candidate_key": key,
            "runs": len(group), "repeats_observed": len({item.trial_id for item in group if item.trial_id}),
            "mean_score": score, "mean_elapsed_ms": elapsed, "time_saving_pct": speed_gain,
            "worst_error_mm": max(item.tracking_error_mm for item in group), "valid": valid,
        })
    ranked.sort(key=lambda item: (not item["valid"], -(item["mean_score"] or 0), item["candidate_key"]))
    valid_count = sum(item["valid"] and item["repeats_observed"] >= limits.min_repeats for item in ranked)
    base = next((item for item in ranked if item["candidate_key"] == baseline_key), None)
    best = ranked[0]
    baseline_score = base["mean_score"] if base else None
    best_score = best["mean_score"]
    improvement = None if best_score is None or baseline_score is None else best_score - baseline_score
    recommendation_allowed = bool(
        comparable and valid_count >= 2 and base and base["valid"] and best["valid"]
        and all(item["repeats_observed"] >= limits.min_repeats for item in ranked if item["valid"])
        and improvement > 0 and best["time_saving_pct"] > 0
        and best["worst_error_mm"] <= base["worst_error_mm"]
    )
    return {
        "schema": 1,
        "status": "ranked" if recommendation_allowed else "insufficient-data",
        "recommendation_allowed": recommendation_allowed,
        "observations": len(values),
        "comparable_trials": comparable,
        "candidate_count": len(ranked),
        "valid_candidate_count": valid_count,
        "baseline_score": baseline_score,
        "best_score": best_score,
        "improvement_over_baseline": improvement,
        "ranked": ranked,
        "limits": asdict(limits),
        "notes": [
            "Scores rank measured trials and are not a PID proof without native position and vibration measurements.",
            "Apply any recommended profile only as a laser-disabled motion test first.",
        ],
    }


def canonical_report(report: Mapping[str, Any]) -> str:
    payload = dict(report)
    payload["report_sha256"] = hashlib.sha256(json.dumps(report, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return json.dumps(payload, allow_nan=False, sort_keys=True, indent=2) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observations", type=Path, help="JSON array of measured observations")
    parser.add_argument("--baseline", type=Path, help="JSON baseline candidate object")
    parser.add_argument("--limits", type=Path, help="JSON measurement limits")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    observations = []
    if args.observations:
        raw = json.loads(args.observations.read_text(encoding="utf-8"))
        for item in raw:
            fields = dict(item)
            candidate = MotionCandidate(**fields.pop("candidate"))
            if args.baseline and not {"thermal_delta_c", "missed_steps"} <= fields.keys():
                parser.error("baseline comparison requires explicit thermal_delta_c and missed_steps")
            observations.append(MotionObservation(candidate, **fields))
    baseline = MotionCandidate(**json.loads(args.baseline.read_bytes())) if args.baseline else None
    limits = TuningLimits(**json.loads(args.limits.read_bytes())) if args.limits else TuningLimits()
    report = optimize(observations, baseline=baseline, limits=limits)
    rendered = canonical_report(report)
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
