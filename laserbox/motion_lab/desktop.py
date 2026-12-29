"""Offline Laserbox desktop 1.1.9 parameter analysis for flat MLP education jobs."""
import math


_DENSITIES = {115: 126.984, 140: 148.148, 190: 177.778, 215: 222.222, 300: 296.296}


def _number(name, value):
    if type(value) not in (int, float) or not -1e20 < value < 1e20:
        raise ValueError(f"{name} must be a finite number of magnitude below 1e20")
    return float(value)


def desktop_parameters(speed_mm_s, operation, *, line_density=300, max_acceleration=16,
                       left_mm=None):
    """Return numeric worker parameters. P values use arbitrary numeric units.

    Raster line_density is the app's integer bitmap setting. Optional left_mm
    denotes the leftmost retained row sample in pre-clamp worker coordinates.
    """
    feed = 60 * _number("speed_mm_s", speed_mm_s)
    if feed <= 0 or operation not in ("vector", "raster"):
        raise ValueError("expected positive speed and vector or raster operation")
    raster = operation == "raster"
    high = raster and feed > 5000
    pitch = left = right = maximum = None
    if raster:
        density = _number("line_density", line_density)
        if not density.is_integer() or density <= 0:
            raise ValueError("line_density must be a positive integer")
        pitch = 0.5 / (_DENSITIES.get(density, density) / 20)
        x, y = min(1000, max(10, math.floor(math.sqrt(feed)))), 10
        right = 20
        if left_mm is not None:
            left = min(20, max(0, _number("left_mm", left_mm)))
    else:
        maximum = 16 if max_acceleration is None else _number("max_acceleration", max_acceleration)
        if maximum < 10:
            maximum = 16
        # The desktop interpolates up to 5000, then extrapolates without a cap.
        raw = 10 + (max(0, feed - 2000) / 3000) * (maximum - 10)
        # toFixed(1) rounds a tie upward from the exact binary64 input.
        n, d = raw.as_integer_ratio()
        x = y = ((10 * n + d // 2) // d) / 10

    return {
        "feed_mm_min": feed,
        "m32_p": x,
        "m33_p": y,
        "m34_s": int(high),
        "rapid_mm_min": 15000 if high else 8000,
        "vector_max_setting": maximum,
        "vector_extrapolated": not raster and feed > 5000,
        "pitch_mm": pitch,
        "overscan_mm": 20 if raster else None,
        "left_overscan_mm": left,
        "right_overscan_mm": right,
        "left_clipped": left < 20 if left is not None else None,
    }
