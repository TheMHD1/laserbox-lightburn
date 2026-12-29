"""Quote arithmetic, missing settings, measured time, storage and the customer page."""
from decimal import ROUND_HALF_UP, Decimal
from html.parser import HTMLParser
import json
from pathlib import Path
import random
import stat
import tempfile
from types import SimpleNamespace
import os
import unittest

from laserbox.shop import quote as q

NOW = 1798531200
ACRYLIC = {"id": "ac3", "name": "Acrylic 3 mm", "thickness_mm": 3, "sheet_width_mm": 600,
           "sheet_height_mm": 400, "sheet_price": "24.00"}
# Round test numbers, not suggested rates.
OWNER = {"shop_name": "Test Shop", "machine_rate_per_h": "30", "labour_rate_per_h": "40", "setup_fee": "15",
         "pricing": {"method": "markup", "percent": 50}, "minimum_charge": 0, "waste_percent": 10,
         "taxes": [{"name": "Tax A", "percent": 13}], "materials": [ACRYLIC]}


def spec(**changes):
    return {"title": "Door sign", "quantity": 10, "machine": {"seconds": 600, "pieces_per_run": 5},
            "material": {"use": "area", "material_id": "ac3", "piece_width_mm": 200, "piece_height_mm": 100},
            "labour": {"once_minutes": 30, "per_piece_minutes": 3}} | changes


def cost(result, name):
    return next(line["amount"] for line in result["costs"] if line["id"] == name)


class Pricing(unittest.TestCase):
    def test_worked_example(self):
        r = q.price(spec(), OWNER)
        self.assertTrue(r["ready"])
        # 10 pieces / 5 per run x 600 s = 1200 s at 30/h. 10 x 20000 mm2 x 1.1 / 240000 mm2 x 24.
        self.assertEqual([cost(r, n) for n in ("machine", "material", "labour_once", "labour_piece")],
                         ["10.00", "22.00", "20.00", "20.00"])
        t = r["totals"]
        self.assertEqual((t["one_off_cost"], t["pieces_cost"], t["cost"]), ("20.00", "52.00", "72.00"))
        self.assertEqual((t["one_off_price"], t["pieces_price"]), ("45.00", "78.00"))   # fee not marked up
        self.assertEqual((t["subtotal"], t["tax"], t["total"]), ("123.00", "15.99", "138.99"))
        self.assertEqual((t["each"], t["profit"]), ("12.30", "51.00"))
        self.assertEqual((t["result_margin_percent"], t["result_markup_percent"]), ("41.5", "70.8"))
        json.dumps(r, allow_nan=False)

    def test_markup_and_margin_differ(self):
        base = OWNER | {"setup_fee": 0, "taxes": []}
        up = q.price(spec(), base | {"pricing": {"method": "markup", "percent": 40}})["totals"]
        margin = q.price(spec(), base | {"pricing": {"method": "margin", "percent": 40}})["totals"]
        self.assertEqual((up["subtotal"], margin["subtotal"]), ("100.80", "120.00"))
        self.assertEqual((up["result_markup_percent"], margin["result_margin_percent"]), ("40.0", "40.0"))

    def test_minimum_charge(self):
        t = q.price(spec(), OWNER | {"minimum_charge": 200})["totals"]
        self.assertEqual((t["minimum_added"], t["subtotal"], t["tax"]), ("77.00", "200.00", "26.00"))
        self.assertEqual(q.price(spec(), OWNER | {"minimum_charge": 123})["totals"]["minimum_added"], "0.00")

    def test_whole_sheets_round_up_and_ignore_waste(self):
        for count, sheets in ((8, 1), (9, 2), (16, 2), (17, 3)):
            r = q.price(spec(quantity=count, material={"use": "sheet", "material_id": "ac3", "pieces_per_sheet": 8}),
                        OWNER | {"waste_percent": None})
            self.assertEqual(cost(r, "material"), f"{24 * sheets}.00")

    def test_one_off_does_not_grow_with_quantity(self):
        one, many = (q.price(spec(quantity=n), OWNER)["totals"] for n in (1, 50))
        self.assertEqual(one["one_off_price"], many["one_off_price"])
        self.assertNotEqual(one["pieces_price"], many["pieces_price"])

    def test_half_cent_rounds_up(self):
        # 0.6 s at 30/h is exactly half a cent.
        r = q.price(spec(quantity=1, machine={"seconds": 0.6}, material={"use": "none"},
                         labour={"once_minutes": 0, "per_piece_minutes": 0}), OWNER)
        self.assertEqual(cost(r, "machine"), "0.01")
        r = q.price(spec(quantity=1, machine={"seconds": 0.5}, material={"use": "none"},
                         labour={"once_minutes": 0, "per_piece_minutes": 0}), OWNER)
        self.assertEqual(cost(r, "machine"), "0.00")

    def test_random_orders_match_a_separate_calculation(self):
        rng, cent = random.Random(7), Decimal("0.01")
        for _ in range(400):
            n, run, secs = rng.randint(1, 90), rng.randint(1, 9), rng.randint(1, 9000)
            rate, wage, fee, floor = (Decimal(rng.randint(0, 9000)) / 100 for _ in range(4))
            pct, waste, once, per = rng.randint(0, 95), rng.randint(0, 60), rng.randint(0, 90), rng.randint(0, 20)
            method = rng.choice(("markup", "margin"))
            r = q.price(spec(quantity=n, machine={"seconds": secs, "pieces_per_run": run},
                             labour={"once_minutes": once, "per_piece_minutes": per}),
                        OWNER | {"machine_rate_per_h": str(rate), "labour_rate_per_h": str(wage),
                                 "setup_fee": str(fee), "minimum_charge": str(floor), "waste_percent": waste,
                                 "pricing": {"method": method, "percent": pct}})

            def c(value):
                return value.quantize(cent, ROUND_HALF_UP)
            factor = (Decimal(100 + pct), Decimal(100)) if method == "markup" else (Decimal(100), Decimal(100 - pct))
            pieces = (c(rate * secs * n / (run * 3600)) + c(Decimal(24) * 20000 * n * (100 + waste) / 24000000)
                      + c(wage * per * n / 60))
            want = max(c(pieces * factor[0] / factor[1]) + c(c(wage * once / 60) * factor[0] / factor[1]) + fee, floor)
            t = r["totals"]
            self.assertEqual(Decimal(t["subtotal"]), want)
            self.assertEqual(Decimal(t["total"]), want + c(want * 13 / 100))
            self.assertEqual(Decimal(t["one_off_price"]) + Decimal(t["pieces_price"]) + Decimal(t["minimum_added"]), want)


class Missing(unittest.TestCase):
    def test_nothing_is_invented(self):
        r = q.price(spec(), {})
        self.assertFalse(r["ready"])
        self.assertEqual(r["currency"], "USD")
        self.assertTrue(all(value is None for value in r["totals"].values()))
        self.assertEqual({m["field"] for m in r["missing"]},
                         {"machine_rate_per_h", "material.material_id", "labour_rate_per_h", "setup_fee",
                          "minimum_charge", "pricing"})

    def test_each_price_setting_is_required_and_zero_is_an_answer(self):
        for key in ("machine_rate_per_h", "labour_rate_per_h", "setup_fee", "minimum_charge", "waste_percent", "pricing"):
            r = q.price(spec(), OWNER | {key: None})
            self.assertEqual([m["field"] for m in r["missing"]], [key])
            self.assertIn("is not set.", r["missing"][0]["text"])
            self.assertIsNone(r["totals"]["subtotal"])
            if key != "pricing":
                self.assertTrue(q.price(spec(), OWNER | {key: 0})["ready"])

    def test_missing_job_details(self):
        r = q.price({"title": "x"}, OWNER)
        self.assertEqual([m["field"] for m in r["missing"]],
                         ["machine.seconds", "material.use", "labour.once_minutes", "labour.per_piece_minutes"])
        self.assertIsNone(r["time"]["basis"])
        self.assertFalse(q.price(spec(machine={"seconds": 0}), OWNER)["ready"])
        r = q.price(spec(), OWNER | {"materials": [ACRYLIC | {"sheet_price": None}]})
        self.assertEqual(r["missing"][0]["text"], "Acrylic 3 mm sheet price is not set.")

    def test_tax_unset_none_and_several(self):
        unset = q.price(spec(), OWNER | {"taxes": None})
        self.assertEqual((unset["totals"]["subtotal"], unset["totals"]["total"], unset["tax_note"]),
                         ("123.00", None, "Tax is not set."))
        none = q.price(spec(), OWNER | {"taxes": []})
        self.assertEqual((none["totals"]["total"], none["tax_note"]), ("123.00", "No tax is charged."))
        two = q.price(spec(), OWNER | {"taxes": [{"name": "A", "percent": 5}, {"name": "B", "percent": "9.975"}]})
        self.assertEqual([t["amount"] for t in two["totals"]["taxes"]], ["6.15", "12.27"])
        self.assertEqual(two["totals"]["total"], "141.42")

    def test_bad_values_are_refused(self):
        for bad in (True, float("nan"), float("inf"), -1, "1,5", "1e3", [], "12.345", 1e9):
            with self.assertRaises(q.QuoteError, msg=repr(bad)):
                q.check_settings({"machine_rate_per_h": bad})
        for bad in ({"pricing": {"method": "margin", "percent": 100}}, {"pricing": {"method": "profit", "percent": 5}},
                    {"currency": "XYZ"}, {"rate": 5}, {"taxes": [{"name": "", "percent": 5}]},
                    {"materials": [ACRYLIC, ACRYLIC]}, {"materials": [ACRYLIC | {"sheet_width_mm": 0}]}):
            with self.assertRaises(q.QuoteError, msg=repr(bad)):
                q.check_settings(bad)
        for bad in ({"quantity": 0}, {"quantity": 2.5}, {"quantity": True}, {"machine": {"seconds": -4}},
                    {"machine": {"seconds": 5, "basis": "guess"}}, {"material": {"use": "roll"}}, {"extra": 1}, [],
                    {"notes": "a\n" * 8 + "a"}, {"title": "a" * 121}):
            with self.assertRaises(q.QuoteError, msg=repr(bad)):
                q.check_spec(bad)
        with self.assertRaisesRegex(q.QuoteError, "larger than a sheet"):
            q.price(spec(material={"use": "area", "material_id": "ac3", "piece_width_mm": 700,
                                   "piece_height_mm": 10}), OWNER)


class Time(unittest.TestCase):
    done = {"id": "J1", "name": "sign", "outcome": "ended", "kind": "cut", "duration_s": 900.04}

    def test_estimated_and_measured(self):
        entry = q.time_from_job(SimpleNamespace(seconds=123.45678901234567), 4)
        self.assertEqual((entry["seconds"], entry["basis"], entry["pieces_per_run"]), ("123.5", "estimated", 4))
        entry = q.time_from_job(self.done)
        self.assertEqual((entry["seconds"], entry["basis"], entry["job_id"]), ("900", "measured", "J1"))

    def test_unusable_jobs(self):
        for change in ({"outcome": "stopped"}, {"outcome": None}, {"outcome": "fault"}, {"kind": "outline"},
                       {"duration_s": None}, {"duration_s": 0}, {"duration_s": float("nan")}):
            with self.assertRaises(q.QuoteError, msg=change):
                q.time_from_job(self.done | change)
        with self.assertRaises(q.QuoteError):
            q.time_from_job(SimpleNamespace(seconds=0.0))

    def test_real_converted_job(self):
        from laserbox.live_job import convert
        job = convert("G21 G90 G94\nG00 G17 G40 G21 G54\nG90\nM4\nM8\nG0 X10Y10\nG1 X30S600F900\nG1 Y30\n"
                      "M9\nG1 S0\nM5\nG90\nG0 X0Y0\nM5\nM2\nM2\n", 3)
        self.assertGreater(float(q.time_from_job(job)["seconds"]), 2)


class Book(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.now = Path(folder.name) / "shop", NOW
        self.book = q.QuoteBook(self.folder, clock=lambda: self.now)

    def test_first_use_is_blank(self):
        s = self.book.settings()
        self.assertEqual([f["key"] for f in s["fields"] if f["set"]], ["currency"])
        self.assertFalse(self.folder.exists())
        self.assertFalse(self.book.preview(spec())["ready"])

    def test_round_trip_and_privacy(self):
        self.book.save_settings(OWNER)
        saved = self.book.save(spec())
        again = q.QuoteBook(self.folder).get(saved["id"])
        self.assertEqual(saved, again)
        self.assertRegex(saved["id"], r"^Q261229-[0-9A-F]{6}$")
        json.dumps(saved, allow_nan=False)
        if os.name != "nt":
            for path in self.folder.rglob("*"):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700 if path.is_dir() else 0o600)
        self.assertEqual(self.book.list()["quotes"][0]["total"], "138.99")
        self.book.delete(saved["id"])
        self.assertEqual(self.book.list(), {"quotes": [], "damaged": 0})

    def test_new_rates_do_not_change_a_saved_quote(self):
        self.book.save_settings(OWNER)
        saved = self.book.save(spec())
        self.book.save_settings({"machine_rate_per_h": 999})
        self.assertEqual(self.book.get(saved["id"])["result"], saved["result"])
        job = Time.done | {"duration_s": 1200}
        after = self.book.use_measured(saved["id"], job)         # saved rate of 30, twice the time
        self.assertEqual(cost(after["result"], "machine"), "20.00")
        self.assertEqual(after["result"]["time"]["basis"], "measured")
        self.assertEqual(after["change"], {"seconds_per_run_before": "600", "seconds_per_run_now": "1200",
                                           "subtotal_before": "123.00", "subtotal_now": "138.00", "difference": "15.00"})
        self.assertEqual(after["revisions"][0]["result"], saved["result"])
        edited = self.book.save(after["spec"], saved["id"])
        self.assertEqual(cost(edited["result"], "machine"), "666.00")  # an edit uses the rates set now
        self.assertEqual(edited["result"]["time"]["basis"], "measured")

    def test_a_stopped_job_leaves_the_quote_alone(self):
        self.book.save_settings(OWNER)
        saved = self.book.save(spec())
        with self.assertRaises(q.QuoteError):
            self.book.use_measured(saved["id"], Time.done | {"outcome": "stopped"})
        self.assertEqual(self.book.get(saved["id"]), saved)

    def test_revisions_are_bounded(self):
        self.book.save_settings(OWNER)
        saved = self.book.save(spec())
        for _ in range(q.MAX_REVISIONS + 5):
            saved = self.book.save(spec(), saved["id"])
        self.assertEqual(len(saved["revisions"]), q.MAX_REVISIONS)

    def test_damaged_files_are_kept(self):
        self.book.save_settings(OWNER)
        saved = self.book.save(spec())
        for path in (self.folder / "quote-settings.json", self.folder / "quotes" / f"{saved['id']}.json"):
            path.write_text("{broken")
        with self.assertRaises(q.QuoteError):
            self.book.save_settings({"setup_fee": 1})
        self.assertEqual((self.folder / "quote-settings.json").read_text(), "{broken")
        self.assertEqual(self.book.list(), {"quotes": [], "damaged": 1})

    def test_ids_cannot_leave_the_folder(self):
        for bad in ("../quote-settings", "Q261229-ABCDEF/..", "", None, 5):
            with self.assertRaises(q.QuoteError):
                self.book.get(bad)

    def test_customer_page(self):
        attack = '<script>alert("x")</script>'
        self.book.save_settings(OWNER | {"shop_name": attack, "shop_details": "1 Main St\n" + attack})
        saved = self.book.save(spec(title=attack, customer=attack, notes=attack))
        page = self.book.export_html(saved["id"])["html"]
        tags = []
        parser = HTMLParser()
        parser.handle_starttag = lambda tag, attrs: tags.append(tag)
        parser.feed(page)
        self.assertNotIn("script", tags)
        for text in ("$138.99", "$15.99", "Tax A 13%", "$12.30 each", "about 20 min (estimated)", "29 December 2026"):
            self.assertIn(text, page)
        for private in ("$72.00", "$51.00", "41.5", "70.8", "arkup", "argin", "rofit", "$52.00"):
            self.assertNotIn(private, page.split("</style>")[1])
        self.assertNotRegex(page, r"(?:src|href)=|url\(|https?:")

    def test_page_needs_a_finished_quote_and_shop_name(self):
        draft = self.book.save(spec())
        with self.assertRaisesRegex(q.QuoteError, "Machine rate per hour is not set"):
            self.book.export_html(draft["id"])
        self.book.save_settings(OWNER | {"shop_name": None, "taxes": None, "minimum_charge": 500})
        saved = self.book.save(spec())
        with self.assertRaisesRegex(q.QuoteError, "Shop name is not set"):
            self.book.export_html(saved["id"])
        self.book.save_settings({"shop_name": "Test Shop"})
        page = self.book.export_html(self.book.save(spec(), saved["id"])["id"])["html"]
        for text in ("Total before tax", "Tax is not included.", "Added to reach the minimum charge", "$500.00"):
            self.assertIn(text, page)


if __name__ == "__main__":
    unittest.main()
