"""Read-only comparison of a PreviewStore drawing and operator observations."""
from __future__ import annotations

from ..stock_camera import VIEW_MM
from .process_review import review_process

# Laserbox 1.1.9 displays vector dimensions in tenths of a millimetre.
_MM_TOLERANCE = 0.05
_FIELDS = {"width_mm", "height_mm", "center_x_mm", "center_y_mm",
           "speed_mm_s", "power_percent", "passes", "operation"}


def _observations(values):
    if type(values) is not dict or values.keys() != _FIELDS:
        raise ValueError("Enter the stock dimensions, centre, operation, speed, power and passes.")
    if values["operation"] not in ("cut", "engrave"):
        raise ValueError("Select cut or engrave as displayed in Laserbox.")
    for key, low, high in (("speed_mm_s", 0, 330), ("power_percent", 0, 100), ("passes", 1, 10)):
        n = values[key]
        if type(n) not in (int, float) or not low <= n <= high or n != int(n):
            raise ValueError(f"Enter a whole number from {low} to {high} for {key}.")
    # Accept off-canvas observations so the report can explain clipping.
    for key in ("width_mm", "height_mm", "center_x_mm", "center_y_mm"):
        low = -1e6 if key.startswith("center") else 0
        if type(values[key]) not in (int, float) or not low <= values[key] <= 1e6:
            raise ValueError(f"Check the measured {key} in mm.")
    if not (values["width_mm"] or values["height_mm"]):
        raise ValueError("At least one measured span must be positive.")
    return values.copy()


def review_stock(preview, observed, center=None):
    """Compare one flat vector with the expected placement in editor mm, Y down.

    The caller supplies the selected PreviewStore result. Only the operator
    observations are external input. Nothing is read from the vendor editor.
    """
    observed = _observations(observed)
    if (isinstance(preview, dict) and preview.get("source") == "GRBL preview"
            and preview.get("stream_outcome") not in ("played", "captured")):
        raise ValueError("Choose a finished preview or open the saved G-code file.")
    if center is None:
        center = [axis / 2 for axis in VIEW_MM]
    process = review_process(preview, center)
    width, height = observed["width_mm"], observed["height_mm"]
    x, y = observed["center_x_mm"], observed["center_y_mm"]
    bounds = [x - width/2, y - height/2, x + width/2, y + height/2]
    fits = all(-1e-9 <= n <= limit + 1e-9 for n, limit in zip(bounds, VIEW_MM * 2))
    target_size = process["marked_size_mm"]
    size_delta = [width - target_size[0], height - target_size[1]]
    center_delta = [x - center[0], y - center[1]]
    size_match = all(abs(n) <= _MM_TOLERANCE + 1e-9 for n in size_delta)
    placement_match = all(abs(n) <= _MM_TOLERANCE + 1e-9 for n in center_delta)

    # The process table is capped. Check all marked feeds, excluding travel.
    rates, modes = set(), set()
    for rate, mode, edge in zip(preview["rates_mm_min"], preview["laser_modes"],
                                preview["segments"], strict=True):
        if edge[4] > 0:
            rates.add(rate)
            modes.add(mode)
    speed = observed["speed_mm_s"]
    request = delta = speed_match = None
    if len(rates) == 1:
        request = next(iter(rates)) / 60
        delta = speed - request
        speed_match = speed > 0 and abs(delta) < 0.5

    issues = []
    if not size_match:
        issues.append(f"Size differs from the marked paths by {size_delta[0]:+.3f} × {size_delta[1]:+.3f} mm. Check the selection and any resizing.")
    if not placement_match:
        issues.append(f"Centre differs from the target by X {center_delta[0]:+.3f}, Y {center_delta[1]:+.3f} mm.")
    if not fits:
        issues.append("The reported bounds extend outside the 490 × 290 mm stock canvas.")
    if not process["editor_marked_bounds_fit"]:
        issues.append("The original marked size extends outside the stock canvas at the target centre.")
    if preview["handoff"]["fit_prompt"]:
        issues.append("The editor may offer to resize this selection. Check its scale.")
    if not speed:
        issues.append("Laserbox shows zero speed for marked artwork.")
    if not observed["power_percent"]:
        issues.append("Laserbox shows zero power for marked artwork.")
    if request is None:
        issues.append("The preview has multiple marking speeds. One stock value cannot represent them.")
    elif speed and not speed_match:
        issues.append(f"Stock speed differs from the requested {request:.3f} mm/s by {delta:+.3f} mm/s.")
    if preview["handoff"]["variable_power"] or len(modes) > 1:
        issues.append("The preview varies power or laser mode. One stock setting cannot convey all requests.")
    if preview.get("scans", {}).get("detected"):
        issues.append("Possible scan lines. Vector import loses image and fill settings.")
    if preview.get("review", {}).get("possible_repeats") or observed["passes"] > 1:
        issues.append("Review repeated linework and stock passes together for unintended repetition.")

    return dict(
        schema=1, revision=process["revision"], source="operator", observed=observed,
        target_center_mm=process["editor_center_mm"], target_size_mm=target_size,
        size_delta_mm=size_delta, center_delta_mm=center_delta,
        observed_bounds_mm=bounds, fits=fits, target_fits=process["editor_marked_bounds_fit"],
        size_match=size_match, placement_match=placement_match, tolerance_mm=_MM_TOLERANCE,
        request_mm_s=request, speed_delta_mm_s=delta, speed_match=speed_match,
        issues=issues, notes=[
            "Operator entries only. Check orientation and individual paths visually. The centre is measured from the top left.",
            "Size and centre use ±0.05 mm per axis. Speed compares the whole mm/s display with a single requested feed.",
            "Operation, passes, material and focus are editor settings. Power percentages have no established equivalence.",
        ],
    )
