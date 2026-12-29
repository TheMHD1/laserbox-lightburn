"""Dashboard routes for the offcut shelf. Outlines, storage and placement are in offcuts.py.

A photo stays with the thickness it was corrected for, and a search stays with the design it was
made for, so a later click cannot mix them up. Nothing here sends a job.
"""
from __future__ import annotations

import threading

from . import printcut as pc
from .offcuts import OffcutDesk, Shelf, artwork_from_segments, placed
from .trace import Drafts
from .web_align import beam_note, number, open_beam, shop_folder
from .web_printcut import design, look, same_beam
from .web_trace import own_warnings, take_photo

_photos, _searches = Drafts(limit=4), Drafts(limit=8)
_desks, _lock = {}, threading.Lock()


def desk(app):
    """One desk for each folder. It holds the previews that wait for a decision."""
    folder = shop_folder(app)
    with _lock:
        return _desks.setdefault(str(folder), OffcutDesk(Shelf(folder)))


def shelf(app, params):
    """The pieces of one kind, newest first, with the materials to choose from."""
    beam = beam_note(open_beam(app))
    if app.support is None:
        return {"ok": True, "ready": False, "pieces": [], "materials": [], "counts": {}, "beam": beam}
    found = desk(app).list(("shelf", "used", "deleted"))
    if not found["ok"]:
        return {**found, "ready": True, "beam": beam}
    pieces, show = found["pieces"], params.get("show", "shelf")
    return {"ok": True, "ready": True, "beam": beam, "pieces": [p for p in pieces if p["status"] == show],
            "materials": sorted({p["material"] for p in pieces if p["status"] == "shelf"}, key=str.casefold),
            "counts": {kind: sum(p["status"] == kind for p in pieces) for kind in ("shelf", "used", "deleted")}}


# ------------------------------------------------------------------- a new piece

def photo(app, params):
    return take_photo(app, params, _photos, "the thickness", low=.1)


def _shown(answer, item, beam):
    """An outline as the page draws it, on the photo."""
    if not answer["ok"]:
        return answer
    pieces = [{**{k: p[k] for k in ("index", "size_mm", "area_mm2", "warnings", "touches", "edge_error_mm")},
               **p["overlay"]} for p in answer["pieces"]]
    points = [q for p in answer["pieces"] for q in p["outline"]]
    return {"ok": True, "id": answer["id"], "digest": answer["digest"], "pieces": pieces,
            "warnings": own_warnings(answer["warnings"]), "beam": beam_note(beam, item["thickness"], points)}


def _photo_item(app, params):
    item = _photos.peek(params.get("photo"))
    same_beam(app, item)
    return item, open_beam(app)


def find(app, params):
    """Outline the sheets in the photo. "ok" is False with a reason when the photo is unclear."""
    item, beam = _photo_item(app, params)
    return _shown(desk(app).detect(item["picture"], thickness=item["thickness"], beam_map=beam), item, beam)


def manual(app, params):
    """The outline the owner marked corner by corner."""
    item, beam = _photo_item(app, params)
    drawing = {"outline": params.get("outline"), "holes": params.get("holes") or []}
    return _shown(desk(app).manual(drawing, photo=item["picture"], thickness=item["thickness"], beam_map=beam),
                  item, beam)


def confirm(app, params):
    return desk(app).confirm(params.get("id"), params.get("digest"), piece=params.get("piece", 0),
                             allow=params.get("allow") or ())


def save(app, params):
    return desk(app).save(params.get("id"), {"material": params.get("material"), "note": params.get("note") or ""})


# ------------------------------------------------------------------- the shelf

def update(app, params):
    changes = {key: params[key] for key in ("status", "note", "material") if key in params}
    return desk(app).update(params.get("piece"), changes)


def erase(app, params):
    return desk(app).purge(params.get("piece"), confirm=params.get("confirm") is True)


# ------------------------------------------------------------- a place for a design

def _artwork(app, params):
    """The design as a size, an SVG file, or the drawing on the Toolpath page."""
    source = params.get("source")
    if source == "size":
        return {"width": number(params, "width", "a width", 1, 490), "height": number(params, "height", "a height", 1, 490)}
    if source == "file":
        art = pc.Artwork(design(params), params.get("colours"))
        return {"paths": [{"points": points, "closed": closed} for _, _, lines in art.shapes for closed, points in lines]}
    if source == "toolpath":
        shown = app.preview.result()
        if not shown or not shown.get("handoff"):
            raise ValueError("There is no complete drawing on the Toolpath page. Load one there first.")
        return artwork_from_segments(shown["segments"])
    raise ValueError("Choose what you want to cut.")


def _search(params):
    margin = number(params, "margin", "a margin", 0, 100)
    return margin, {"rotate": "any" if params.get("turn", True) else "none"}


def fit(app, params):
    """Pieces on the shelf with room for the design, smallest first."""
    art = _artwork(app, params)
    margin, options = _search(params)
    thickness = None if params.get("thickness") is None else number(params, "thickness", "the thickness", .1, 21)
    found = desk(app).fit(art, margin, material=params.get("material") or None, thickness=thickness, **options)
    if not found["ok"]:
        return found
    for match in found["matches"]:
        at = match["placement"]
        match["lines"] = placed(art, at["center"], at["rotation_deg"])
    return {**found, "search": _searches.add("", {"art": art, "matches": found["matches"]})}


def fit_on_bed(app, params):
    """A place on the confirmed outline of the sheet that lies on the bed now."""
    item, beam = _photo_item(app, params)
    art = _artwork(app, params)
    margin, options = _search(params)
    found = desk(app).fit_on_bed(params.get("id"), art, margin, **options)
    if not found["ok"]:
        return found
    at, thickness = found["placement"], item["thickness"]
    lines = placed(art, at["center"], at["rotation_deg"])
    points = [q for line in lines for q in line["points"]]
    return {**found, "beam": beam_note(beam, thickness, points),
            "lines": [{"closed": line["closed"], "points": [[round(v, 2) for v in beam.bed_to_photo(x, y, thickness)]
                                                             for x, y in line["points"]]} for line in lines]}


def use(app, params):
    """What cutting one found design would take from its piece. Changes nothing."""
    search, number_ = _searches.peek(params.get("search")), params.get("match")
    if type(number_) is not int or not 0 <= number_ < len(search["matches"]):
        raise ValueError("Search again and choose a piece.")
    match = search["matches"][number_]
    at = match["placement"]
    return desk(app).preview_use(match["piece"]["id"], search["art"], at["center"], at["rotation_deg"],
                                 job=str(params.get("job") or "")[:120])


def used(app, params):
    return desk(app).confirm_use(params.get("id"), params.get("digest"))


ROUTES = {"offcuts/shelf": shelf, "offcuts/photo": photo, "offcuts/find": find, "offcuts/manual": manual,
          "offcuts/confirm": confirm, "offcuts/save": save, "offcuts/update": update, "offcuts/erase": erase,
          "offcuts/look": look, "offcuts/fit": fit, "offcuts/fit_on_bed": fit_on_bed, "offcuts/use": use,
          "offcuts/used": used,
          "offcuts/picture": lambda app, params: ("image/jpeg", _photos.peek(params.get("photo"))["picture"])}
