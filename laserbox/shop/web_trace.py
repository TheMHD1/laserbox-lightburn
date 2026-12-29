"""Dashboard routes for tracing a drawing. The tracing itself is in trace.py.

A photo, the thickness it was corrected for and what was found in it stay together in this
process, so the tracing always uses the thickness of the photo the owner sees. The lines can
leave only after the owner has confirmed the exact preview that was shown.
"""
from __future__ import annotations

from .trace import LIMITS, Drafts, TraceDesk
from .web_align import beam_note, number, open_beam
from .web_printcut import file_item, lightburn_item, same_beam

OPTIONS = ("region", "mode", "threshold", "smallest_mm", "join_mm", "smooth_mm")
_desk, _photos = TraceDesk(), Drafts(limit=4)


def take_photo(app, params, photos, name, low=0):
    """One bed photo kept with its thickness. Returns what the page needs. Also used by web_offcuts."""
    thickness = round(number(params, "thickness", name, low, 20), 1)      # the camera works in 0.1 mm steps
    beam = open_beam(app)
    item = {"picture": app.bed_photo(thickness), "thickness": thickness, "beam": beam.created}
    return {"photo": photos.add("", item), "thickness": thickness, "beam": beam_note(beam, thickness)}


def corners(box):
    left, top, right, bottom = box
    return (left, top), (right, top), (right, bottom), (left, bottom)


def own_warnings(warnings):
    """The rest is said by beam_note, which the page always shows."""
    return [text for text in warnings if "matched to the beam" not in text]


def status(app, params):
    return {"beam": beam_note(open_beam(app)), "limits": LIMITS}


def photo(app, params):
    return take_photo(app, params, _photos, "the height of the paper")


def find(app, params):
    """The lines in the chosen area, as a preview. "ok" is False with a reason when there are none."""
    item = _photos.peek(params.get("photo"))
    same_beam(app, item)
    item.update(shown=None, result=None, sent=False)
    beam, thickness = open_beam(app), item["thickness"]
    options = {key: params[key] for key in OPTIONS if params.get(key) is not None}
    found = _desk.detect(item["picture"], {**options, "thickness": thickness}, beam)
    if not found["ok"]:
        return found
    item["shown"] = found["id"]
    keep = ("ok", "id", "digest", "overlay", "bounds", "size_mm", "length_mm", "mode", "threshold",
            "specks_removed", "limits")
    return {**{key: found[key] for key in keep}, "warnings": own_warnings(found["warnings"]),
            "beam": beam_note(beam, thickness, corners(found["bounds"]))}


def confirm(app, params):
    """The owner agrees with the lines on the screen. Makes the file, sends nothing."""
    item = _photos.peek(params.get("photo"))
    same_beam(app, item)
    if item.get("shown") is None or item["shown"] != params.get("id"):
        raise ValueError("The preview has changed. Look at it again before confirming.")
    answer = _desk.confirm(params["id"], params.get("digest"))
    if not answer["ok"]:
        return answer
    made = _desk.export(params["id"])
    if not made["ok"]:
        return made
    item.update(result={"svg": made["svg"], "filename": made["filename"], "bounds_mm": made["bounds"],
                        "lightburn": {"upload": {k: v for k, v in made["upload"].items() if k != "filename"}}},
                sent=False)
    left, top, right, bottom = made["bounds"]
    return {"ok": True, "file": made["filename"], "steps": [
        "In LightBurn, import the file and keep everything selected.",
        f"Check that the size is {right-left:.2f} x {bottom-top:.2f} mm.",
        "To put it where the paper was, choose the centre point in the position control and type "
        f"X {made['upload']['position_x']:.2f} and Y {made['upload']['position_y']:.2f} mm."]}


def _item(params):
    item = _photos.peek(params.get("photo"))
    if item.get("result") is None:
        raise ValueError("Confirm the preview first.")
    return item


ROUTES = {"trace/status": status, "trace/photo": photo, "trace/find": find, "trace/confirm": confirm,
          "trace/picture": lambda app, params: ("image/jpeg", _photos.peek(params.get("photo"))["picture"]),
          "trace/file": lambda app, params: file_item(_item(params)),
          "trace/lightburn": lambda app, params: lightburn_item(app, _item(params), params)}
