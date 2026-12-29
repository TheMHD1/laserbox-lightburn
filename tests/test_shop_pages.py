"""The camera matching, print and cut, and blanks routes over HTTP, with fake photos and drivers."""
from base64 import b64encode
import json
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from laserbox.shop import align, web_align
from laserbox.shop.web import BROKEN, ROUTES
from tests.shop_fixture import Bench, seen
from tests.test_shop_blanks import SQUARE
from tests.test_shop_printcut import ART

SHEET = {"material": "acrylic", "thickness": 3, "width": 300, "height": 200}


class Pages(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.bench = Bench(folder.name)
        self.bench.__enter__()
        self.addCleanup(self.bench.__exit__)
        self.camera, self.client, self.driver = self.bench.camera, self.bench.companion.client, self.bench.driver

    def raw(self, route, params):
        app = self.bench.app
        ask = Request(f"{app.url}/api/shop/{route}", json.dumps(params).encode(), {"X-Laserbox-Session": app.session})
        with urlopen(ask, timeout=60) as reply:
            return reply.headers.get_content_type(), reply.read()

    def call(self, route, **params):
        return json.loads(self.raw(route, params)[1])

    def refused(self, route, **params):
        try:
            self.raw(route, params)
        except HTTPError as error:
            with error:
                self.assertEqual(error.code, 400)
                return json.loads(error.read())["error"]
        self.fail(route + " was accepted")

    def matched(self, **sheet):
        """Go through the whole matching once."""
        plan = self.call("align/plan", **{**SHEET, **sheet})["plan"]
        self.camera.scene("marks")
        found = self.call("align/photo", plan=plan["id"], keep_earlier=True)
        self.assertTrue(found["ok"], found["reason"])
        return found, self.call("align/save", photo=found["photo"])

    # ---------------------------------------------------------------- camera matching

    def test_routes_load(self):
        self.assertEqual({k: v for k, v in BROKEN.items() if k in ("web_align", "web_printcut", "web_blanks")}, {})
        self.assertLessEqual({"align/save", "printcut/confirm", "blanks/confirm"}, set(ROUTES))

    def test_one_job_one_photo_and_saved_only_on_the_click(self):
        first = self.call("align/status")
        self.assertIsNone(first["plan"])
        self.assertIn("not matched", first["beam"]["warning"])
        plan = self.call("align/plan", **SHEET)["plan"]
        self.assertEqual((len(plan["marks"]), plan["at"], plan["tried"]), (20, [95, 45], True))
        program = self.call("align/program", plan=plan["id"])
        self.assertEqual(program["gcode"].count("G1 X"), 20)
        self.assertEqual(self.driver.calls, [])                  # planning and reading send nothing

        self.driver.mm = 3
        job = self.driver.submit(program["name"], program["gcode"])
        self.call("align/sent", plan=plan["id"], job=job)
        self.assertEqual(self.call("align/status")["plan"]["job"], job)
        self.camera.scene("marks")
        self.assertIn("not finished", self.refused("align/photo", plan=plan["id"]))
        self.assertIn("still open", self.refused("align/plan", **SHEET))
        self.driver.end("ended", "The Laserbox reports the job has ended.", "job_finished")

        found = self.call("align/photo", plan=plan["id"])
        self.assertEqual((found["found"], found["ok"], found["good"], found["notes"]), (20, True, True, []))
        self.assertLess(found["error"]["typical"], .1)
        self.assertGreater(found["error"]["before"], .8)
        self.assertEqual(self.raw("align/picture", {"photo": found["photo"]})[1][:2], b"\xff\xd8")
        self.assertFalse(self.call("align/status")["beam"]["calibrated"])
        saved = self.call("align/save", photo=found["photo"])
        self.assertTrue(saved["beam"]["calibrated"])
        self.assertIsNone(saved["beam"]["warning"])
        beam = web_align.open_beam(self.bench.app)
        x, y = beam.photo_to_bed(*seen((200, 120)), 3)
        self.assertLess(abs(x-200)+abs(y-120), .15)
        self.assertIn("expired", self.refused("align/save", photo=found["photo"]))

    def test_a_poor_photo_shows_why_and_cannot_be_saved(self):
        plan = self.call("align/plan", **SHEET)["plan"]
        self.camera.scene("few-marks")
        found = self.call("align/photo", plan=plan["id"])
        self.assertEqual((found["ok"], found["found"], found["error"]), (False, 4, None))
        self.assertIn("usable marks", found["reason"])
        self.assertEqual(sum(m["reason"] == "No mark was found there." for m in found["marks"]), 16)
        self.assertIn("nothing to save", self.refused("align/save", photo=found["photo"]))
        self.assertFalse(web_align.open_beam(self.bench.app).calibrated)

    def test_wrong_input_and_old_pages_are_refused(self):
        for bad in ({"width": 50}, {"height": 400}, {"thickness": None}, {"material": "steel"}, {"material": ["x"]}):
            with self.subTest(bad=bad):
                self.refused("align/plan", **{**SHEET, **bad})
        old = self.call("align/plan", **SHEET)["plan"]["id"]
        self.call("align/plan", **SHEET)
        for route in ("align/program", "align/photo", "align/sent"):
            self.assertIn("newer plan", self.refused(route, plan=old, job="A"))
        self.assertIn("newer plan", self.refused("align/photo"))
        self.refused("align/picture", photo=["x"])

    def test_a_second_thickness_can_join_the_first(self):
        self.matched()
        found, saved = self.matched(thickness=6)
        self.assertEqual(saved["thickness_range"], [3, 6])
        self.assertEqual(found["found"], 20)
        beam = web_align.open_beam(self.bench.app)
        self.assertIsNone(web_align.beam_note(beam, 4.5, [(200, 120)])["warning"])
        plan = self.call("align/plan", **SHEET)["plan"]
        only = self.call("align/photo", plan=plan["id"], keep_earlier=False)
        self.assertEqual(self.call("align/save", photo=only["photo"])["thickness_range"], [3, 3])

    def test_the_note_names_a_missing_or_unsuitable_matching(self):
        beam = align.BeamMap.identity("grid")
        self.assertIn("not matched", web_align.beam_note(beam, 3)["warning"])
        self.matched()
        beam = web_align.open_beam(self.bench.app)
        self.assertIn("3 mm material, not on 10 mm", web_align.beam_note(beam, 10)["warning"])
        self.assertIn("outside the area", web_align.beam_note(beam, 3, [(5, 5)])["warning"])
        self.assertIsNone(web_align.beam_note(beam, 3, [(245, 145)])["warning"])
        self.camera.grid = type("Grid", (), {"grid_id": "other"})()
        self.assertFalse(web_align.open_beam(self.bench.app).calibrated)

    def test_without_a_support_folder_nothing_is_stored(self):
        self.bench.app.support = self.camera.support = None
        self.assertFalse(self.call("align/status")["ready"])
        self.assertIn("installed program", self.refused("align/plan", **SHEET))
        self.assertEqual(self.call("printcut/status")["sheets"], [])

    # ------------------------------------------------------------------ print and cut

    def sheet(self):
        return self.call("printcut/sheet", svg=b64encode(ART).decode(), name="Label <1>", colours=["#ff0000"],
                         paper="letter")["sheet"]

    def test_line_colours_of_a_design(self):
        seen = self.call("printcut/look", svg=b64encode(ART).decode())
        self.assertEqual((seen["colours"], seen["whole"]), ([{"colour": "#ff0000", "shapes": 1}], False))
        seen = self.call("printcut/look", svg=b64encode(SQUARE).decode())
        self.assertEqual((len(seen["colours"]), seen["whole"], seen["size"]), (2, True, [18, 8]))
        for bad in ("", "%%%", b64encode(b"not svg").decode(), 5):
            self.refused("printcut/look", svg=bad)

    def test_print_and_cut_from_sheet_to_checked_job(self):
        made = self.sheet()
        self.assertEqual(self.call("printcut/status")["sheets"], [made])
        kind, printed = self.raw("printcut/print", {"sheet": made["id"]})
        self.assertEqual(kind, "image/svg+xml")
        self.assertIn(b"laserbox-registration-marks", printed)
        self.camera.scene("sheet")
        found = self.call("printcut/find", sheet=made["id"], thickness=3)
        self.assertTrue(found["ok"], found["reason"])
        self.assertNotIn("layout", json.dumps(found))
        photo = {"photo": found["photo"]}
        for route in ("printcut/file", "printcut/lightburn", "printcut/check"):
            self.assertIn("Confirm", self.refused(route, **photo))
        self.assertIn("changed", self.refused("printcut/confirm", **photo, preview="0"*64))
        done = self.call("printcut/confirm", **photo, preview=found["preview"])
        self.assertEqual(self.client.uploads, [])                # confirming alone sends nothing

        self.client.device = "Laserbox USB • Preview"
        self.assertIn("Laserbox LIVE", self.refused("printcut/lightburn", **photo))
        self.client.device = "Laserbox LIVE"
        self.assertEqual(self.call("printcut/lightburn", **photo), {"sent": True, "others": 0})
        data, options = self.client.uploads[0]
        self.assertEqual((options["position_x"], options["position_y"]), (done["by_hand"]["x"], done["by_hand"]["y"]))
        self.assertEqual((options["origin"], options["replace"]), ("center", False))
        self.assertEqual(self.raw("printcut/file", photo)[1], data)
        self.assertIn("cut twice", self.refused("printcut/lightburn", **photo))
        self.call("printcut/confirm", **photo, preview=found["preview"])      # confirming again changes nothing
        self.assertIn("cut twice", self.refused("printcut/lightburn", **photo))

        self.assertIn("No job is waiting", self.refused("printcut/check", **photo))
        self.driver.mm = 3
        self.driver.submit("Label", "")
        self.assertTrue(self.call("printcut/check", **photo)["ok"])
        self.driver.job["thickness_mm"] = 6
        self.assertIn("focus", self.call("printcut/check", **photo)["reason"])
        self.client.uploads[-1] = (b'<path d="M10 10 L20 20"/>', {})
        self.assertIn("Do not start", self.call("printcut/check", **photo)["reason"])

    def test_a_lost_answer_from_lightburn_is_not_sent_twice(self):
        made = self.sheet()
        self.camera.scene("sheet")
        found = self.call("printcut/find", sheet=made["id"], thickness=3)
        self.call("printcut/confirm", photo=found["photo"], preview=found["preview"])
        with patch.object(self.client, "upload_file", side_effect=OSError):
            self.assertIn("did not confirm", self.refused("printcut/lightburn", photo=found["photo"]))
        self.assertIn("cut twice", self.refused("printcut/lightburn", photo=found["photo"]))
        self.assertTrue(self.call("printcut/lightburn", photo=found["photo"], again=True)["sent"])

    def test_hidden_marks_and_a_changed_matching_stop_the_cut(self):
        made = self.sheet()
        self.camera.scene("covered-sheet")
        found = self.call("printcut/find", sheet=made["id"], thickness=3)
        self.assertFalse(found["ok"])
        self.assertIn("Only 2 of 4", found["reason"])
        self.refused("printcut/confirm", photo=found["photo"], preview=found["preview"])
        self.camera.scene("sheet")
        found = self.call("printcut/find", sheet=made["id"], thickness=3)
        self.matched()
        self.assertIn("matching changed", self.refused("printcut/confirm", photo=found["photo"], preview=found["preview"]))
        for bad in ("../../private/live-token", None, "0"*16):
            self.refused("printcut/find", sheet=bad, thickness=3)

    # ------------------------------------------------------------------- loose blanks

    def test_blanks_from_photo_to_confirmed_file(self):
        self.camera.scene("blanks")
        art = self.call("blanks/design", svg=b64encode(SQUARE).decode())["design"]
        found = self.call("blanks/find", thickness=3)
        usable = [b for b in found["blanks"] if b["usable"]]
        doubtful = [b for b in found["blanks"] if not b["usable"]]
        self.assertEqual((len(usable), len(doubtful)), (3, 1))
        self.assertTrue(doubtful[0]["reasons"])
        photo = {"photo": found["photo"]}
        with_added = self.call("blanks/correct", **photo, list=found["list"], edits=[
            {"op": "remove", "id": doubtful[0]["id"]},
            {"op": "add", "space": "bed", "x": 400, "y": 200, "width": 60, "height": 30}])
        self.assertEqual(sum(b["usable"] for b in with_added["blanks"]), 4)
        self.assertIn("another window", self.refused("blanks/preview", **photo, list=found["list"], design=art,
                                                     ids=[usable[0]["id"]], margin=2))
        ask = {**photo, "list": with_added["list"], "design": art, "margin": 2,
               "ids": [b["id"] for b in with_added["blanks"]]}
        first = self.call("blanks/preview", **ask)
        shown = self.call("blanks/preview", **ask, turns={str(usable[0]["id"]): 180}, colours=["#ff0000"])
        self.assertTrue(shown["ok"], shown["reason"])
        self.assertEqual({line["colour"] for line in shown["lines"]}, {"#ff0000"})
        self.assertIn("changed", self.refused("blanks/confirm", **photo, list=with_added["list"], preview=first["preview"]))
        self.assertIn("Confirm", self.refused("blanks/file", **photo))
        self.call("blanks/confirm", **photo, list=with_added["list"], preview=shown["preview"])
        self.assertEqual(self.raw("blanks/file", photo)[1].count(b"<path"), 4)
        self.assertTrue(self.call("blanks/lightburn", **photo)["sent"])
        self.assertEqual(len(self.client.uploads), 1)

        self.assertFalse(self.call("blanks/preview", **{**ask, "margin": 40})["ok"])
        self.assertIn("Confirm", self.refused("blanks/file", **photo))       # a new preview needs a new click
        for bad in ({"ids": "all"}, {"ids": [99]}, {"turns": [1]}, {"margin": None}, {"design": "x"}):
            with self.subTest(bad=bad):
                self.refused("blanks/preview", **{**ask, **bad})

    def test_an_empty_bed_says_what_to_do(self):
        self.camera.scene("empty")
        found = self.call("blanks/find", thickness=3, wanted={"width": 60, "height": 30, "shape": "rect"})
        self.assertEqual((found["ok"], found["blanks"]), (False, []))
        self.assertIn("by hand", found["reason"])


if __name__ == "__main__":
    unittest.main()
