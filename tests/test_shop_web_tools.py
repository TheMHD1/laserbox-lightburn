"""Routes of trace, offcuts, quotes and tube care. Made-up photos, temporary folders, no network."""
from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from laserbox.live_api import LiveDown
from laserbox.shop import web_offcuts, web_quote, web_trace, web_tubecare
from laserbox.shop.align import BeamMap
from laserbox.shop.web_printcut import LIVE_DEVICE

JOB = {"id": "J1", "name": "Signs", "kind": "cut", "outcome": "ended", "duration_s": 330, "sent_unix": 5}


def bed():
    photo = Image.new("RGB", (1960, 1160), (14, 12, 16))
    draw = ImageDraw.Draw(photo)
    draw.rectangle((160, 160, 960, 760), fill=(210, 210, 204))              # 40..240 x 40..190 mm
    draw.line((320, 320, 720, 320), fill=(25, 25, 28), width=5)             # 80..180 mm at Y 80
    data = BytesIO()
    photo.save(data, "JPEG", quality=92)
    return data.getvalue()


class Live:
    def __init__(self):
        self.asked, self.jobs, self.water, self.down = [], [JOB], 21.0, False

    def json(self, method, path, body=None, *, timeout=4.0):
        self.asked.append((method, path))
        if self.down:
            raise LiveDown("The live driver is not running.")
        if path == "/jobs":
            return 200, {"jobs": self.jobs}
        reading = lambda value: {"value": value, "age_s": .2, "stale": False}
        return 200, {"sensors": {"water_c": reading(self.water), "laser_hours": reading(120.0)}, "job": None, "faults": []}


class LightBurn:
    def __init__(self):
        self.sent = []

    def _client(self):
        return self

    def status(self):
        return {"device_name": LIVE_DEVICE}

    def project(self):
        return {"workspace": {"machine_size": {"x": 490, "y": 290}}, "shape_count": 0}

    def upload_file(self, data, *, filename, **where):
        self.sent.append(where)


class Moved(BeamMap):
    """A stand-in for a saved matching: the beam lands 2 mm right of the photo."""
    calibrated, area, thickness_range = True, (0, 0, 490, 290), (3, 3)

    def __init__(self):
        super().__init__()
        self.created = "then"

    def photo_to_bed(self, x, y, thickness):
        return x+2, y

    def bed_to_photo(self, x, y, thickness):
        return x-2, y

    def covers(self, x, y, thickness):
        return True

    def describe(self):
        return {"text": "Matched to the beam."}


class ToolTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.heights = []
        self.app = SimpleNamespace(
            support=Path(folder.name), live=Live(), lb=LightBurn(), stopping=threading.Event(),
            device=SimpleNamespace(grid=SimpleNamespace(grid_id="grid")),
            preview=SimpleNamespace(result=lambda revision=None: None),
            bed_photo=lambda mm: self.heights.append(mm) or bed())
        self.addCleanup(self.app.stopping.set)

    def call(self, route, **params):
        tool = {"trace": web_trace, "offcuts": web_offcuts, "quote": web_quote, "tubecare": web_tubecare}
        answer = tool[route.split("/")[0]].ROUTES[route](self.app, params)
        if isinstance(answer, dict):
            json.dumps(answer, allow_nan=False)
        return answer


class TraceRoutesTest(ToolTest):
    def find(self, **more):
        photo = self.call("trace/photo", thickness=3.04)
        return photo, self.call("trace/find", photo=photo["photo"], region=[60, 60, 200, 100], **more)

    def test_the_tool_uses_the_thickness_of_the_shown_photo(self):
        real, seen = web_trace._desk.detect, []
        with patch.object(web_trace._desk, "detect", lambda *a, **k: seen.append(a[1]) or real(*a, **k)):
            photo, found = self.find(thickness=12)
        self.assertEqual((self.heights, photo["thickness"], seen[0]["thickness"]), ([3.0], 3.0, 3.0))
        self.assertTrue(found["ok"])
        self.assertIn("not matched", found["beam"]["warning"])
        self.assertFalse([w for w in found["warnings"] if "matched" in w], "said once, in the note")

    def test_nothing_leaves_before_confirming_what_is_shown(self):
        photo, first = self.find()
        key = {"photo": photo["photo"]}
        for route in ("trace/file", "trace/lightburn"):
            with self.assertRaisesRegex(ValueError, "Confirm"):
                self.call(route, **key)
        second = self.call("trace/find", **key, region=[60, 60, 210, 100])
        with self.assertRaisesRegex(ValueError, "changed"):
            self.call("trace/confirm", **key, id=first["id"], digest=first["digest"])
        self.assertFalse(self.call("trace/confirm", **key, id=second["id"], digest="0"*64)["ok"])
        self.assertTrue(self.call("trace/confirm", **key, id=second["id"], digest=second["digest"])["ok"])
        self.call("trace/lightburn", **key)
        with self.assertRaisesRegex(ValueError, "already"):
            self.call("trace/lightburn", **key)
        [sent] = self.app.lb.sent
        self.assertEqual(sent["origin"], "center")
        self.assertAlmostEqual(sent["position_x"], 130, delta=.5)
        self.assertAlmostEqual(sent["position_y"], 80, delta=.5)
        self.call("trace/find", **key, region=[60, 60, 200, 100])
        with self.assertRaisesRegex(ValueError, "Confirm"):                 # a new result withdraws the old yes
            self.call("trace/file", **key)

    def test_a_new_matching_makes_the_photo_old(self):
        photo, _ = self.find()
        with patch.object(web_trace, "open_beam", lambda app: Moved()), \
                patch("laserbox.shop.web_printcut.open_beam", lambda app: Moved()), \
                self.assertRaisesRegex(ValueError, "Take a new photo"):
            self.call("trace/find", photo=photo["photo"], region=[60, 60, 200, 100])


class OffcutRoutesTest(ToolTest):
    def keep(self):
        photo = self.call("offcuts/photo", thickness=3)["photo"]
        seen = self.call("offcuts/find", photo=photo)
        self.assertTrue(seen["ok"], seen)
        lines = [n for n, h in enumerate(seen["pieces"][0]["holes"]) if h["kind"] != "opening"]
        self.assertTrue(self.call("offcuts/confirm", id=seen["id"], digest=seen["digest"], allow=lines)["ok"])
        return photo, seen

    def test_save_needs_a_confirmed_outline(self):
        photo = self.call("offcuts/photo", thickness=3)["photo"]
        seen = self.call("offcuts/find", photo=photo)
        self.assertFalse(self.call("offcuts/save", id=seen["id"], material="Oak")["ok"])
        self.assertEqual(self.call("offcuts/shelf")["pieces"], [])

    def test_a_used_area_belongs_to_the_search_that_found_it(self):
        _, seen = self.keep()
        self.assertEqual(self.call("offcuts/save", id=seen["id"], material="Oak")["piece"]["thickness"], 3)
        found = self.call("offcuts/fit", source="size", width=50, height=40, margin=5, material="oak", thickness=3)
        self.assertEqual(len(found["matches"]), 1)
        xs = [x for x, _ in found["matches"][0]["lines"][0]["points"]]
        self.assertAlmostEqual(max(xs)-min(xs), 50, delta=.05)
        self.call("offcuts/fit", source="size", width=10, height=10, margin=5)     # another search in between
        use = self.call("offcuts/use", search=found["search"], match=0, job="Signs")
        before = self.call("offcuts/shelf")["pieces"][0]["area_mm2"]
        self.assertAlmostEqual(use["area_before_mm2"]-use["area_after_mm2"], 2000, delta=60)
        self.assertEqual(before, use["area_before_mm2"], "a preview changes nothing")
        self.assertTrue(self.call("offcuts/used", id=use["id"], digest=use["digest"])["ok"])
        self.assertLess(self.call("offcuts/shelf")["pieces"][0]["area_mm2"], before)
        for wrong in (1, -1, None, True):
            with self.assertRaises(ValueError):
                self.call("offcuts/use", search=found["search"], match=wrong)

    def test_a_place_on_the_bed_is_drawn_back_on_the_photo(self):
        with patch.object(web_offcuts, "open_beam", lambda app: Moved()), \
                patch.object(web_trace, "open_beam", lambda app: Moved()), \
                patch("laserbox.shop.web_printcut.open_beam", lambda app: Moved()):
            photo, seen = self.keep()
            self.assertIsNone(seen["beam"]["warning"])
            place = self.call("offcuts/fit_on_bed", photo=photo, id=seen["id"], source="size", width=50, height=40, margin=5)
        self.assertTrue(place["ok"], place)
        xs = [x for x, _ in place["lines"][0]["points"]]
        self.assertAlmostEqual((min(xs)+max(xs))/2, place["placement"]["center"][0]-2, delta=.05)

    def test_erase_needs_removing_and_confirming(self):
        _, seen = self.keep()
        number = self.call("offcuts/save", id=seen["id"], material="Oak")["piece"]["id"]
        self.assertFalse(self.call("offcuts/erase", piece=number, confirm=True)["ok"])
        self.call("offcuts/update", piece=number, status="deleted")
        self.assertFalse(self.call("offcuts/erase", piece=number)["ok"])
        self.assertEqual(self.call("offcuts/shelf", show="deleted")["counts"], {"shelf": 0, "used": 0, "deleted": 1})

    def test_toolpath_needs_a_complete_drawing(self):
        with self.assertRaisesRegex(ValueError, "Toolpath"):
            self.call("offcuts/fit", source="toolpath", margin=3)
        self.app.preview.result = lambda revision=None: {"handoff": {"fits": True}, "segments": [[0, 0, 40, 0, 1], [40, 0, 40, 30, 1]]}
        self.assertEqual(self.call("offcuts/fit", source="toolpath", margin=3)["considered"], 0)


class QuoteRoutesTest(ToolTest):
    RATES = {"machine_rate_per_h": "60", "labour_rate_per_h": "40", "setup_fee": "0", "minimum_charge": "0",
             "pricing": {"method": "markup", "percent": "0"}, "taxes": []}
    SPEC = {"title": "Sign", "quantity": 1, "machine": {"pieces_per_run": 1, "minutes": "10", "seconds": "30"},
            "material": {"use": "none"}, "labour": {"once_minutes": "0", "per_piece_minutes": "0"}}

    def test_empty_rates_are_named_and_give_no_amount(self):
        self.assertEqual(len(self.call("quote/start")["settings"]["fill_in"]), 5)
        result = self.call("quote/price", spec=self.SPEC)
        self.assertEqual((result["ready"], result["missing_here"], result["totals"]["total"]), (False, [], None))
        self.assertIn("Machine rate per hour is not set.", result["missing_rates"])
        spec = {**self.SPEC, "machine": {"minutes": "", "seconds": ""}}
        self.assertEqual(self.call("quote/price", spec=spec)["missing_here"], ["Machine time is not set."])

    def test_the_browser_cannot_call_a_time_measured(self):
        self.call("quote/settings", changes=self.RATES)
        spec = {**self.SPEC, "machine": {**self.SPEC["machine"], "basis": "measured", "job_id": "J1"}}
        quote = self.call("quote/save", spec=spec)
        self.assertEqual((quote["spec"]["machine"]["basis"], quote["result"]["totals"]["total"]), ("estimated", "10.50"))
        self.assertEqual(quote["time"], {"minutes": "10", "seconds": "30"})
        self.assertEqual([p for p in self.app.live.asked if p[1] == "/jobs"], [], "jobs are read only when asked for")

    def test_measured_time_comes_from_the_driver_and_survives_an_edit(self):
        self.call("quote/settings", changes=self.RATES)
        quote = self.call("quote/save", spec=self.SPEC)["id"]
        self.app.live.jobs = [{**JOB, "id": "BAD", "outcome": "stopped"}, {**JOB, "id": "BOX", "kind": "outline"},
                              {**JOB, "id": "OPEN", "outcome": None, "duration_s": None}, JOB]
        self.assertEqual([j["id"] for j in self.call("quote/jobs")["jobs"]], ["J1"])
        with self.assertRaises(ValueError):
            self.call("quote/measured", quote=quote, job="BAD")
        done = self.call("quote/measured", quote=quote, job="J1")
        self.assertEqual((done["change"]["subtotal_before"], done["change"]["subtotal_now"]), ("10.50", "5.50"))
        kept = self.call("quote/save", quote=quote, spec={**self.SPEC, "quantity": 2, "machine": {"pieces_per_run": 1, "keep": True}})
        self.assertEqual((kept["spec"]["machine"]["job_id"], kept["result"]["totals"]["total"]), ("J1", "11.00"))
        typed = self.call("quote/save", quote=quote, spec=self.SPEC)
        self.assertEqual((typed["spec"]["machine"]["basis"], typed["spec"]["machine"]["job_id"]), ("estimated", None))

    def test_silent_driver_and_missing_workspace(self):
        self.app.live.down = True
        self.assertEqual(self.call("quote/jobs"), {"driver": False, "jobs": []})
        self.app.support = None
        self.assertEqual(self.call("quote/start"), {"ready": False})
        with self.assertRaisesRegex(ValueError, "installed"):
            self.call("quote/settings", changes={})

    def test_estimate_from_a_lightburn_file(self):
        text = "G21 G90 G94\nM4\nG0 X40 Y30\nG1 X100 S600 F1020\nY70\nX40\nY30\nM5\nM2\n"
        found = self.call("quote/estimate", gcode=text, thickness=3)
        self.assertGreater(float(found["minutes"])*60+float(found["seconds"]), 200/17)


class TubeCareRoutesTest(ToolTest):
    def test_one_watcher_feeds_one_history_without_attending(self):
        with patch.object(web_tubecare, "EVERY", .05):
            threads = [threading.Thread(target=self.call, args=("tubecare/report",)) for _ in range(8)]
            [t.start() for t in threads]
            [t.join() for t in threads]
            self.assertEqual(sum(t.name == "Tube care" for t in threading.enumerate()), 1)
            first = web_tubecare.watch(self.app)
            count = len(self.app.live.asked)
            time.sleep(.3)
            self.assertGreater(len(self.app.live.asked), count, "it goes on without the page")
            self.assertIs(web_tubecare.watch(self.app), first)
        self.assertEqual(set(self.app.live.asked), {("GET", "/state")})
        self.assertEqual(len(first.care.samples), 1)
        self.app.stopping.set()
        time.sleep(.2)
        self.assertFalse([t for t in threading.enumerate() if t.name == "Tube care"])

    def test_note_and_open_checks_are_always_there(self):
        for down in (False, True):
            self.app.live.down = down
            answer = web_tubecare.watch(self.app).answer(fresh=True)
            self.assertEqual((answer["driver"], answer["report"]["level"]), (not down, "unknown" if down else "none"))
            self.assertIn("do not show that water is flowing", answer["report"]["note"])
            self.assertTrue(answer["report"]["not_checked"])

    def test_a_damaged_file_never_leaves_an_old_report(self):
        self.call("tubecare/room", temp_c="22", humidity_pct="50")
        (self.app.support/"shop/tubecare.json").write_text("{broken")
        answer = web_tubecare.watch(self.app).answer(fresh=True)
        self.assertIsNone(answer["report"])
        self.assertIn("cannot be read", answer["error"])

    def test_service_uses_the_machine_hours(self):
        added = self.call("tubecare/service", label="Change the water", every_h="50", id=None)
        key = added["report"]["service"][0]["id"]
        self.assertEqual(self.call("tubecare/done", id=key, hours=1)["report"]["service"][0]["done_at_h"], 120)
        self.app.live.down = True
        with self.assertRaisesRegex(ValueError, "not known now"):
            self.call("tubecare/done", id=key)

    def test_without_a_workspace_the_page_gets_a_plain_answer(self):
        self.app.support = None
        self.assertEqual(self.call("tubecare/report"), {"ready": False})


if __name__ == "__main__":
    unittest.main()
