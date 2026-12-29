"""Local geometry handoff to a vector editor or the stock Laserbox app."""
from __future__ import annotations

import math


def artwork_svg(preview):
    """The installed preview profile and SVG share a top-left origin and Y down."""
    if (not preview or preview.get("errors") or preview.get("relative_moves")
            or not preview.get("program_end")):
        raise ValueError("Use a complete absolute preview without errors.")
    if preview.get("source")=="GRBL preview" and preview.get("stream_outcome") not in ("captured","played"):
        raise ValueError("Use a finished LightBurn preview or open the saved G-code file.")
    segments = preview.get("segments") or []
    if len(segments) != preview.get("segment_count"):
        raise ValueError("The preview is truncated.")
    commands = []
    previous = None
    for x, y, u, v, s in segments:
        if not all(math.isfinite(z) for z in (x, y, u, v, s)) or not (
            0 <= x <= 500 and 0 <= u <= 500 and 0 <= y <= 300 and 0 <= v <= 300 and 0 <= s <= 1000
        ):
            raise ValueError("Invalid artwork geometry.")
        if not s:
            previous = None
            continue
        if previous != (x, y):
            commands.append(f"M{x:.6f} {y:.6f}")
        commands.append(f"L{u:.6f} {v:.6f}")
        previous = u, v
    if not commands:
        raise ValueError("There is no marked geometry in this preview.")
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="500mm" height="300mm" viewBox="0 0 500 300">'
            '<title>Laserbox geometry only</title><desc>Marked geometry only. Check size and placement.</desc>'
            '<path stroke="#184643" fill="none" stroke-width="0.1" d="' +
            ' '.join(commands) + '"/></svg>').encode()
