"""Local, read-only preview of nominal XY LightBurn GRBL exports.

All positions are nominal work coordinates in mm. A first relative move
uses the supplied virtual origin, defaulting to (0, 0). The installed
LightBurn preview profile exports X right and Y down from the top left.
An arbitrary G-code file need not share that convention. G54 offsets, laser output,
acceleration and actual machine state are unknown. No output is executable.
"""
from __future__ import annotations

from decimal import Decimal
from hashlib import sha256
from io import StringIO
import json
from math import cos, hypot, radians
import re
from typing import Any

from .connect.arcs import expand_arc

MAX_BYTES = 16 * 1024 * 1024
MAX_LINES = 1_000_000
MAX_SEGMENTS = 50_000
_MAX_LINE_LENGTH = 16_384
_MAX_ERRORS = 32
_WIDTH, _HEIGHT = 500.0, 300.0
_MAX_POWER = 1000.0

# This differs deliberately from the bridge command parser. A GRBL block may
# contain several commands, or only parameters inherited by a modal command.
_GROUP = {
    "G0": "motion", "G1": "motion", "G2": "motion", "G3": "motion", "G17": "plane", "G21": "units",
    "G40": "compensation", "G54": "work", "G90": "distance", "G91": "distance", "G94": "rate",
    "M3": "laser", "M4": "laser", "M5": "laser", "M7": "coolant",
    "M8": "coolant", "M9": "coolant", "M2": "end", "M30": "end",
}
_UNSUPPORTED_HINTS = {
    "G20": "Export in millimetres (G21).",
    "G92": "The preview cannot apply coordinate offsets.",
    "M6": "A vendor-specific end marker cannot be interpreted as GRBL program end.",
}
_COMMENT = re.compile(r"\([^()]*\)|;.*")
_WORD = re.compile(r"([A-Za-z])[ \t]*([+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+))[ \t]*")


def _block(line: str) -> tuple[dict[str, str], dict[str, float]]:
    """Reject an entire block before applying any modal changes."""
    commands: dict[str, str] = {}
    values: dict[str, float] = {}
    pos = 0
    while pos < len(line):
        match = _WORD.match(line, pos)
        if not match:
            raise ValueError("Malformed word, comment or unsupported syntax.")
        letter, number = match.groups()
        letter = letter.upper()
        # Bound both integer parsing and floating-point arithmetic, including
        # cumulative distance across very long files.
        if len(number) > 32:
            raise ValueError(f"Numeric word {letter} is too long.")
        if letter in ("G", "M"):
            if not number.isdigit():
                raise ValueError(f"Unsupported command {letter}{number}.")
            command = f"{letter}{int(number)}"
            group = _GROUP.get(command)
            if group is None:
                hint = _UNSUPPORTED_HINTS.get(command, "")
                raise ValueError(f"Unsupported command {command}. {hint}".rstrip())
            if group in commands:
                raise ValueError(f"Conflicting commands {commands[group]} and {command}.")
            commands[group] = command
        elif letter == "N" and pos == 0 and number.isdigit():
            pass  # Optional leading source line number.
        elif letter in ("X", "Y", "S", "F", "I", "J", "R"):
            if letter in values:
                raise ValueError(f"Duplicate {letter} word.")
            values[letter] = float(number)
        elif letter == "Z":
            raise ValueError("Unsupported Z axis. Focus moves cannot be previewed.")
        else:
            raise ValueError(f"Unsupported word {letter}.")
        pos = match.end()
    return commands, values


def _check_full_turn(line: str, words: dict[str, float], relative: bool) -> None:
    """Reject endpoint rounding that could turn a tiny move into a full circle."""
    if relative:
        if words.get("X") or words.get("Y"):
            raise ValueError("Relative arc endpoint is below coordinate precision.")
    else:
        # Only revisit the original decimals when XY rounded to the start.
        # A full turn is still valid with repeated or omitted coordinates.
        for match in _WORD.finditer(line):
            axis = match[1].upper()
            if axis in ("X", "Y") and Decimal(match[2]) != Decimal(str(words[axis])):
                raise ValueError("Absolute arc endpoint is below coordinate precision.")


def _extend(bounds: list[float] | None, x: float, y: float, nx: float, ny: float) -> list[float]:
    if bounds is None:
        bounds = [x, y, x, y]
    bounds[0] = min(bounds[0], x, nx)
    bounds[1] = min(bounds[1], y, ny)
    bounds[2] = max(bounds[2], x, nx)
    bounds[3] = max(bounds[3], y, ny)
    return bounds


def analyze_preview(text: str, *, relative_origin=(0.0, 0.0)) -> dict[str, Any]:
    """Analyze plain G-code locally. Excessive input raises ValueError.

    The power field on a segment is the modal S request for enabled G1/G2/G3
    moves, zero otherwise. Unsupported syntax and invalid arcs stop interpretation
    before applying the block. Straight moves beyond the display limit still
    contribute to metrics. Each arc must fit in the remaining segment budget.
    """
    errors: list[str] = []
    if not isinstance(text, str):
        errors.append("G-code must be text.")
        text = ""
    if len(text) > MAX_BYTES or len(text.encode("utf-8", errors="replace")) > MAX_BYTES:
        raise ValueError(f"G-code exceeds {MAX_BYTES:,} UTF-8 bytes.")
    text = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.count("\n") + int(bool(text) and not text.endswith("\n"))
    if lines > MAX_LINES:
        raise ValueError(f"G-code exceeds {MAX_LINES:,} lines.")

    segments: list[list[float]] = []
    rates: list[float | None] = []
    laser_modes: list[int] = []
    # A normalized comparison includes accessories and requests even on blocks
    # without movement. No filename, comments or original code are retained.
    program_digest = sha256()
    explicit_moves = modal_moves = axis_omissions = 0
    arc_count = arc_chords = 0
    warnings: list[str] = []
    bounds = powered_bounds = None
    if (type(relative_origin) not in (list, tuple) or len(relative_origin) != 2 or
            any(type(z) not in (int,float) or not 0 <= z <= cap
                for z,cap in zip(relative_origin,(_WIDTH,_HEIGHT)))):
        raise ValueError("Invalid initial virtual XY position.")
    first_move = True
    start_xy = (0.,0.)
    x, y = start_xy
    feed = power = peak_power = peak_feed = 0.0
    distance = powered = 0.0
    motion, laser = "G0", "M5"
    count = 0
    ended = stopped = False
    allow_duplicate_m2 = False
    declared_mm = declared_distance = relative = False
    relative_seen = False
    horizontal = explicit_y = 0
    representative = None
    first_power = None
    variable_power = False
    direction = None
    grouped_changes = 0
    first_change = None
    straight_example = None
    threshold = cos(radians(6))

    def warn(message: str) -> None:
        if message not in warnings:
            warnings.append(message)

    def error(message: str) -> None:
        if len(errors) < _MAX_ERRORS:
            errors.append(f"Line {index}: {message}")
        elif len(errors) == _MAX_ERRORS:
            errors.append("Additional errors omitted.")

    for index, raw in enumerate(StringIO(text), start=1):
        if len(raw.rstrip("\n")) > _MAX_LINE_LENGTH:
            raise ValueError(f"Line {index} exceeds {_MAX_LINE_LENGTH:,} characters.")
        line = _COMMENT.sub(" ", raw).strip(" \t\n")
        if not line:
            continue
        if ended:
            # LightBurn 2.2 appends its own M2 after the preview profile's M2.
            # Accept exactly one standalone duplicate. Never trim an arbitrary
            # footer or hide motion, modal words or a second program.
            if allow_duplicate_m2 and line.upper() == "M2":
                allow_duplicate_m2 = False
                warn("Duplicate final M2 from the LightBurn footer. Preview ends at the first M2.")
                continue
            errors.append(f"Line {index}: G-code after M2/M30 program end.")
            stopped = True
            break
        try:
            modes, words = _block(line)
            next_motion = modes.get("motion", motion)
            next_relative = modes["distance"] == "G91" if "distance" in modes else relative
            is_arc = next_motion in ("G2", "G3")
            has_curve = bool(words.keys() & {"I", "J", "R"})
            has_move = "X" in words or "Y" in words or has_curve
            if has_curve and not is_arc:
                raise ValueError("I/J and R require G2 or G3 in the XY plane.")
            if is_arc and not has_curve and ("motion" in modes or has_move):
                raise ValueError("An arc needs its own I/J offsets or radius R.")

            # Resolve the prospective start and end without committing a
            # first relative origin, modal words, counters or diagnostics.
            if has_move:
                sx, sy = relative_origin if first_move and next_relative else (x, y)
                if next_relative:
                    nx, ny = sx + words.get("X", 0.0), sy + words.get("Y", 0.0)
                else:
                    nx, ny = words.get("X", sx), words.get("Y", sy)
            path = None
            if is_arc:
                if words.get("F", feed) <= 0:
                    raise ValueError("Arc motion requires a positive feed F in mm/min.")
                arc_power = words.get("S", power)
                if not 0 <= arc_power <= _MAX_POWER:
                    raise ValueError(f"Power S{arc_power:g} outside the 0–1000 profile scale.")
                if has_curve:
                    if (sx, sy) == (nx, ny) and ("X" in words or "Y" in words):
                        _check_full_turn(line, words, next_relative)
                    path = expand_arc((sx, sy), (nx, ny), next_motion == "G2",
                                      i=words.get("I"), j=words.get("J"), r=words.get("R"),
                                      max_segments=MAX_SEGMENTS - count)
        except ValueError as exc:
            error(str(exc))
            stopped = True
            break

        program_digest.update(json.dumps([modes, words], sort_keys=True, allow_nan=False,
                                         separators=(",",":")).encode("ascii")+b"\n")
        declared_mm |= "units" in modes
        declared_distance |= "distance" in modes
        relative = next_relative
        motion = next_motion
        laser = modes.get("laser", laser)
        ended = "end" in modes
        allow_duplicate_m2 = line.upper() == "M2"
        if "coolant" in modes:
            warn("M7/M8/M9 accessory behavior is not simulated.")
        if laser == "M3":
            warn("M3 constant power can fire while stationary. Only path geometry is shown.")
        if "F" in words:
            feed = words["F"]
            peak_feed = max(peak_feed, feed)
            if feed <= 0:
                error("Feed F must be positive in mm/min.")
        if "S" in words:
            power = words["S"]
            peak_power = max(peak_power, power)
            if not 0 <= power <= _MAX_POWER:
                error(f"Power S{power:g} outside the 0–1000 profile scale.")
            if power > 0 and motion == "G0" and ("X" in words or "Y" in words):
                warn("Positive S on a G0 rapid is drawn as travel. Verify laser mode.")
        if not has_move:
            continue
        if first_move:
            start_xy = (sx, sy)
            x, y = start_xy
            first_move = False
        if not declared_mm:
            warn("No G21 before motion. Millimetres assumed.")
        if not declared_distance:
            warn("No G90 before motion. Absolute work coordinates assumed.")
        if relative:
            relative_seen = True
            warn("Relative moves use the simulated position only. Use Absolute Coords for placement.")
        if not (0 <= nx <= _WIDTH and 0 <= ny <= _HEIGHT):
            error(f"X{nx:g} Y{ny:g} outside the 500 × 300 mm work area.")
        if not is_arc and (nx, ny) == (x, y):
            continue
        if "motion" in modes:
            explicit_moves += 1
        else:
            modal_moves += 1
        axis_omissions += int(("X" in words) != ("Y" in words))
        if motion != "G0" and feed <= 0:
            error("Feed motion requires a positive feed F in mm/min.")
        if motion != "G0" and laser == "M5" and power > 0:
            warn("Positive S while M3/M4 is off is drawn as travel.")
        active = power if motion != "G0" and laser != "M5" and power > 0 else 0.0
        if path is not None:
            warn("G2/G3 curves use straight chords within 0.01 mm in the XY preview.")
            direction = None
            arc_count += 1
            arc_chords += len(path)
            for u, v in path:
                length = hypot(u - x, v - y)
                if not length:
                    continue
                distance += length
                bounds = _extend(bounds, x, y, u, v)
                if active:
                    if first_power is None:
                        first_power = active
                    variable_power |= first_power != active
                    powered += length
                    powered_bounds = _extend(powered_bounds, x, y, u, v)
                segments.append([x, y, u, v, active])
                rates.append(feed)
                laser_modes.append(int(laser[1:]))
                count += 1
                x, y = u, v
            continue
        length = hypot(nx - x, ny - y)
        if motion == "G1" and not relative and length > 0.0002:
            ux, uy = (nx-x)/length, (ny-y)/length
            if direction is not None:
                vx, vy, previous_feed, previous_length, previous_power, previous_mode = direction
                if previous_feed != feed and ux*vx + uy*vy > threshold:
                    grouped_changes += 1
                    if first_change is None:
                        first_change = index
                    if (straight_example is None and abs(ux*vy-uy*vx) < 1e-12 and
                            active > 0 and active == previous_power and previous_mode == laser and
                            .001 <= length <= 500 and .001 <= previous_length <= 500 and
                            .01 <= feed/60 <= 1000 and .01 <= previous_feed/60 <= 1000):
                        straight_example = {"lengths_mm":[previous_length,length],
                                            "caps_mm_s":[previous_feed/60,feed/60], "line":index}
            direction = (ux, uy, feed, length, active, laser)
        else:
            direction = None
        distance += length
        bounds = _extend(bounds, x, y, nx, ny)
        if active:
            if first_power is None:
                first_power = active
            variable_power |= first_power != active
            if y == ny and not relative:
                horizontal += 1
                explicit_y += int("Y" in words)
                if (0.1 <= length <= 500 and 5 < feed/60 <= 500 and
                        (representative is None or length > representative["length"])):
                    representative = {"length": length, "speed": feed/60, "line": index,
                                      "explicit_y": "Y" in words}
            powered += length
            powered_bounds = _extend(powered_bounds, x, y, nx, ny)
        if count < MAX_SEGMENTS:
            segments.append([x, y, nx, ny, active])
            rates.append(feed if motion == "G1" else None)
            laser_modes.append(int(laser[1:]))
        count += 1
        x, y = nx, ny

    if stopped:
        warn(f"Partial preview. Interpretation stopped at line {index}.")
    elif laser != "M5" and not ended:
        if power > 0:
            errors.append("File ends with positive power enabled and no M5 or M2/M30.")
        else:
            warn("File ends with M3/M4 enabled at S0 and no M5 or M2/M30.")
    if not count:
        errors.append("No XY movement found.")
    elif not powered:
        warn("No powered G1/G2/G3 movement found.")
    if count > MAX_SEGMENTS:
        warn(f"Showing only the first {MAX_SEGMENTS:,} of {count:,} segments. Metrics include all interpreted moves.")

    handoff = None
    if powered_bounds is not None and not errors and not relative_seen and count <= MAX_SEGMENTS:
        left, top, right, bottom = powered_bounds
        width, height = right-left, bottom-top
        handoff = {
            "width": width, "height": height,
            "fits": width <= 490 and height <= 290,
            "fit_prompt": width > 489.5 or height > 289.5,
            "variable_power": variable_power, "horizontal": horizontal, "explicit_y": explicit_y,
            "sample": representative, "near_collinear_feed_changes": grouped_changes,
            "first_feed_change_line": first_change, "straight_pair":straight_example,
            "single_process":len({(speed,mode,edge[4]) for speed,mode,edge
                                in zip(rates,laser_modes,segments) if edge[4]})==1,
        }

    return {
        "preview_origin": "top_left",
        "start_xy":list(start_xy),
        "end_xy":[x,y],
        "program_end":ended and not stopped,
        "normalized_sha256":program_digest.hexdigest() if not errors else None,
        "modal_moves":modal_moves,
        "explicit_moves":explicit_moves,
        "single_axis_moves":axis_omissions,
        "arcs":arc_count, "arc_chords":arc_chords,
        "handoff": handoff,
        "relative_moves": relative_seen,
        "lines": lines,
        "segments": segments,
        "rates_mm_min":rates,
        "laser_modes":laser_modes,
        "segment_count": count,
        "bounds": bounds,
        "powered_bounds": powered_bounds,
        "distance_mm": distance,
        "powered_mm": powered,
        "peak_power": peak_power,
        "peak_feed_mm_min": peak_feed,
        "errors": errors,
        "warnings": warnings,
    }
