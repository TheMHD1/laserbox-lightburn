"""Job quotes from the owner's own rates. No rate, price or tax is built in.

price() is pure: a job description and the owner's settings in, a JSON-friendly
result out. QuoteBook keeps settings and quotes in one private local folder.

Money is a string such as "12.50" in every result. Sums use exact fractions.
Each amount shown is rounded once, half up to the cent, and totals add the
rounded amounts, so a printed quote always adds up. Formulas and choices are in
analysis/live/quote_tubecare.md.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from html import escape
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
import time

from ..live_job import _clock

CURRENCIES = {"CAD": "$", "USD": "$", "AUD": "$", "NZD": "$", "EUR": "€", "GBP": "£"}   # all use cents
MAX_QUOTES, MAX_REVISIONS, MAX_MATERIALS, MAX_TAXES = 2000, 20, 200, 4
MAX_FILE = 1024 * 1024
MAX_SECONDS = 1000 * 3600
_ID = re.compile(r"Q\d{6}-[0-9A-F]{6}")
_KEY = re.compile(r"[A-Za-z0-9_-]{1,40}")
_PLAIN = re.compile(r"\d{1,12}(?:\.\d{1,12})?")

# key, label, hint. None means the owner has not filled it in. Zero is an answer.
FIELDS = (
    ("shop_name", "Shop name", "Printed at the top of the quote."),
    ("shop_details", "Shop details", "Optional. Address, phone or tax number."),
    ("currency", "Currency", "Three letters. Starts as USD."),
    ("machine_rate_per_h", "Machine rate per hour", "Your cost for one hour of laser time."),
    ("labour_rate_per_h", "Labour rate per hour", "Your cost for one hour of your time."),
    ("setup_fee", "Setup fee", "Charged once per order, as typed, with no markup on it. 0 for none."),
    ("pricing", "Markup or margin", "Markup is a percentage of cost. Margin is a percentage of the price."),
    ("minimum_charge", "Minimum charge", "Smallest order price before tax. 0 for none."),
    ("waste_percent", "Material waste", "Extra material bought for each piece, as a percentage of its area."),
    ("taxes", "Taxes", "A name and a percentage for each. An empty list means no tax is charged."),
    ("materials", "Materials", "Sheet size and what you paid for a sheet."),
)
LABELS = {key: label for key, label, _ in FIELDS}
DEFAULTS = {key: None for key, _, _ in FIELDS} | {"currency": "USD", "materials": []}


class QuoteError(ValueError):
    """One sentence for the owner."""


# -------------------------------------------------------------------- checks

def _decimal(value, label, low=0, high=1_000_000, places=2, over=False):
    """A plain finite number. over=True means above low instead of at least low."""
    if isinstance(value, str):
        value = value.strip()
        value = Decimal(value) if _PLAIN.fullmatch(value) else None
    elif type(value) in (int, float, Decimal):
        try:
            value = Decimal(str(value))
        except InvalidOperation:
            value = None
    else:
        value = None
    if value is None or not value.is_finite():
        raise QuoteError(f"{label}: enter a plain number.")
    if not (low < value if over else low <= value) or value > high:
        raise QuoteError(f"{label}: enter a number {'above' if over else 'from'} {low} "
                         f"{'and up ' if over else ''}to {high}.")
    if places is not None and value != round(value, places):
        raise QuoteError(f"{label}: use at most {places} decimal places.")
    return value


def _store(value):
    """Decimal to its shortest plain text."""
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _whole(value, label, high):
    if type(value) is not int or not 1 <= value <= high:
        raise QuoteError(f"{label}: enter a whole number from 1 to {high}.")
    return value


def _text(value, label, limit, lines=1):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise QuoteError(f"{label}: enter text.")
    value = "".join(c if c.isprintable() or lines > 1 and c == "\n" else " " for c in value).strip()
    if len(value) > limit:
        raise QuoteError(f"{label}: use at most {limit} characters.")
    if value.count("\n") >= lines:
        raise QuoteError(f"{label}: use at most {lines} lines.")      # the quote must fit one page
    return value


def _object(value, label, allowed):
    if not isinstance(value, dict):
        raise QuoteError(f"{label}: the entry is not in the expected form.")
    extra = value.keys() - set(allowed)
    if extra:
        raise QuoteError(f"{label}: unknown entry {str(sorted(map(str, extra))[0])[:40]!r}.")
    return value


def _blank(value):
    return value is None or isinstance(value, str) and not value.strip()


def _check_material(raw):
    raw = _object(raw, "Material", ("id", "name", "thickness_mm", "sheet_width_mm",
                                    "sheet_height_mm", "sheet_price"))
    name = _text(raw.get("name"), "Material name", 80)
    if not name:
        raise QuoteError("Material name: enter text.")
    key = raw.get("id") or secrets.token_hex(4)
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise QuoteError("Material: the ID is not valid.")
    out = {"id": key, "name": name}
    for field, label, high, places in (("thickness_mm", "thickness", 100, 3), ("sheet_width_mm", "sheet width", 10_000, 2),
                                       ("sheet_height_mm", "sheet height", 10_000, 2)):
        value = raw.get(field)
        out[field] = None if _blank(value) else _store(
            _decimal(value, f"{name}, {label}", high=high, places=places, over=True))
    value = raw.get("sheet_price")
    out["sheet_price"] = None if _blank(value) else _store(_decimal(value, f"{name}, sheet price"))
    return out


def _check_setting(key, value):
    label = LABELS[key]
    if key == "currency":
        if value not in CURRENCIES:
            raise QuoteError("Currency: use one of " + ", ".join(CURRENCIES) + ".")
        return value
    if key == "materials":
        if not isinstance(value, list) or len(value) > MAX_MATERIALS:
            raise QuoteError(f"Materials: use a list of at most {MAX_MATERIALS}.")
        found = [_check_material(item) for item in value]
        if len({item["id"] for item in found}) != len(found):
            raise QuoteError("Materials: two entries have the same ID.")
        return found
    if _blank(value):
        return None
    if key == "shop_name":
        return _text(value, label, 80)
    if key == "shop_details":
        return _text(value, label, 200, lines=4)
    if key == "pricing":
        value = _object(value, label, ("method", "percent"))
        method = value.get("method")
        if method not in ("markup", "margin"):
            raise QuoteError("Choose markup or margin.")
        if _blank(value.get("percent")):
            return None
        high = 10_000 if method == "markup" else 99
        return {"method": method, "percent": _store(_decimal(value["percent"], method.capitalize(), high=high))}
    if key == "taxes":
        if not isinstance(value, list) or len(value) > MAX_TAXES:
            raise QuoteError(f"Taxes: use a list of at most {MAX_TAXES}.")
        taxes = []
        for item in value:
            item = _object(item, label, ("name", "percent"))
            name = _text(item.get("name"), "Tax name", 30)
            if not name:
                raise QuoteError("Tax name: enter text.")
            taxes.append({"name": name, "percent": _store(_decimal(item.get("percent"), name, high=100, places=4))})
        return taxes
    if key == "waste_percent":
        return _store(_decimal(value, label, high=1000))
    return _store(_decimal(value, label))


def check_settings(changes):
    """Validated copy of any subset of the settings. None clears one."""
    changes = _object(changes, "Settings", DEFAULTS)
    return {key: _check_setting(key, value) for key, value in changes.items()}


def check_spec(raw):
    """Validated copy of a job description. Numbers left out stay None."""
    raw = _object(raw, "Quote", ("title", "customer", "notes", "quantity", "machine", "material",
                                 "labour", "setup_fee"))
    machine = _object(raw.get("machine") or {}, "Machine time",
                      ("seconds", "pieces_per_run", "basis", "job_id", "job_name"))
    basis = machine.get("basis", "estimated")
    if basis not in ("estimated", "measured"):
        raise QuoteError("Machine time must be marked estimated or measured.")
    seconds = machine.get("seconds")
    if not _blank(seconds):
        seconds = _store(round(_decimal(seconds, "Machine time", high=MAX_SECONDS, places=None), 1))
        seconds = None if seconds == "0" else seconds        # a job always takes time
    material = _object(raw.get("material") or {}, "Material",
                       ("use", "material_id", "piece_width_mm", "piece_height_mm", "pieces_per_sheet",
                        "waste_percent"))
    use = material.get("use")
    if use not in (None, "area", "sheet", "none"):
        raise QuoteError("Material must be charged by area, by whole sheet or not at all.")
    chosen = material.get("material_id")
    if chosen is not None and (not isinstance(chosen, str) or not _KEY.fullmatch(chosen)):
        raise QuoteError("Material: the ID is not valid.")
    labour = _object(raw.get("labour") or {}, "Labour", ("once_minutes", "per_piece_minutes"))

    def number(source, key, label, **limits):
        value = source.get(key)
        return None if _blank(value) else _store(_decimal(value, label, **limits))

    size = {"high": 10_000, "places": 3, "over": True}
    per_sheet = material.get("pieces_per_sheet")
    return {
        "title": _text(raw.get("title"), "Title", 120),
        "customer": _text(raw.get("customer"), "Customer", 120),
        "notes": _text(raw.get("notes"), "Notes", 400, lines=8),
        "quantity": _whole(raw.get("quantity", 1), "Quantity", 100_000),
        "machine": {"seconds": None if _blank(seconds) else seconds,
                    "pieces_per_run": _whole(machine.get("pieces_per_run", 1), "Pieces per run", 100_000),
                    "basis": basis, "job_id": _text(machine.get("job_id"), "Job", 64) or None,
                    "job_name": _text(machine.get("job_name"), "Job name", 120) or None},
        "material": {"use": use, "material_id": chosen,
                     "piece_width_mm": number(material, "piece_width_mm", "Piece width", **size),
                     "piece_height_mm": number(material, "piece_height_mm", "Piece height", **size),
                     "pieces_per_sheet": None if per_sheet is None else
                     _whole(per_sheet, "Pieces per sheet", 100_000),
                     "waste_percent": number(material, "waste_percent", "Material waste", high=1000)},
        "labour": {"once_minutes": number(labour, "once_minutes", "One-off labour", high=100_000),
                   "per_piece_minutes": number(labour, "per_piece_minutes", "Labour per piece", high=100_000)},
        "setup_fee": number(raw, "setup_fee", "Setup fee"),
    }


# -------------------------------------------------------------------- pricing

def _cents(value):
    """Nearest cent, half up, from an exact value that is never negative."""
    return Decimal((value * 200 + 1) // 2).scaleb(-2)


def _money(value):
    return None if value is None else format(value, ".2f")


def _percent(part, whole):
    return None if not whole else format(Decimal((abs(part) * 2000 // whole + 1) // 2).scaleb(-1)
                                         * (-1 if part < 0 else 1), ".1f")


def _material(spec, settings):
    return next((m for m in settings["materials"] if m["id"] == spec["material"]["material_id"]), None)


def price(spec, settings):
    """Price one order. Missing inputs leave the affected amounts None, never zero."""
    spec = check_spec(spec)
    settings = DEFAULTS | check_settings(settings)
    quantity, missing, costs = spec["quantity"], [], []
    exact = {"order": Fraction(0), "piece": Fraction(0)}       # sums of rounded lines

    def need(value, field, label):
        if value is None and all(item["field"] != field for item in missing):
            missing.append({"field": field, "text": f"{label} is not set."})
        return None if value is None else Fraction(value)

    def line(name, label, per, amount, detail):
        amount = None if amount is None else _cents(amount)
        if amount is not None:
            exact[per] += Fraction(amount)
        costs.append({"id": name, "label": label, "per": per, "amount": _money(amount), "detail": detail})

    # Machine time. One run makes pieces_per_run pieces.
    machine = spec["machine"]
    seconds = need(machine["seconds"], "machine.seconds", "Machine time")
    rate = need(settings["machine_rate_per_h"], "machine_rate_per_h", LABELS["machine_rate_per_h"])
    total = None if seconds is None else seconds * quantity / machine["pieces_per_run"]
    timing = {"basis": machine["basis"] if seconds is not None else None,
              "seconds_per_run": machine["seconds"], "pieces_per_run": machine["pieces_per_run"],
              "total_seconds": None if total is None else round(float(total), 1),
              "text": "Machine time not set" if total is None else
              f"{'About ' if machine['basis'] == 'estimated' else ''}{_clock(float(total))}, {machine['basis']}"}
    line("machine", "Machine time", "piece",
         None if total is None or rate is None else total * rate / 3600, timing["text"])

    # Material.
    material = spec["material"]
    if material["use"] == "none":
        line("material", "Material", "piece", Fraction(0), "No material charged")
    elif material["use"] is None:
        need(None, "material.use", "Material")
        line("material", "Material", "piece", None, "Material not set")
    elif not (sheet := _material(spec, settings)):
        need(None, "material.material_id", "Material")
        line("material", "Material", "piece", None, "Material not set")
    else:
        cost, name = None, sheet["name"]
        paid = need(sheet["sheet_price"], "materials.sheet_price", f"{name} sheet price")
        if material["use"] == "sheet":
            fit = need(material["pieces_per_sheet"], "material.pieces_per_sheet", "Pieces per sheet")
            detail = "Whole sheets"
            if fit is not None:
                sheets = -(-quantity // int(fit))
                detail = f"{sheets} whole sheet{'s' * (sheets != 1)} of {name}"
                cost = None if paid is None else paid * sheets
        else:
            sides = [need(material[f"piece_{side}_mm"], f"material.piece_{side}_mm", f"Piece {side}")
                     for side in ("width", "height")]
            waste = material["waste_percent"]
            waste = need(settings["waste_percent"] if waste is None else waste, "waste_percent",
                         LABELS["waste_percent"])
            full = [need(sheet[f"sheet_{side}_mm"], f"materials.sheet_{side}_mm",
                         f"{name} sheet {side}") for side in ("width", "height")]
            if None not in sides + full and (min(sides) > min(full) or max(sides) > max(full)):
                raise QuoteError(f"The piece is larger than a sheet of {name}.")
            detail = f"{name} by area"
            if None not in sides + [waste]:
                area = sides[0] * sides[1] * quantity * (1 + waste / 100)
                detail = f"{float(area) / 100:.0f} cm² of {name}, with {float(waste):g}% waste"
                if None not in full + [paid]:
                    cost = paid * area / (full[0] * full[1])
        line("material", "Material", "piece", cost, detail)

    # Labour. Blank minutes are missing, not free.
    for key, name, label, per, count in (
            ("once_minutes", "labour_once", "One-off labour", "order", 1),
            ("per_piece_minutes", "labour_piece", "Labour per piece", "piece", quantity)):
        minutes = need(spec["labour"][key], f"labour.{key}", label)
        wage = need(settings["labour_rate_per_h"], "labour_rate_per_h",
                    LABELS["labour_rate_per_h"]) if minutes else Fraction(0)
        line(name, label, per, None if None in (minutes, wage) else minutes * count * wage / 60,
             "Minutes not set" if minutes is None else f"{_store(Decimal(spec['labour'][key]))} min"
             + (" once" if per == "order" else f" x {quantity}"))

    fee = need(settings["setup_fee"] if spec["setup_fee"] is None else spec["setup_fee"],
               "setup_fee", LABELS["setup_fee"])
    minimum = need(settings["minimum_charge"], "minimum_charge", LABELS["minimum_charge"])
    pricing = settings["pricing"]
    percent = need(pricing and pricing["percent"], "pricing", LABELS["pricing"])

    totals = dict.fromkeys(("one_off_cost", "pieces_cost", "cost", "setup_fee", "one_off_price", "pieces_price",
                            "minimum_added", "subtotal", "tax", "total", "each", "profit",
                            "result_margin_percent", "result_markup_percent"))
    totals["setup_fee"] = _money(None if fee is None else _cents(fee))
    totals["taxes"] = None
    taxes = settings["taxes"]
    if not missing:
        factor = (1 + percent / 100 if pricing["method"] == "markup" else 100 / (100 - percent))
        one_off = _cents(exact["order"] * factor) + _cents(fee)
        pieces = _cents(exact["piece"] * factor)
        subtotal = max(one_off + pieces, _cents(minimum))
        cost = _cents(exact["order"] + exact["piece"])
        profit = subtotal - cost
        totals.update(one_off_cost=_money(_cents(exact["order"])), pieces_cost=_money(_cents(exact["piece"])),
                      cost=_money(cost), one_off_price=_money(one_off), pieces_price=_money(pieces),
                      minimum_added=_money(subtotal - one_off - pieces), subtotal=_money(subtotal),
                      each=_money(_cents(Fraction(subtotal) / quantity)), profit=_money(profit),
                      result_margin_percent=_percent(Fraction(profit), Fraction(subtotal)),
                      result_markup_percent=_percent(Fraction(profit), Fraction(cost)))
        if taxes is not None:
            amounts = [_cents(Fraction(subtotal) * Fraction(tax["percent"]) / 100) for tax in taxes]
            totals["taxes"] = [tax | {"amount": _money(amount)} for tax, amount in zip(taxes, amounts)]
            totals["tax"] = _money(sum(amounts, Decimal(0)))
            totals["total"] = _money(subtotal + sum(amounts, Decimal(0)))
    return {"ready": not missing, "missing": missing, "currency": settings["currency"], "quantity": quantity,
            "time": timing, "pricing": pricing, "costs": costs, "totals": totals,
            "tax_note": "Tax is not set." if taxes is None else None if taxes else "No tax is charged."}


def time_from_job(job, pieces=1):
    """The machine entry for a quote.

    Takes a converted live_job.Job (estimated) or a finished job in the form of
    docs/LIVE_API.md (measured). A stopped, failed or laser-off job is refused.
    """
    if not isinstance(job, dict):
        seconds = getattr(job, "seconds", None)
        if type(seconds) not in (int, float) or not seconds > 0:
            raise QuoteError("This job has no time estimate.")
        return check_spec({"machine": {"seconds": seconds, "pieces_per_run": pieces}})["machine"]
    if job.get("outcome") != "ended":
        raise QuoteError("Only a job that ran to its normal end can set the measured time.")
    if job.get("kind") == "outline":
        raise QuoteError("A laser-off outline does not show how long the job takes.")
    seconds = job.get("duration_s")
    if type(seconds) not in (int, float) or not seconds > 0:
        raise QuoteError("The finished job has no measured time.")
    return check_spec({"machine": {"seconds": seconds, "pieces_per_run": pieces, "basis": "measured",
                                   "job_id": job.get("id"), "job_name": job.get("name")}})["machine"]


# -------------------------------------------------------------- printed quote

_STYLE = """@page{size:letter;margin:15mm}
*{box-sizing:border-box}
body{margin:0 auto;padding:32px 20px;max-width:720px;font:15px/1.5 -apple-system,"Segoe UI",Helvetica,Arial,sans-serif;color:#1c2321;background:#fff;overflow-wrap:anywhere}
header div{min-width:0}
header{display:flex;flex-wrap:wrap;gap:8px 32px;justify-content:space-between;border-bottom:2px solid #1c2321;padding-bottom:14px}
h1{font-size:25px;line-height:1.2;margin:0}h2{font-size:19px;margin:26px 0 2px}
p{margin:0}.soft{color:#56605c}.lines{white-space:pre-line}
table{width:100%;border-collapse:collapse;margin:20px 0 10px}
th,td{padding:9px 0;border-bottom:1px solid #d5dad8;text-align:left;font-weight:400}
td{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap;padding-left:20px}
.sum th,.sum td{font-weight:700;font-size:18px;border-bottom:0}
.notes{margin-top:22px}
@media print{body{padding:0;max-width:none;font-size:13px;line-height:1.4}th,td{padding-top:6px;padding-bottom:6px}}"""


def _local(unix):
    return datetime.fromtimestamp(unix)


def render_html(quote):
    """One page for the customer. Shows prices only, never costs, rates or profit."""
    result, spec, settings = quote["result"], quote["spec"], quote["settings"]
    if not result["ready"]:
        raise QuoteError("The quote is not finished. " + " ".join(m["text"] for m in result["missing"]))
    if not settings["shop_name"]:
        raise QuoteError("Shop name is not set.")
    totals, sign = result["totals"], CURRENCIES[result["currency"]]
    count, day = result["quantity"], _local(quote["updated_unix"])

    def row(label, amount, kind=""):
        return f'<tr{kind}><th scope="row">{escape(label)}</th><td>{sign}{Decimal(amount):,.2f}</td></tr>'

    rows = []
    if Decimal(totals["one_off_price"]):
        rows.append(row("Setup and preparation, once per order", totals["one_off_price"]))
    rows.append(row(f"{count:,} piece{'s' * (count != 1)}", totals["pieces_price"]))
    if Decimal(totals["minimum_added"]):
        rows.append(row("Added to reach the minimum charge", totals["minimum_added"]))
    if totals["taxes"]:
        rows.append(row("Subtotal", totals["subtotal"]))
        rows += [row(f"{tax['name']} {tax['percent']}%", tax["amount"]) for tax in totals["taxes"]]
    known = totals["total"] is not None
    rows.append(row("Total" if known else "Total before tax", totals["total"] if known else totals["subtotal"],
                    ' class="sum"'))
    extra = [f"All prices are in {result['currency']}."]
    if not known:
        extra.append("Tax is not included.")
    if count > 1:
        extra.append(f"This works out to {sign}{Decimal(totals['each']):,.2f} each before tax.")
    basis = result["time"]["basis"]
    extra.append(f"Machine time: {'about ' * (basis == 'estimated')}{_clock(result['time']['total_seconds'])} ({basis}).")
    details = f'<p class="soft lines">{escape(settings["shop_details"])}</p>' if settings["shop_details"] else ""
    customer = f'<p>For {escape(spec["customer"])}</p>' if spec["customer"] else ""
    notes = f'<p class="notes lines">{escape(spec["notes"])}</p>' if spec["notes"] else ""
    title = escape(spec["title"] or "Laser work")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Quote {escape(quote["id"])}</title><style>{_STYLE}</style></head><body>
<header><div><h1>{escape(settings["shop_name"])}</h1>{details}</div>
<div><p><strong>Quote {escape(quote["id"])}</strong></p><p class="soft">{day.day} {day:%B %Y}</p></div></header>
<main><h2>{title}</h2>{customer}
<table><tbody>{"".join(rows)}</tbody></table>
<p class="soft">{escape(" ".join(extra))}</p>{notes}</main></body></html>
"""


# -------------------------------------------------------------------- storage

def load_json(path, label):
    """The saved object, or None without a file. A damaged file is never replaced."""
    try:
        with open(path, "rb") as stream:
            raw = stream.read(MAX_FILE + 1)
        if len(raw) > MAX_FILE:
            raise ValueError
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("schema") != 1:
            raise ValueError
        return data
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        raise QuoteError(f"{label} cannot be read. The file was left as it is.") from None


def save_json(path, data):
    """Replace one private file in a single step."""
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"schema": 1} | data, stream, ensure_ascii=False, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class QuoteBook:
    """Settings and quotes in one folder. Every method takes and returns JSON values."""

    def __init__(self, folder, clock=time.time):
        self.folder, self.clock, self.lock = Path(folder), clock, threading.RLock()

    # -- settings

    def _settings(self):
        saved = load_json(self.folder / "quote-settings.json", "The quote settings")
        if saved is None:
            return DEFAULTS | {"materials": []}
        try:
            return DEFAULTS | check_settings(saved.get("values"))
        except QuoteError:
            raise QuoteError("The quote settings cannot be read. The file was left as it is.") from None

    def settings(self):
        with self.lock:
            values = self._settings()
        return {"values": values, "currencies": list(CURRENCIES),
                "fields": [{"key": key, "label": label, "hint": hint,
                            "set": values[key] not in (None, []) or key == "taxes" and values[key] == []}
                           for key, label, hint in FIELDS]}

    def save_settings(self, changes):
        with self.lock:
            values = self._settings() | check_settings(changes)
            save_json(self.folder / "quote-settings.json", {"values": values})
            return self.settings()

    # -- quotes

    def _path(self, quote_id):
        if not isinstance(quote_id, str) or not _ID.fullmatch(quote_id):
            raise QuoteError("There is no quote with this number.")
        return self.folder / "quotes" / f"{quote_id}.json"

    def preview(self, spec):
        """Price with the current settings. Saves nothing."""
        with self.lock:
            return price(spec, self._settings())

    def get(self, quote_id):
        with self.lock:
            quote = load_json(self._path(quote_id), f"Quote {quote_id}")
        if quote is None:
            raise QuoteError("There is no quote with this number.")
        quote.pop("schema")
        return quote

    def list(self):
        """Newest first, without the working. damaged counts files that cannot be read."""
        rows, damaged = [], 0
        with self.lock:
            for path in (self.folder / "quotes").glob("Q*.json"):
                try:
                    quote = self.get(path.stem)
                    result = quote["result"]
                    rows.append({"id": quote["id"], "title": quote["spec"]["title"],
                                 "customer": quote["spec"]["customer"], "quantity": result["quantity"],
                                 "updated_unix": quote["updated_unix"], "ready": result["ready"],
                                 "basis": result["time"]["basis"], "currency": result["currency"],
                                 "subtotal": result["totals"]["subtotal"], "total": result["totals"]["total"]})
                except (QuoteError, KeyError, TypeError):
                    damaged += 1
        rows.sort(key=lambda row: (row["updated_unix"], row["id"]), reverse=True)
        return {"quotes": rows, "damaged": damaged}

    def _write(self, quote_id, spec, settings, old, reason):
        now, sheet = round(self.clock()), _material(spec, settings)
        settings = settings | {"materials": [sheet] if sheet else []}     # what this price was based on
        quote = {"id": quote_id, "created_unix": old["created_unix"] if old else now, "updated_unix": now,
                 "spec": spec, "settings": settings, "result": price(spec, settings),
                 "revisions": old["revisions"] if old else []}
        if old:
            quote["revisions"] = (old["revisions"] + [
                {"unix": old["updated_unix"], "replaced_because": reason, "spec": old["spec"],
                 "result": old["result"]}])[-MAX_REVISIONS:]
        save_json(self._path(quote_id), quote)
        return quote

    def save(self, spec, quote_id=None):
        """Save a new quote, or change one. Uses and stores the rates set now."""
        spec = check_spec(spec)
        with self.lock:
            settings = self._settings()
            if quote_id is not None:
                return self._write(quote_id, spec, settings, self.get(quote_id), "edited")
            folder = self.folder / "quotes"
            if sum(1 for _ in folder.glob("Q*.json")) >= MAX_QUOTES:
                raise QuoteError(f"There are already {MAX_QUOTES} quotes. Delete some old ones first.")
            day = f"{_local(self.clock()):%y%m%d}"
            while True:
                quote_id = f"Q{day}-{secrets.token_hex(3).upper()}"
                if not self._path(quote_id).exists():
                    return self._write(quote_id, spec, settings, None, None)

    def use_measured(self, quote_id, job, pieces=None):
        """Reprice with a finished job's real duration and the rates saved with the quote.

        The earlier result stays in revisions, and change shows the difference.
        """
        with self.lock:
            old = self.get(quote_id)
            before = old["spec"]["machine"]
            machine = time_from_job(job, before["pieces_per_run"] if pieces is None else pieces)
            quote = self._write(quote_id, old["spec"] | {"machine": machine}, old["settings"], old,
                                "measured time used")
        was, now = old["result"]["totals"]["subtotal"], quote["result"]["totals"]["subtotal"]
        return quote | {"change": {
            "seconds_per_run_before": before["seconds"], "seconds_per_run_now": machine["seconds"],
            "subtotal_before": was, "subtotal_now": now,
            "difference": None if None in (was, now) else _money(Decimal(now) - Decimal(was))}}

    def delete(self, quote_id):
        with self.lock:
            try:
                self._path(quote_id).unlink()
            except FileNotFoundError:
                raise QuoteError("There is no quote with this number.") from None
        return {"deleted": quote_id}

    def export_html(self, quote_id):
        """The customer page as {name, html}. The caller chooses where it goes."""
        return {"name": f"Quote {quote_id}.html", "html": render_html(self.get(quote_id))}
