"""Dashboard routes for quotes. Prices and storage are in quote.py.

Money leaves here as finished text and the page only shows it. The page cannot say that a time was
measured: that happens only in measured(), with a finished job the owner picked, read again from the
live driver.
"""
from __future__ import annotations

from decimal import Decimal
import threading

from .quote import DEFAULTS, QuoteBook, QuoteError, _decimal, _store, time_from_job
from .web_align import number, shop_folder
from ..live_api import LiveDown
from ..live_job import _clock, convert

NEEDED = ("machine_rate_per_h", "labour_rate_per_h", "setup_fee", "minimum_charge", "pricing")
_books, _lock = {}, threading.Lock()


def book(app):
    folder = shop_folder(app)
    with _lock:
        return _books.setdefault(str(folder), QuoteBook(folder))


def _settings(found):
    """Says which rates every quote needs and are still empty."""
    empty = [f["label"] for f in found["fields"] if f["key"] in NEEDED and not f["set"]]
    return {**found, "fill_in": empty, "tax_set": found["values"]["taxes"] is not None}


def _result(result):
    """Split what is missing into the owner's rates and this quote."""
    rates = [m["text"] for m in result["missing"] if m["field"] in DEFAULTS or m["field"].startswith("materials.")]
    return {**result, "missing_rates": rates,
            "missing_here": [m["text"] for m in result["missing"] if m["text"] not in rates]}


def _quote(quote):
    """A saved quote, with its time split for the two entry fields."""
    seconds = quote["spec"]["machine"]["seconds"]
    minutes, rest = divmod(Decimal(seconds or 0), 60)
    return {**quote, "result": _result(quote["result"]), "revisions": len(quote["revisions"]),
            "time": {"minutes": _store(minutes), "seconds": _store(rest)} if seconds else {"minutes": "", "seconds": ""}}


def _spec(app, params):
    """The page's form as a quote.py spec. The time is typed, or kept from the saved quote."""
    raw = params.get("spec")
    if not isinstance(raw, dict) or not isinstance(raw.get("machine"), dict):
        raise QuoteError("The quote is not in the expected form.")
    machine = {"pieces_per_run": raw["machine"].get("pieces_per_run", 1)}
    if raw["machine"].get("keep") is True:
        saved = book(app).get(params.get("quote"))["spec"]["machine"]
        machine = {**saved, **machine}
    else:
        typed = [raw["machine"].get(k) for k in ("minutes", "seconds")]
        if any(t not in (None, "") for t in typed):
            minutes, seconds = (_decimal(t if t not in (None, "") else 0, label, high=60_000, places=1)
                                for t, label in zip(typed, ("Minutes", "Seconds")))
            machine["seconds"] = _store(minutes*60+seconds)
    return {**raw, "machine": machine}


def start(app, params):
    """Everything the page opens with."""
    if app.support is None:
        return {"ready": False}
    return {"ready": True, "settings": _settings(book(app).settings()), **book(app).list()}


def settings(app, params):
    return _settings(book(app).save_settings(params.get("changes")))


def price(app, params):
    """The price with the rates set now. Saves nothing."""
    return _result(book(app).preview(_spec(app, params)))


def save(app, params):
    return _quote(book(app).save(_spec(app, params), params.get("quote")))


def _jobs(app):
    """Finished jobs whose measured time can be used, newest first. None when the driver is silent."""
    if app.live is None:
        return None
    try:
        status, found = app.live.json("GET", "/jobs")
    except LiveDown:
        return None
    if status != 200 or not isinstance(found.get("jobs"), list):
        return None
    usable = []
    for job in found["jobs"]:
        try:
            time_from_job(job)
        except (QuoteError, AttributeError):
            continue
        usable.append(job)
    return usable


def jobs(app, params):
    found = _jobs(app)
    return {"driver": found is not None, "jobs": [
        {"id": j["id"], "name": j.get("name") or "Untitled", "sent_unix": j.get("sent_unix"),
         "took": _clock(j["duration_s"])} for j in found or ()]}


def measured(app, params):
    """Only for the owner's click on one finished job."""
    job = next((j for j in _jobs(app) or () if j["id"] == params.get("job")), None)
    if job is None:
        raise QuoteError("That finished job is no longer in the live driver's list.")
    quote = book(app).use_measured(params.get("quote"), job, params.get("pieces"))
    return {**_quote(quote), "change": quote["change"]}


def estimate(app, params):
    """The motion estimate for a G-code file saved from LightBurn. Sends and keeps nothing."""
    text = params.get("gcode")
    if not isinstance(text, str) or not text.strip():
        raise QuoteError("Choose a G-code file saved from LightBurn.")
    machine = time_from_job(convert(text, number(params, "thickness", "the thickness", 0, 20)))
    minutes, seconds = divmod(Decimal(machine["seconds"]), 60)
    return {"minutes": _store(minutes), "seconds": _store(seconds), "text": _clock(float(machine["seconds"]))}


ROUTES = {"quote/start": start, "quote/settings": settings, "quote/price": price, "quote/save": save,
          "quote/get": lambda app, params: _quote(book(app).get(params.get("quote"))),
          "quote/delete": lambda app, params: book(app).delete(params.get("quote")),
          "quote/page": lambda app, params: book(app).export_html(params.get("quote")),
          "quote/jobs": jobs, "quote/measured": measured, "quote/estimate": estimate}
