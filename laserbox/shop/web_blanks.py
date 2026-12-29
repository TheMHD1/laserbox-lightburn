"""Dashboard routes for designs on loose blanks. Finding and placing are in blanks.py.

The list of blanks and every preview stay in this process. A correction or a preview names the
exact list the page is showing, so an old tab cannot act on a newer photo.
"""
from __future__ import annotations

from . import blanks, printcut as pc
from .trace import Drafts
from .web_align import beam_note, open_beam
from .web_printcut import check_item, confirm_item, design, file_item, lightburn_item, look, notes, same_beam

_photos, _designs = Drafts(limit=4), Drafts(limit=4)


def status(app, params):
    return {"beam": beam_note(open_beam(app))}


def load(app, params):
    """Keep one design in memory and say which line colours it has."""
    found = look(app, params)
    return {**found, "design": _designs.add("", design(params))}


def _list(item, beam):
    """The blanks as the page draws them, outlines in photo mm."""
    found, thickness = item["found"], item["thickness"]
    rows = [{**{k: b[k] for k in ("id", "source", "shape", "width", "height", "usable", "matches", "selected", "reasons")},
             "can_accept": not b["usable"] and not {"edge", "sheet", "inside"} & set(b["codes"]),
             "centre": [round(v, 2) for v in b["centre"]],
             "outline": [[round(v, 3) for v in beam.bed_to_photo(x, y, thickness)] for x, y in b["outline"]]}
            for b in found["blanks"]]
    points = [p for b in found["blanks"] if b["usable"] for p in b["outline"]]
    return {"list": found["detection_id"], "ok": found["ok"], "reason": found["reason"], "blanks": rows,
            "warnings": notes(found), "beam": beam_note(beam, thickness, points)}


def find(app, params):
    """One photo and every separate piece on it."""
    thickness = pc.number(params.get("thickness"), "material thickness", 0, 20)
    beam, picture = open_beam(app), app.bed_photo(thickness)
    found = blanks.detect(picture, beam, thickness, wanted=params.get("wanted"))
    item = {"found": found, "picture": picture, "thickness": thickness, "beam": beam.created,
            "svg": None, "shown": None, "result": None, "sent": False}
    return {"photo": _photos.add("", item), **_list(item, beam)}


def _item(app, params):
    """The photo and list the page is showing."""
    item = _photos.peek(params.get("photo"))
    same_beam(app, item)
    if params.get("list") != item["found"]["detection_id"]:
        raise ValueError("The list of blanks changed in another window. Take a new photo.")
    return item, open_beam(app)


def correct(app, params):
    item, beam = _item(app, params)
    item.update(found=blanks.correct(item["found"], params.get("edits"), beam), shown=None, result=None)
    return _list(item, beam)


def preview(app, params):
    """The design on every chosen blank. Exports nothing."""
    item, beam = _item(app, params)
    svg, ids, turns = _designs.peek(params.get("design")), params.get("ids"), params.get("turns")
    if not isinstance(ids, list) or not all(type(i) is int for i in ids) or not isinstance(turns or {}, dict):
        raise ValueError("Choose the blanks again.")
    shown = blanks.preview(svg, item["found"], beam, ids=ids, turns=turns, margin_mm=params.get("margin"),
                           cut_colours=params.get("colours"))
    item.update(svg=svg, shown=shown, result=None)      # "sent" stays: LightBurn may hold a copy
    used = [p for b in item["found"]["blanks"] if b["id"] in ids for p in b["outline"]]
    return {"preview": shown["preview_id"], "ok": shown["ok"], "reason": shown["reason"], "bounds": shown["bounds_mm"],
            "lines": shown["overlay"]["lines"], "warnings": notes(shown),
            "placements": [{k: p[k] for k in ("id", "clearance_mm", "fits", "reason")} for p in shown["placements"]],
            "beam": beam_note(beam, item["thickness"], used)}


def confirm(app, params):
    item, _ = _item(app, params)
    return confirm_item(item, params, blanks.export)


ROUTES = {"blanks/status": status, "blanks/design": load, "blanks/find": find, "blanks/correct": correct,
          "blanks/preview": preview, "blanks/confirm": confirm,
          "blanks/picture": lambda app, params: ("image/jpeg", _photos.peek(params.get("photo"))["picture"]),
          "blanks/file": lambda app, params: file_item(_photos.peek(params.get("photo"))),
          "blanks/lightburn": lambda app, params: lightburn_item(app, _photos.peek(params.get("photo")), params),
          "blanks/check": lambda app, params: check_item(app, _photos.peek(params.get("photo")))}
