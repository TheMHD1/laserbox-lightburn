#!/usr/bin/env python3
"""Write small test cards as LightBurn-style G-code for the live driver.

    make_test_grid.py grid  --material Acrylic --thickness 3 --operation cut
    make_test_grid.py focus --thickness 3 --power 30 --speed 15
    make_test_grid.py scan  --thickness 3 --power 30 --speeds 80,150,250

Every card goes through the live converter before it is written. Nothing is
sent. Open the file with Run GCode in LightBurn's Laser window, and type $T=
with the printed thickness first.
"""
from __future__ import annotations

import argparse
from pathlib import Path

from laserbox.live_job import (HEIGHT, MAX_THICKNESS, SLOW_CUT, WIDTH, X_ONLY, JobError, _run_up,
                             convert)
from laserbox.tools.make_material_library import presets
from laserbox.tools.material_test_matrix import MaterialTestError, MaterialTestMatrix

HEAD = "G21 G90 G94\nG00 G17 G40 G21 G54\nG90\nM4\nM8\n"
FOOT = "M9\nG1 S0\nM5\nG90\nG0 X0Y0\nM5\nM2\n"
PITCH = .1                       # engraving row spacing, mm
MAX_CARD = 120                   # keep every card small, mm


class CardError(ValueError):
    """The card was not made."""


def stock_preset(material, thickness, operation):
    for record in presets():
        if (record["material"].lower() == (material or "").lower() and record["operation"] == operation
                and record["thickness_mm"] == thickness):
            return record
    return None


def _row(y, edges, power, feed, margin):
    """One row. edges runs from entry to exit, lit in every second span."""
    way = 1 if edges[-1] > edges[0] else -1
    out = [f"G0 X{edges[0]-way*margin:.3f}Y{y:.3f}", f"G1 X{edges[0]:.3f}S0F{feed:g}"]
    out += [f"G1 X{x:.3f}S{0 if k % 2 else power}" for k, x in enumerate(edges[1:])]
    return out + [f"G1 X{edges[-1]+way*margin:.3f}S0"]


def _margin(speed):
    return max(2.0, round(_run_up(speed * 60, X_ONLY) * 1.1 + .5, 1))


def _patch(x, y, width, height, power, speed):
    lines, margin = [], _margin(speed)
    for k in range(round(height / PITCH)):
        edges = (x, x + width) if k % 2 == 0 else (x + width, x)
        lines += _row(y + k * PITCH, edges, power, speed * 60, margin)
    return lines


def _finish(lines, thickness):
    text = HEAD + "\n".join(lines) + "\n" + FOOT
    job = convert(text, thickness)
    x0, y0, x1, y1 = job.marked
    if x1 - x0 > MAX_CARD or y1 - y0 > MAX_CARD:
        raise CardError(f"The card would be larger than {MAX_CARD} mm.")
    return text, job


def grid(material, thickness, operation, *, powers=None, speeds=None, size=8.0, gap=4.0,
         x=30.0, y=30.0):
    """Power and speed grid. Defaults never exceed the stock preset's heat.

    Rows share a power (percent), columns share a speed (mm/s).
    """
    stock = stock_preset(material, thickness, operation)
    if (powers is None or speeds is None) and stock is None:
        raise CardError(f"The stock app has no {operation} preset for {material} {thickness:g} mm. "
                        "Give both --powers and --speeds.")
    powers = powers or [round(stock["power_percent"] * k) for k in (.6, .8, 1)]
    speeds = speeds or [round(stock["speed_mm_s"] * k, 1) for k in (2, 1.5, 1.25, 1)]
    if not all(0 < p <= 100 for p in powers):
        raise CardError("Powers must be above 0 and at most 100 percent.")
    if min(speeds) < SLOW_CUT:
        raise CardError(f"{min(speeds):g} mm/s is slower than any stock preset. Not made.")
    if len(powers) * len(speeds) > 36:
        raise CardError("At most 36 cells.")
    # Weakest first, so a bad guess shows up before the hot cells.
    matrix = MaterialTestMatrix(tuple(sorted(speeds, reverse=True)),
                                tuple(p * 10 for p in sorted(powers)), (1,),
                                size, size, gap, x, y)
    cells = matrix.plan(bed_width=WIDTH, bed_height=HEIGHT)["cells"]
    lines, legend = [], []
    for cell in cells:
        left, top, power, speed = cell["x"], cell["y"], round(cell["power"]), cell["speed"]
        legend.append(f"row {cell['row']+1} column {cell['column']+1}: {power/10:g}% at {speed:g} mm/s, "
                      f"X{left:g} Y{top:g}")
        lines.append(f"; {legend[-1]}")
        if operation == "engrave":
            lines += _patch(left, top, size, size, power, speed)
        else:
            right, bottom = left + size, top + size
            lines += [f"G0 X{left:g}Y{top:g}", f"G1 X{right:g}S{power}F{speed*60:g}",
                      f"G1 Y{bottom:g}S{power}", f"G1 X{left:g}S{power}", f"G1 Y{top:g}S{power}"]
    text, job = _finish(lines, thickness)
    if stock and max(powers) / min(speeds) > stock["power_percent"] / stock["speed_mm_s"] * 1.001:
        legend.append("WARNING: the hottest cell gets more heat than the stock preset.")
    return text, job, legend


def focus(thickness, power, speed, *, offsets=(0, .5, 1, 1.5, 2), x=30.0, y=30.0, closer=False):
    """One job per focus setting, because Z is fixed for a whole job.

    Each job marks one 15 mm line, 4 mm below the one before. The converter
    turns a larger thickness into a higher lens, so positive offsets move the
    lens away from the material. A negative one brings it closer, and the free
    gap has not been measured, so that needs closer=True.
    """
    if not 1 <= len(offsets) <= 9 or len(set(offsets)) != len(offsets):
        raise CardError("Give 1 to 9 different offsets.")
    if min(offsets) < (-1 if closer else 0) or max(offsets) > 3:
        raise CardError("Offsets must be 0 to 3 mm. --closer allows down to -1 mm after someone has "
                        "checked the gap under the lens.")
    if speed < SLOW_CUT or not 0 < power <= 100:
        raise CardError(f"Use at least {SLOW_CUT} mm/s and at most 100% power.")
    cards = []
    for k, offset in enumerate(sorted(offsets, reverse=True)):       # farthest first
        setting = round(thickness + offset, 2)
        if not 0 <= setting <= MAX_THICKNESS:
            raise CardError(f"$T={setting:g} is outside 0 to {MAX_THICKNESS:g} mm.")
        top = y + 4 * k
        text, job = _finish([f"; line {k+1}, $T={setting:g}", f"G0 X{x:g}Y{top:g}",
                             f"G1 X{x+15:g}S{round(power*10)}F{speed*60:g}"], setting)
        cards.append((setting, text, job, f"line {k+1} at Y{top:g}: type $T={setting:g} before this job"))
    return cards


def scan(thickness, power, speeds, *, x=60.0, y=30.0):
    """Two-way engraving card for laserbox.connect.quality, mode scanning_offset.

    Each speed gets three 0.4 mm bars. The upper half of a bar is engraved left
    to right, the lower half right to left. A step between the halves is the
    separation to measure, upper minus lower, positive to the right.
    """
    speeds = sorted(set(speeds))
    if not 1 <= len(speeds) <= 8 or not 20 <= speeds[0] or speeds[-1] > 300:
        raise CardError("Give 1 to 8 speeds from 20 to 300 mm/s.")
    if not 0 < power <= 100:
        raise CardError("Power must be above 0 and at most 100 percent.")
    edges = [x + 10 * k + d for k in range(3) for d in (0, .4)]
    lines, legend = [], []
    for block, speed in enumerate(speeds):
        top = y + 8 * block
        legend.append(f"block {block+1} at Y{top:g}: {speed:g} mm/s, bars at X{x:g}, X{x+10:g}, X{x+20:g}")
        lines.append(f"; {legend[-1]}")
        for k in range(40):
            row = edges if k < 20 else edges[::-1]
            lines += _row(top + k * PITCH, row, round(power * 10), speed * 60, _margin(speed))
    text, job = _finish(lines, thickness)
    legend.append('For each bar add {"speed_mm_s": speed, "separation_mm": upper minus lower} '
                  'and run them as mode "scanning_offset".')
    return text, job, legend


def _numbers(value):
    return [float(item) for item in value.split(",")]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("card", choices=("grid", "focus", "scan"))
    parser.add_argument("--material")
    parser.add_argument("--thickness", type=float, required=True, help="mm")
    parser.add_argument("--operation", choices=("cut", "engrave"), default="cut")
    parser.add_argument("--powers", type=_numbers, help="percent, comma separated")
    parser.add_argument("--speeds", type=_numbers, help="mm/s, comma separated")
    parser.add_argument("--power", type=float, help="percent, for focus and scan")
    parser.add_argument("--speed", type=float, help="mm/s, for focus")
    parser.add_argument("--offsets", type=_numbers, default=[0, .5, 1, 1.5, 2], help="mm, for focus")
    parser.add_argument("--closer", action="store_true", help="allow focus offsets down to -1 mm")
    parser.add_argument("--x", type=float, help="left edge on the bed, mm")
    parser.add_argument("--y", type=float, default=30.0, help="top edge on the bed, mm")
    parser.add_argument("--output", type=Path, required=True, help="file to write, e.g. card.gcode")
    args = parser.parse_args(argv)
    place = {"y": args.y} | ({} if args.x is None else {"x": args.x})
    try:
        if args.card == "focus":
            if args.power is None or args.speed is None:
                parser.error("focus needs --power and --speed")
            files = []
            for setting, text, job, note in focus(args.thickness, args.power, args.speed,
                                                  offsets=args.offsets, closer=args.closer, **place):
                name = args.output.with_stem(f"{args.output.stem}-T{setting:g}")
                files.append((name, setting, text, job, [note]))
        else:
            if args.card == "grid":
                made = grid(args.material, args.thickness, args.operation, powers=args.powers,
                            speeds=args.speeds, **place)
            else:
                if args.power is None or not args.speeds:
                    parser.error("scan needs --power and --speeds")
                made = scan(args.thickness, args.power, args.speeds, **place)
            files = [(args.output, args.thickness, *made)]
    except (CardError, JobError, MaterialTestError) as exc:
        parser.error(str(exc))
    for name, thickness, text, job, notes in files:
        name.write_text(text, encoding="ascii")
        print(f"{name}\n  {job.summary(thickness)}")
        for note in (*notes, *("Note: " + w for w in job.warnings)):
            print("  " + note)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
