"""Dashboard routes for print and cut. Marks, fitting and placing are in printcut.py.

Layouts, found marks and previews stay in this process. The browser gets an id and what to draw.
The placed cut lines exist only after the owner confirms the exact preview they were shown.
web_blanks.py uses the shared part: reading a design, confirming, LightBurn and the job check.
"""
from __future__ import annotations

from base64 import b64decode, b64encode
import json
import re
import secrets
import time

from . import printcut as pc
from .trace import Drafts, private_folder, write_private
from .web_align import beam_note, laser_state, open_beam, shop_folder
from ..lightburn_rest import LightBurnError
from ..live_api import LiveDown

LIVE_DEVICE = "Laserbox LIVE"        # laserbox/lightburn_profile.py
KEEP_SHEETS = 40
_photos = Drafts(limit=6)


# ------------------------------------------------------------------- shared part

def design(params):
    """The SVG bytes a page sent as base64, so its own character set survives."""
    text = params.get("svg")
    if not isinstance(text, str) or not text:
        raise ValueError("Choose an SVG file first.")
    try:
        data = b64decode(text, validate=True)
    except ValueError:
        raise ValueError("The file did not arrive complete. Choose it again.") from None
    if len(data) > pc.MAX_SVG:
        raise ValueError("Choose an SVG file up to 8 MB.")
    return data


def title(params):
    return re.sub(r"[^\w .()-]+", " ", str(params.get("name") or "Design")).strip()[:60] or "Design"


def line_colours(svg):
    """The line colours a person can choose from, and whether everything can be cut as it is."""
    text = svg.replace(b"\0", b"").decode("utf-8", "replace")
    names = set(re.findall(r"""stroke\s*(?:=\s*["']|:)\s*(#[0-9a-f]{3,8}|rgb\([^)]*\)|[a-z]+)""", text, re.I))
    known = []
    for name in sorted(names)[:200]:
        try:
            known += pc.clean_colours([name])
        except pc.PlacementError:
            continue                                      # none, inherit, currentColor
    colours, whole, reason = [], True, ""
    if known:
        try:
            colours = [{"colour": e["colour"], "shapes": e["shapes"]}
                       for e in pc.Artwork(svg, sorted(set(known))).layers()]
        except pc.PlacementError as exc:
            reason = str(exc)
    try:
        art = pc.Artwork(svg)
        box = art.bounds
        size = [round(box[2]-box[0], 1), round(box[3]-box[1], 1)]
    except pc.PlacementError as exc:
        whole, reason, size = False, str(exc), None
    if not colours and not whole:
        raise ValueError(reason)
    return {"colours": sorted(colours, key=lambda c: c["shapes"]), "whole": whole, "reason": reason, "size": size}


def look(app, params):
    """Read a design. Keeps nothing."""
    return line_colours(design(params))


def confirm_item(item, params, export):
    """Turn the shown preview into placed lines. Call it only for the owner's click."""
    shown = item["shown"]
    if shown is None:
        raise ValueError("There is no preview to confirm yet.")
    record = pc.confirm(shown, params.get("preview"))
    result = item["result"] = export(item["svg"], shown, record)
    return {"file": result["filename"], "bounds": result["bounds_mm"], "layers": result["layers"],
            "by_hand": result["lightburn"]["by_hand"], "steps": result["lightburn"]["steps_by_hand"],
            "requires": result["lightburn"]["requires"]}


def _result(item):
    if item["result"] is None:
        raise ValueError("Confirm the preview first.")
    return item["result"]


def file_item(item):
    return "image/svg+xml", _result(item)["svg"].encode()


def lightburn_item(app, item, params):
    """Import the confirmed lines at their exact position. Changes the open LightBurn project."""
    result = _result(item)
    if item["sent"] and params.get("again") is not True:
        raise ValueError("This design was already put in LightBurn. A second copy would be cut twice.")
    try:
        client = app.lb._client()
        state, project = client.status(), client.project()
        project = project if isinstance(project, dict) else {}
        size = (project.get("workspace") or {}).get("machine_size")
        if not isinstance(state, dict) or state.get("device_name") != LIVE_DEVICE:
            raise ValueError(f"Choose the device {LIVE_DEVICE} in LightBurn's Laser window, then try again.")
        if size != {"x": 490, "y": 290}:
            raise ValueError("The LightBurn device does not have the 490 x 290 mm bed, so the position would be wrong.")
    except (LightBurnError, OSError, AttributeError, KeyError):
        raise ValueError("LightBurn did not answer. Open it and check its connection on the Setup tab.") from None
    item["sent"] = True                           # before the request: a lost answer may still mean it arrived
    try:
        client.upload_file(result["svg"].encode(), filename=result["filename"], **result["lightburn"]["upload"])
    except (LightBurnError, OSError):
        raise ValueError("LightBurn did not confirm the import. Look whether the design arrived before you "
                         "send it again.") from None
    shapes = project.get("shape_count")
    return {"sent": True, "others": shapes if type(shapes) is int and shapes > 0 else 0}


def check_item(app, item):
    """Compare the job that waits on the Laserbox with the confirmed placement."""
    result = _result(item)
    state = laser_state(app)
    if state is None:
        raise ValueError("The live driver does not answer. Open the Live laser page.")
    job = state.get("job")
    if not job or job.get("phase") != "waiting" or job.get("stopping"):
        raise ValueError("No job is waiting on the Laserbox. Press Start in LightBurn first.")
    try:
        status, found = app.live.json("GET", f"/jobs/{job['id']}/outline", timeout=30)
    except LiveDown as exc:
        raise ValueError(str(exc)) from None
    if status != 200 or not found.get("bounds"):
        raise ValueError("The outline of the waiting job could not be read. Do not start it yet.")
    answer = pc.check_job(result, found["bounds"])
    set_to, planned = job.get("thickness_mm"), item["thickness"]
    if answer["ok"] and set_to is not None and abs(set_to-planned) > .2:
        answer.update(ok=False, reason=f"The position is right, but the laser is set for {set_to:g} mm material "
                                       f"and this photo was taken for {planned:g} mm. The focus may be wrong.")
    return {**answer, "outline_only": found.get("fires") is False, "name": job.get("name")}


# ------------------------------------------------------------------ printed sheets

def _sheets(app):
    return private_folder(shop_folder(app) / "sheets")


def _sheet(app, sheet_id):
    if not isinstance(sheet_id, str) or not re.fullmatch("[0-9a-f]{16}", sheet_id):
        raise ValueError("Choose a printed sheet first.")
    try:
        found = json.loads((_sheets(app) / f"{sheet_id}.json").read_bytes())
        return {**found, "svg": b64decode(found["svg"])}
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError("The layout of this sheet is no longer stored. Make and print the sheet again.") from None


def _entry(sheet_id, found):
    return {"id": sheet_id, **{k: found[k] for k in ("name", "created", "page_mm", "cut_colours")}}


def status(app, params):
    """Saved sheets, newest first. A printed sheet is useless without its stored layout."""
    found = []
    if app.support is not None:
        for path in _sheets(app).glob("*.json"):
            try:
                found.append(_entry(path.stem, json.loads(path.read_bytes())))
            except (OSError, ValueError, KeyError, TypeError):
                continue
    found.sort(key=lambda s: s["created"], reverse=True)
    return {"sheets": found, "beam": beam_note(open_beam(app)), "ready": app.support is not None,
            "papers": {name: list(size) for name, size in pc.PAPER.items()}}


def sheet(app, params):
    """Make a printable sheet and store its layout."""
    svg, colours, paper = design(params), params.get("colours"), params.get("paper")
    if colours is not None and not isinstance(colours, list) or paper is not None and not isinstance(paper, str):
        raise ValueError("Choose the cut colours and the paper again.")
    made = pc.make_sheet(svg, cut_colours=colours, paper=paper)
    folder, sheet_id = _sheets(app), secrets.token_hex(8)
    data = {"name": title(params), "created": time.time(), "svg": b64encode(svg).decode(), "print": made["svg"],
            "layout": made["layout"], "page_mm": made["page_mm"], "cut_colours": made["layout"]["cut_colours"]}
    write_private(folder / f"{sheet_id}.json", json.dumps(data).encode())
    for old in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[KEEP_SHEETS:]:
        old.unlink(missing_ok=True)
    return {"sheet": _entry(sheet_id, data), "warnings": made["warnings"], "instructions": made["instructions"]}


def printable(app, params):
    return "image/svg+xml", _sheet(app, params.get("sheet"))["print"].encode()


# ----------------------------------------------------------------- photo and cutting

def find(app, params):
    """One photo, the marks on it and where the cut would land. Exports nothing."""
    stored = _sheet(app, params.get("sheet"))
    thickness = pc.number(params.get("thickness"), "height of the printed surface", 0, 20)
    beam, picture = open_beam(app), app.bed_photo(thickness)
    found = pc.detect(picture, stored["layout"], beam, thickness)
    shown = pc.preview(stored["svg"], stored["layout"], found, beam)
    key = _photos.add("", {"svg": stored["svg"], "picture": picture, "shown": shown, "thickness": thickness,
                           "beam": beam.created, "result": None, "sent": False})
    box = shown["bounds_mm"]
    corners = [(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])] if box else ()
    return {"photo": key, "preview": shown["preview_id"], "ok": shown["ok"], "reason": shown["reason"],
            "marks": len(found["matched"]), "overlay": shown["overlay"], "bounds": box, "fit": shown["fit"],
            "expected_error_mm": found.get("expected_error_mm"),
            "warnings": notes(shown), "beam": beam_note(beam, thickness, corners)}


def notes(shown):
    """Warnings for the page. Those about the camera are in beam_note already."""
    return [w["text"] for w in shown["warnings"] if w["code"] not in ("uncalibrated", "outside_calibration")]


def same_beam(app, item):
    if open_beam(app).created != item["beam"]:
        raise ValueError("The camera matching changed after this photo. Take a new photo.")


def picture(app, params):
    return "image/jpeg", _photos.peek(params.get("photo"))["picture"]


def confirm(app, params):
    item = _photos.peek(params.get("photo"))
    same_beam(app, item)
    return confirm_item(item, params, pc.export)


ROUTES = {"printcut/status": status, "printcut/look": look, "printcut/sheet": sheet, "printcut/print": printable,
          "printcut/find": find, "printcut/picture": picture, "printcut/confirm": confirm,
          "printcut/file": lambda app, params: file_item(_photos.peek(params.get("photo"))),
          "printcut/lightburn": lambda app, params: lightburn_item(app, _photos.peek(params.get("photo")), params),
          "printcut/check": lambda app, params: check_item(app, _photos.peek(params.get("photo")))}
