#!/usr/bin/env python3
"""Conservatively remove redundant collinear G1 segments from Laserbox G-code."""
from __future__ import annotations
import argparse, json, math
from pathlib import Path
import re

from laserbox.parser import GCodeCommand, parse_line

def optimizable(line):
    if any(token in line for token in (";", "(", ")", "*")):
        return None
    try:
        cmd = parse_line(line)
    except ValueError:
        return None
    if not isinstance(cmd, GCodeCommand) or cmd.code != "G1":
        return None
    if set(cmd.words) - {"X", "Y", "S", "F"} or not {"X", "Y"} <= cmd.words.keys():
        return None
    return cmd


def collinear_between(a, b, c, tol):
    ax, ay = a.words["X"], a.words["Y"]
    bx, by = b.words["X"], b.words["Y"]
    cx, cy = c.words["X"], c.words["Y"]
    dx, dy = cx - ax, cy - ay
    length = math.hypot(dx, dy)
    if not math.isfinite(length) or length == 0:
        return False
    along = (bx-ax)*(dx/length) + (by-ay)*(dy/length)
    cross = abs((bx-ax)*dy - (by-ay)*dx)
    return 0 < along < length and math.isfinite(cross) and cross / length <= tol


def optimize(lines, tolerance):
    if not math.isfinite(tolerance) or tolerance < 0:
        raise ValueError("tolerance must be finite and non-negative")
    # Retain every corner. After an approximate merge, freeze that segment
    # so the next simplification cannot compound the specified deviation.
    out, run = [], []
    absolute = True
    for line in lines:
        if re.search(r"(?i)G0*91(?![0-9])", line):
            absolute = False
        elif line.strip().upper() == "G90":
            absolute = True
        cmd = optimizable(line) if absolute else None
        out.append(line)
        if cmd is None:
            run.clear()
            continue
        if run and any(run[-1].words.get(k) != cmd.words.get(k) for k in ("S", "F")):
            run.clear()
        run.append(cmd)
        if len(run) < 3:
            continue
        a, b, c = run
        if collinear_between(a, b, c, tolerance):
            del out[-2]
            run = [a, c] if collinear_between(a, b, c, 0) else [c]
        else:
            run = [b, c]
    return out, len(lines) - len(out)


def main():
    ap=argparse.ArgumentParser(description=__doc__); ap.add_argument('input',type=Path); ap.add_argument('output',type=Path); ap.add_argument('--tolerance',type=float,default=1e-6); ap.add_argument('--report',type=Path); args=ap.parse_args()
    lines=args.input.read_text().splitlines(True); result,removed=optimize(lines,args.tolerance); args.output.write_text(''.join(result))
    report={'input':str(args.input),'output':str(args.output),'input_lines':len(lines),'output_lines':len(result),'removed_collinear_segments':removed,'tolerance':args.tolerance}
    if args.report: args.report.write_text(json.dumps(report,indent=2,sort_keys=True)+'\n')
    print(json.dumps(report,sort_keys=True))
if __name__=='__main__': main()
