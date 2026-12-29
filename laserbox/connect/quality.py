"""Read-only statistics for manually measured scan pairs and paired widths."""
from __future__ import annotations

from collections import defaultdict
from statistics import median, stdev

MAX_MEASUREMENTS = 256
MAX_SPEEDS = 16
_SCAN = ("speed_mm_s", "separation_mm")
_GEOMETRY = ("nominal_hole_mm", "measured_hole_mm", "nominal_outside_mm", "measured_outside_mm")


def _values(rows, fields):
    expected = set(fields)
    for number, row in enumerate(rows, 1):
        if not isinstance(row, dict) or row.keys() != expected:
            raise ValueError(f"Row {number} requires exactly {', '.join(fields)}.")
        for field in fields:
            value = row[field]
            low = -1e6 if field == "separation_mm" else 1e-6
            if type(value) not in (int, float) or not low <= value <= 1e6:
                raise ValueError(f"Row {number} needs a number from {low:g} to 1e6 for {field}.")
        yield tuple(float(row[field]) for field in fields)


def _stats(values):
    """Median, range, repeatability and indices of possible outliers."""
    center = median(values)
    if len(values) < 2:
        return center, None, None, set()
    deviations = [abs(x - center) for x in values]
    # Modified z-score above 3.5. With tied readings, flag deviations
    # beyond numerical roundoff without estimating a nonzero noise floor.
    limit = max(1e-9, 3.5 * median(deviations) / 0.67449)
    flags = {i for i, d in enumerate(deviations) if d > limit}
    return center, round(max(values) - min(values), 9), round(stdev(values), 9), flags


def _compare_endpoints(groups, by_speed, findings):
    """Compare observed groups only. There is no pairing across speeds."""
    if len(by_speed) == 1:
        findings.append("Only one speed was measured. A comparison across speeds is unavailable.")
        return None
    first, last = by_speed[0], by_speed[-1]
    slow, fast = first["speed_mm_s"], last["speed_mm_s"]
    findings.append(f"Median separation was {first['separation_mm']:g} mm at {slow:g} mm/s "
                    f"and {last['separation_mm']:g} mm at {fast:g} mm/s.")
    if first["insufficient_data"] or last["insufficient_data"]:
        findings.append("The lowest or highest speed lacks consistent repeats for an endpoint comparison.")
        return None

    # Each supported group has a consistent sign, so the absolute median
    # is also the median absolute displacement from the pair midpoint.
    low = [abs(x) for x in groups[slow]]
    high = [abs(x) for x in groups[fast]]
    change = round(median(high) - median(low), 9)
    deviation_change = round(last["uncertainty_mm"] - first["uncertainty_mm"], 9)
    overlap = max(min(low), min(high)) <= min(max(low), max(high))
    relation = "overlap" if overlap else "are disjoint"
    findings.append(f"From lowest to highest speed, median absolute offset changed by {change:+g} mm. "
                    f"Repeat standard deviation went from {first['uncertainty_mm']:g} "
                    f"to {last['uncertainty_mm']:g} mm. Observed absolute offset ranges {relation}.")
    return dict(low_speed_mm_s=slow, high_speed_mm_s=fast, absolute_offset_change_mm=change,
                uncertainty_change_mm=deviation_change, absolute_offset_ranges_overlap=overlap)


def _scanning(rows, findings):
    groups = defaultdict(list)
    for speed, separation in _values(rows, _SCAN):
        groups[speed].append(separation / 2)
        if len(groups) > MAX_SPEEDS:
            raise ValueError(f"Compare at most {MAX_SPEEDS} distinct speeds at a time.")

    by_speed = []
    for speed, offsets in sorted(groups.items()):
        offset, spread, uncertainty, flags = _stats(offsets)
        reversal = min(offsets) < 0 < max(offsets)
        by_speed.append(dict(
            speed_mm_s=speed, sample_count=len(offsets), separation_mm=round(2 * offset, 9),
            offset_mm=round(offset, 9), spread_mm=spread, uncertainty_mm=uncertainty,
            outlier_count=len(flags), sign_reversal=reversal,
            insufficient_data=len(offsets) < 3 or bool(flags) or reversal,
        ))
    findings.append("Offset is half the forward-minus-reverse separation. Its sign follows the measurement axis.")
    reversals = [f"{g['speed_mm_s']:g}" for g in by_speed if g["sign_reversal"]]
    if reversals:
        findings.append(f"The separation changes sign among repeats at {', '.join(reversals)} mm/s. "
                        "Check direction labels and spread before interpreting a near-zero median.")
    offsets = [g["offset_mm"] for g in by_speed]
    median_reversal = min(offsets) < 0 < max(offsets)
    if median_reversal:
        findings.append("Median offset reverses direction across speeds. Check the sign convention "
                        "before comparing the magnitudes.")
    if any(group["sample_count"] < 3 for group in by_speed):
        findings.append("At least one speed has fewer than three measurements.")
    summary = dict(by_speed=by_speed, outlier_count=sum(g["outlier_count"] for g in by_speed),
                   median_sign_reversal=median_reversal,
                   endpoint_comparison=_compare_endpoints(groups, by_speed, findings))
    return summary, any(group["insufficient_data"] for group in by_speed)


def _check_model(pairs, scale, kerf, findings):
    """Quantify sensitivity and compare all observations with the common model."""
    # Common bias in both readings changes scale by 2*bias / (hole + outside).
    sensitivity = 200 / min(hole + outside for hole, _, outside, _ in pairs)
    findings.append("At the shortest combined nominal width, a shared 0.001 mm measurement bias "
                    f"would shift the scale estimate by {sensitivity * .001:g} percentage points.")
    if len(pairs) == 1:
        return False

    miss = 0
    impossible = False
    for hole, h, outside, o in pairs:
        predicted_hole = scale * hole + kerf
        predicted_outside = scale * outside - kerf
        miss = max(miss, abs(h - predicted_hole), abs(o - predicted_outside))
        if min(predicted_hole, predicted_outside) <= 0:
            impossible = True
    findings.append("The largest difference between an observed width and the median model "
                    f"is {round(miss, 9):g} mm.")
    if impossible:
        findings.append("The median model predicts a zero or negative width for at least one pair.")
    return impossible


def _geometry(rows, findings):
    kerfs, scales = [], []
    pairs = list(_values(rows, _GEOMETRY))
    for hole, measured_hole, outside, measured_outside in pairs:
        # Measured hole = scale * hole + kerf, outside = scale * outside - kerf.
        scale = (measured_hole + measured_outside) / (hole + outside)
        kerfs.append(measured_hole - scale * hole)
        scales.append(scale)
    # Use the unrounded model for width predictions. Round the inputs to
    # repeatability checks to avoid treating numerical noise as a sign change.
    model_scale, model_kerf = median(scales), median(kerfs)
    kerfs = [round(k, 9) for k in kerfs]
    errors = [round((s - 1) * 100, 9) for s in scales]
    kerf, kerf_spread, kerf_uncertainty, kerf_flags = _stats(kerfs)
    error, scale_spread, scale_uncertainty, scale_flags = _stats(errors)
    flags = kerf_flags | scale_flags
    findings.append(f"Median full kerf is {kerf:g} mm. Median scale error is {error:g}%. "
                    "The model assumes the same axis, scale and uncompensated kerf for both widths.")
    impossible = _check_model(pairs, model_scale, model_kerf, findings)
    if len(rows) < 3:
        findings.append("Fewer than three paired measurements are available.")
    if min(kerfs) < 0:
        findings.append("A negative kerf conflicts with this model. Check the paired widths and prior compensation.")
    # Balanced, conflicting clusters can evade a median-deviation outlier check.
    kerf_conflict = kerf_spread is not None and kerf_spread > 0 and kerf_spread >= abs(kerf)
    scale_conflict = scale_spread is not None and scale_spread > 0 and scale_spread >= abs(error)
    if kerf_conflict:
        findings.append("Kerf range reaches or exceeds the median kerf magnitude. "
                        "Check for mixed conditions or paired widths from different axes.")
    if min(errors) < 0 < max(errors):
        findings.append("Scale estimates disagree on expansion versus contraction. Check the width pairs.")
    elif scale_conflict:
        findings.append("Scale error range reaches or exceeds the median error magnitude. "
                        "A single scale estimate poorly describes these pairs.")
    summary = dict(kerf_mm=round(kerf, 9), scale_error_pct=round(error, 9),
                   kerf_spread_mm=kerf_spread, scale_spread_pct=scale_spread,
                   kerf_uncertainty_mm=kerf_uncertainty, scale_uncertainty_pct=scale_uncertainty,
                   outlier_count=len(flags))
    insufficient = len(rows) < 3 or bool(flags) or min(kerfs) < 0 or impossible or kerf_conflict or scale_conflict
    return summary, insufficient


def analyze_measurements(data):
    """Analyze one bounded JSON batch. See analysis/preview/quality_lab.md for conventions."""
    if not isinstance(data, dict) or data.keys() != {"mode", "measurements"}:
        raise ValueError("Expected a mode and a measurements array.")
    mode, rows = data["mode"], data["measurements"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_MEASUREMENTS:
        raise ValueError(f"Provide 1 to {MAX_MEASUREMENTS} measurements.")
    findings = []
    if mode == "scanning_offset":
        units = {"length": "mm", "speed": "mm/s"}
        summary, insufficient = _scanning(rows, findings)
    elif mode == "geometry":
        units = {"length": "mm", "scale_error": "%"}
        summary, insufficient = _geometry(rows, findings)
    else:
        raise ValueError("Choose scanning_offset or geometry.")
    count = summary["outlier_count"]
    if count:
        label = "outlier" if count == 1 else "outliers"
        findings.append(f"The analysis retained {count} possible {label}.")
    findings.append("Uncertainty is the sample standard deviation of repeats. Instrument error is unknown.")
    return dict(mode=mode, units=units, sample_count=len(rows), summary=summary, findings=findings,
                insufficient_data=insufficient)
