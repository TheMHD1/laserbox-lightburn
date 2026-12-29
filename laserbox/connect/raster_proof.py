"""Render a local proof of requested scan levels from nominal XY geometry."""
from __future__ import annotations

from math import ceil

from ..preview import MAX_SEGMENTS
from .scanlines import review_scanlines

MAX_SIDE = 8192
MAX_PIXELS = 16 * 1024 * 1024


def _checked_scan(preview):
    if (not isinstance(preview, dict) or preview.get("errors") != []
            or preview.get("program_end") is not True or preview.get("relative_moves") is not False
            or preview.get("preview_origin") != "top_left" or preview.get("start_xy") != [0, 0]
            or not preview.get("handoff") or preview.get("arcs") != 0):
        raise ValueError("Use a complete absolute top-left preview with straight scan moves.")
    streamed = preview.get("source") == "GRBL preview" or "stream_outcome" in preview
    if streamed and preview.get("stream_outcome") not in ("captured", "played"):
        raise ValueError("Wait for a completed preview or open the saved file.")

    count = preview.get("segment_count")
    segments = preview.get("segments")
    rates = preview.get("rates_mm_min")
    modes = preview.get("laser_modes")
    if (type(count) is not int or not 1 <= count <= MAX_SEGMENTS
            or any(not isinstance(a, (list, tuple)) or len(a) != count
                   for a in (segments, rates, modes))):
        raise ValueError(f"Expected a complete preview with at most {MAX_SEGMENTS:,} moves.")

    # Recheck nominal coordinate and power limits, and derive the scan from
    # the actual moves. The stored summary alone cannot validate a proof.
    scan = review_scanlines(segments)
    if not scan["detected"] or scan["other_marked_segments"]:
        raise ValueError("The proof requires all marks to form one axis-aligned raster or fill.")
    if scan["repeated_rows"] or scan["steps"] != scan["rows"] - 1:
        raise ValueError("Use a single scan group without repeated rows or passes.")

    previous = (0, 0)
    for (x, y, u, v, power), rate, mode in zip(segments, rates, modes):
        if ((x, y) != previous or type(mode) is not int or mode not in (3, 4, 5)
                or (rate is not None and (type(rate) not in (float, int) or not 0 < rate < float("inf")))
                or (power and (rate is None or mode == 5))):
            raise ValueError("Expected continuous movement with valid feed and laser state.")
        previous = u, v
    if list(previous) != preview.get("end_xy") or scan["marked_bounds"] != preview.get("powered_bounds"):
        raise ValueError("Preview geometry does not match its summary.")
    return scan


def _rows(segments, axis):
    """Group by nominal position, independent of sweep direction or order."""
    rows = {}
    for edge in segments:
        if edge[4]:
            a, b = edge[axis], edge[axis + 2]
            rows.setdefault(edge[1 - axis], []).append((min(a, b), max(a, b), edge[4]))
    return rows


def _grid(rows, low, high):
    positions = sorted(rows)
    count = len(positions)
    pitch = (positions[-1] - positions[0]) / (count - 1)
    # Even one misplaced line would shift the entire remainder of the proof.
    # Check cumulative drift as well as the detector's local median gap test.
    if pitch / 2 <= 0 or any(abs(pos - (positions[0] + i * pitch)) > .05 * pitch
                             for i, pos in enumerate(positions)):
        raise ValueError("Scan positions must have a uniform, unambiguous pitch.")

    # Start with roughly square pixels. Finer changes and white gaps
    # need at least one sample each. Adjacent identical moves form one run.
    step = pitch
    for pos in positions:
        runs = []
        for a, b, s in sorted(rows[pos]):
            if runs and a == runs[-1][1] and s == runs[-1][2]:
                runs[-1] = runs[-1][0], b, s
            else:
                if runs and a > runs[-1][1]:
                    step = min(step, a - runs[-1][1])
                runs.append((a, b, s))
        step = min(step, min(b - a for a, b, _ in runs))
        for margin in (runs[0][0] - low, high - runs[-1][1]):
            if margin > 0:
                step = min(step, margin)
        rows[pos] = runs

    span = high - low
    # Discard floating-point noise around whole pixel counts. Check the
    # ratio before ceil since subnormal spacing can produce infinity.
    ratio = round(span / step, 7)
    if count > MAX_SIDE or ratio > MAX_SIDE:
        raise ValueError(f"The raster proof exceeds {MAX_SIDE:,} pixels on one side.")
    samples = max(1, ceil(ratio))
    if samples * count > MAX_PIXELS:
        raise ValueError(f"The raster proof exceeds {MAX_PIXELS:,} pixels.")
    return positions, pitch, samples, span / samples


def rasterize(preview):
    """Return a Pillow L image and compact JSON metadata, or raise ValueError.

    Coordinates use the preview's top-left orientation. Bounds describe the
    nominal outer pixel edges in mm. The cross-scan extent includes half a
    pitch beyond each outer row centre. No source image or job is recovered.
    """
    scan = _checked_scan(preview)
    axis = 0 if scan["axis"] == "X" else 1
    rows = _rows(preview["segments"], axis)
    bounds = list(scan["bounds"])
    low, high = bounds[axis], bounds[axis + 2]
    positions, pitch, samples, step = _grid(rows, low, high)
    bounds[1 - axis] -= pitch / 2
    bounds[3 - axis] += pitch / 2
    size = (len(rows), samples) if axis else (samples, len(rows))
    try:
        from PIL import Image
    except ImportError as exc:
        raise ValueError("The raster proof requires Pillow.") from exc
    image = Image.new("L", size, 255)
    for index, position in enumerate(positions):
        for a, b, power in rows[position]:
            # Round the same boundary identically on forward and reverse
            # sweeps. Pillow paste boxes exclude the right and bottom edges.
            # Resolve half-pixel ties to the higher coordinate every time.
            # Ties to even could erase a one-pixel interval between two ties.
            start = int(round((a - low) / step, 7) + .5)
            end = int(round((b - low) / step, 7) + .5)
            box = (index, start, index + 1, end) if axis else (start, index, end, index + 1)
            image.paste(min(254, round(255 * (1000 - power) / 1000)), box)

    return image, {
        "width": size[0], "height": size[1], "bounds": bounds,
        "marked_bounds": scan["marked_bounds"], "pixel_mm": [pitch, step] if axis else [step, pitch],
        "pitch_mm": pitch, "axis": scan["axis"], "kind": scan["kind"],
        "rows": len(rows), "direction": scan["direction"], "power_levels": scan["power_levels"],
        "interpretation": (
            "Nominal top-left XY in mm. White is blank. Darker pixels indicate higher requested levels "
            "up to black at S1000. Blank margins may include positioning."
        ),
    }
