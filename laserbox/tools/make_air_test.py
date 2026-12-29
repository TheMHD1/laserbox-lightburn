#!/usr/bin/env python3
"""Write the laser-off job that shows when the air pump really switches.

Every G1 has S0. The head draws 20 slow lines on the left with air on, 20 in
the middle with air off and 10 on the left with air on again. The pump must
stop only when the head leaves the left block, and return when it leaves the
middle one. Background: analysis/live/air.md. Nothing is sent to the machine.

    python3 -m laserbox.tools.make_air_test --thickness 3 --output air-test.gcode
"""
from __future__ import annotations

import argparse
from pathlib import Path

from laserbox.live_job import JobError, convert

LENGTH, SPEED = 30, 20                      # mm, mm/s
BLOCKS = (("M8", 100, 20), ("M9", 200, 20), ("M8", 100, 10))      # air, left edge, lines


def lightburn_text():
    """The test as a LightBurn program."""
    lines = ["G21 G90 G94", "G90", "M4"]
    for air, left, count in BLOCKS:
        lines += [air, f"G0 X{left}Y100"]
        for k in range(count):
            lines.append(f"G1 X{left if k % 2 else left + LENGTH}Y{100 + k}S0F{SPEED * 60}")
    return "\n".join(lines + ["M5", "M2", ""])


def make(thickness):
    job = convert(lightburn_text(), thickness, air_per_layer=True)
    if job.fires or any(line.startswith("G1 ") and "S" in line and not line.endswith(" S0")
                        for line in job.gcode.splitlines()):
        raise JobError("The air test must not use the laser.")
    return job


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--thickness", type=float, required=True, help="material in mm, for the head height")
    parser.add_argument("--output", type=Path, required=True, help="new file, already in the machine's format")
    args = parser.parse_args(argv)
    try:
        job = make(args.thickness)
        with args.output.open("x", encoding="ascii") as file:
            file.write(job.gcode)
    except (JobError, OSError) as exc:
        parser.error(str(exc))
    print(f"{args.output}\n  {job.summary(args.thickness)}")
    print(f"  Air on for 20 lines at X{BLOCKS[0][1]}, off for 20 lines at X{BLOCKS[1][1]}, "
          f"on again for 10 lines at X{BLOCKS[0][1]}.\n  Upload it as it is. Converting it again would "
          "keep the air on.")


if __name__ == "__main__":
    main()
