#!/usr/bin/env python3
"""Generate a deterministic Laserbox material-test plan without machine access."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
from typing import Iterable


class MaterialTestError(ValueError):
    """Invalid material-test matrix input."""


def _values(values: Iterable[float], name: str, *, minimum: float = 0.0) -> tuple[float, ...]:
    result = tuple(float(value) for value in values)
    if not result or any(not math.isfinite(value) or value < minimum for value in result):
        raise MaterialTestError(f"{name} must contain finite values >= {minimum:g}")
    return result


@dataclass(frozen=True)
class MaterialTestMatrix:
    speeds: tuple[float, ...]
    powers: tuple[float, ...]
    passes: tuple[int, ...] = (1,)
    cell_width: float = 20.0
    cell_height: float = 20.0
    gap: float = 5.0
    origin_x: float = 10.0
    origin_y: float = 10.0
    max_power: float = 1000.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "speeds", _values(self.speeds, "speeds", minimum=0.000001))
        object.__setattr__(self, "powers", _values(self.powers, "powers"))
        if not self.passes or any(isinstance(value, bool) or int(value) != value or value <= 0 for value in self.passes):
            raise MaterialTestError("passes must contain positive integers")
        for name in ("cell_width", "cell_height", "gap"):
            value = float(getattr(self, name))
            if not math.isfinite(value) or value <= 0:
                raise MaterialTestError(f"{name} must be positive and finite")
            object.__setattr__(self, name, value)
        for name in ("origin_x", "origin_y"):
            value = float(getattr(self, name))
            if not math.isfinite(value) or value < 0:
                raise MaterialTestError(f"{name} must be non-negative and finite")
            object.__setattr__(self, name, value)
        self_max = float(self.max_power)
        if not math.isfinite(self_max) or self_max <= 0:
            raise MaterialTestError("max_power must be positive and finite")
        if any(power > self_max for power in self.powers):
            raise MaterialTestError("power exceeds max_power")
        object.__setattr__(self, "max_power", self_max)

    @property
    def columns(self) -> int:
        return len(self.speeds)

    @property
    def rows(self) -> int:
        return len(self.powers) * len(self.passes)

    def plan(self, *, bed_width: float = 500.0, bed_height: float = 300.0) -> dict:
        if not all(math.isfinite(n) and n > 0 for n in (bed_width, bed_height)):
            raise MaterialTestError("bed dimensions must be positive and finite")
        if sum(self.passes) * self.columns * len(self.powers) > 100000:
            raise MaterialTestError("matrix exceeds offline generation limit")
        if self.origin_x + self.columns * self.cell_width + (self.columns - 1) * self.gap > bed_width:
            raise MaterialTestError("matrix exceeds bed width")
        if self.origin_y + self.rows * self.cell_height + (self.rows - 1) * self.gap > bed_height:
            raise MaterialTestError("matrix exceeds bed height")
        lines = ["M5"]
        cells = []
        row = 0
        for power in self.powers:
            for pass_count in self.passes:
                for column, speed in enumerate(self.speeds):
                    x = self.origin_x + column * (self.cell_width + self.gap)
                    y = self.origin_y + row * (self.cell_height + self.gap)
                    lines.extend([
                        f"; material-test speed={speed:g} power={power:g} passes={int(pass_count)}",
                        f"G0 X{x:g} Y{y:g}",
                    ])
                    outline = [
                        f"G1 X{x + self.cell_width:g} Y{y:g} F{speed:g} S{power:g}",
                        f"G1 X{x + self.cell_width:g} Y{y + self.cell_height:g} S{power:g}",
                        f"G1 X{x:g} Y{y + self.cell_height:g} S{power:g}",
                        f"G1 X{x:g} Y{y:g} S{power:g}",
                    ]
                    lines.extend(outline * int(pass_count))
                    lines.append("M5")
                    cells.append({"column": column, "row": row, "x": x, "y": y, "speed": speed, "power": power, "passes": int(pass_count)})
                row += 1
        gcode = "\n".join(lines) + "\n"
        return {
            "schema": 1,
            "read_only": True,
            "bed": {"width_mm": float(bed_width), "height_mm": float(bed_height)},
            "columns": self.columns,
            "rows": self.rows,
            "cells": cells,
            "gcode": gcode,
            "gcode_sha256": hashlib.sha256(gcode.encode()).hexdigest(),
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--speeds", required=True, help="comma-separated mm/min values")
    parser.add_argument("--powers", required=True, help="comma-separated S values")
    parser.add_argument("--passes", default="1", help="comma-separated pass counts")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        matrix = MaterialTestMatrix(
            tuple(float(value) for value in args.speeds.split(",")),
            tuple(float(value) for value in args.powers.split(",")),
            tuple(int(value) for value in args.passes.split(",")),
        )
        result = matrix.plan()
    except (TypeError, ValueError, MaterialTestError) as exc:
        parser.error(str(exc))
    rendered = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
