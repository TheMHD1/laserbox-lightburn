#!/usr/bin/env python3
"""Compare corresponding pixel coordinates, without estimating mechanical error."""
import argparse
import json
import math
from pathlib import Path

if __package__:
    from .validate_points import validate_grid
else:
    from validate_points import validate_grid


def compare_grids(reference, candidate):
    a, b = validate_grid(reference), validate_grid(candidate)
    if a["cell_orientation"] != b["cell_orientation"]:
        raise ValueError("incompatible grid orientations, cannot score corresponding pixels")
    pairs = [(q["x"] - p["x"], q["y"] - p["y"])
             for row, other in zip(reference["points"], candidate["points"])
             for p, q in zip(row, other)]
    n = len(pairs)
    dx, dy = (math.fsum(v) / n for v in zip(*pairs))
    distances = [math.hypot(x, y) for x, y in pairs]
    return {
        "points": n, "max_error": max(distances), "mean_error": math.fsum(distances) / n,
        "rms_error": math.sqrt(math.fsum(e*e for e in distances) / n),
        "within_1_unit": sum(e <= 1 for e in distances),
        "within_5_units": sum(e <= 5 for e in distances),
        "mean_delta_px": [dx, dy],
        "translation_residual_rms_px": math.sqrt(math.fsum(
            (x-dx)**2 + (y-dy)**2 for x, y in pairs) / n),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    try:
        report = compare_grids(json.loads(args.reference.read_bytes()), json.loads(args.candidate.read_bytes()))
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(dict(report, reference=str(args.reference), candidate=str(args.candidate)),
                     indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
