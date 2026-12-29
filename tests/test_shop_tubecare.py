"""Water, dew point and service warnings. Pure data, no machine."""
import json
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import os
import unittest

from laserbox.shop import tubecare as t

NOW = 1798531200.0
CUT = {"id": "J1", "phase": "running", "kind": "cut", "stopping": False}


def reading(value, age=0.5, stale=False):
    return {"value": value, "age_s": age, "stale": stale}


def room(temp=22, humidity=57, age=0):
    return {"temp_c": temp, "humidity_pct": humidity, "unix": NOW - age, "source": "typed"}


def report(value=20.0, **kw):
    return t.evaluate(now=NOW, water=reading(value), **kw)


def ids(result):
    return {m["id"]: m["level"] for m in result["messages"]}


def skipped(result):
    return {item["id"]: item["why"] for item in result["not_checked"]}


def series(values, step=60, job="J1"):
    """Earlier samples, so that the current reading comes one step after the last."""
    return [(NOW - step * (len(values) - i), v, job) for i, v in enumerate(values)]


class Water(unittest.TestCase):
    def test_limits_and_their_sources(self):
        for value, name, level, kind in ((3.99, "water_too_cold", "urgent", "firmware"), (4.0, "water_too_cold", "warning", "vendor"),
                                         (4.99, "water_too_cold", "warning", "vendor"), (25.01, "water_too_hot", "warning", "vendor"),
                                         (45.0, "water_too_hot", "warning", "vendor"), (45.01, "water_too_hot", "urgent", "firmware"),
                                         (100.0, "water_too_hot", "urgent", "firmware"), (-3.0, "water_too_cold", "urgent", "firmware")):
            result = report(value)
            self.assertEqual(ids(result), {name: level}, value)
            self.assertEqual(result["messages"][0]["source"]["kind"], kind)
        for value in (5.0, 13.06, 22.5, 25.0):
            self.assertEqual(report(value)["level"], "none", value)

    def test_owner_limits_never_hide_the_machine_limit(self):
        own = {"water_high_c": 30, "water_low_c": 15}
        self.assertEqual(ids(report(28, settings=own)), {})
        self.assertEqual(report(31, settings=own)["messages"][0]["source"], {"kind": "owner", "ref": "Your setting"})
        self.assertEqual(ids(report(14, settings=own)), {"water_too_cold": "warning"})
        self.assertEqual(ids(report(46, settings={"water_high_c": 45})), {"water_too_hot": "urgent"})
        for bad in ({"water_high_c": 46}, {"water_low_c": 3}, {"water_high_c": True}, {"other": 1}, []):
            with self.assertRaises(t.TubeCareError):
                t.check_settings(bad)

    def test_unknown_water_is_never_fine(self):
        for bad in (None, {}, reading(None), reading("22"), reading(float("nan")), reading(True), reading(20, None),
                    reading(20, 61), reading(20, stale=True), {"value": 20, "age_s": 1}):
            result = t.evaluate(now=NOW, water=bad)
            self.assertEqual(result["level"], "unknown", bad)
            self.assertIsNone(result["water"]["c"])
            self.assertIn("water", skipped(result))

    def test_failed_sensor_values(self):
        for value in (0, 0.0, 1000.0):
            self.assertEqual(ids(report(value)), {"water_sensor": "warning"})

    def test_stand_in_of_exactly_25(self):
        self.assertEqual(ids(report(25.0, samples=series([44.0]))), {"water_sensor": "warning"})
        self.assertEqual(ids(report(25.0, samples=series([24.6]))), {})          # really passing 25
        self.assertEqual(ids(report(25.0, samples=series([20.0], step=400))), {})   # too long ago to tell

    def test_machine_codes(self):
        for code, name in (("Qx01 0", "water_too_cold"), ("Qx01_1", "water_too_hot"), ("Qx01 2", "water_sensor"),
                           ("Qx03 0", "water_level"), ("Qx04", "water_leak"), ("Qx08_0", "water_pump")):
            result = report(alarms=[{"code": code, "text": "?"}])
            self.assertEqual(ids(result), {name: "urgent"})
            self.assertTrue(result["messages"][0]["source"]["ref"])
        self.assertEqual(ids(report(alarms=["Qx01 3", "Qx03 1", "Qx08 1", "Wx01", None, {"code": 4}])), {})
        self.assertEqual(len(report(50, alarms=["Qx01 1"])["messages"]), 1)


class DewPoint(unittest.TestCase):
    def test_reference_values(self):
        # Saturated air is at its dew point. Others from saturation pressure 610.94 exp(17.625 t / (243.04 + t)).
        for temp in (-10, 0, 21.5, 40):
            self.assertAlmostEqual(t.dew_point(temp, 100), temp, 9)
        from math import exp
        def pressure(c): return 610.94 * exp(17.625 * c / (243.04 + c))
        for temp in (5, 15, 22, 30):
            for humidity in (20, 50, 57, 90):
                self.assertAlmostEqual(pressure(t.dew_point(temp, humidity)) / pressure(temp), humidity / 100, 9)
        self.assertAlmostEqual(t.dew_point(22, 57), 13.1, 1)
        for bad in ((22, 0), (22, 101), (60, 50), (None, 50), ("warm", 50), (True, 50)):
            with self.assertRaises(t.TubeCareError):
                t.dew_point(*bad)

    def test_warning_only_below_the_dew_point(self):
        set_ = {"room_valid_min": 60}
        cold = report(13.06, room=room(), settings=set_)
        self.assertEqual(ids(cold), {"condensation": "warning"})
        self.assertIn("could condense", cold["messages"][0]["title"])
        self.assertEqual(ids(report(13.3, room=room(), settings=set_)), {})
        near = report(14.0, room=room(), settings=set_ | {"dew_margin_c": 2})
        self.assertIn("close to the dew point", near["messages"][0]["title"])

    def test_room_is_never_assumed_and_expires(self):
        set_ = {"room_valid_min": 60}
        for value, settings, why in ((None, set_, "Type in"), ({}, set_, "Type in"), (room(age=10), {}, "Set how long"),
                                     (room(age=3601), set_, "too old"), (room(age=-5), set_, "too old"),
                                     (room(humidity=None), set_, "Type in")):
            result = report(8, room=value, settings=settings)
            self.assertNotIn("condensation", ids(result))
            self.assertIn(why, skipped(result)["dew"])
            self.assertIsNone(result["dew_point"]["c"])
        self.assertIn("condensation", ids(report(8, room=room(age=3600), settings=set_)))


class Change(unittest.TestCase):
    rise = {"rise_limit_c": 3, "rise_window_min": 10}
    flat = {"flat_after_min": 10}

    def test_no_limit_means_no_check(self):
        result = report(24, job=CUT, samples=series([10, 15, 20]))
        self.assertEqual(ids(result), {})
        self.assertTrue({"rise", "flat"} <= skipped(result).keys())

    def test_fast_rise(self):
        self.assertEqual(ids(report(23.0, job=CUT, settings=self.rise, samples=series([20, 21, 22]))),
                         {"water_rising": "warning"})
        self.assertEqual(ids(report(22.9, job=CUT, settings=self.rise, samples=series([20, 21, 22]))), {})
        slow = series([20 + i / 10 for i in range(40)])
        self.assertEqual(ids(report(24, job=CUT, settings=self.rise, samples=slow)), {})

    def test_rise_uses_only_this_job_and_no_gaps(self):
        settings = self.rise
        for samples in (series([19, 20], job="J0"), series([19, 20], job=None), series([19], step=200)):
            self.assertEqual(ids(report(24, job=CUT, settings=settings, samples=samples)), {})
        for job in (None, CUT | {"phase": "paused"}, CUT | {"kind": "outline"}, CUT | {"kind": None}, CUT | {"stopping": True}):
            result = report(24, job=job, settings=settings, samples=series([19, 20]))
            self.assertEqual(ids(result), {})
            self.assertIn("rise", skipped(result))

    def test_reading_that_never_moves(self):
        for step, count in ((60, 11), (11, 55), (10, 61)):
            result = report(21.5, job=CUT, settings=self.flat, samples=series([21.5] * count, step))
            self.assertEqual(ids(result), {"water_unchanged": "warning"}, step)
        self.assertEqual(ids(report(21.5, job=CUT, settings=self.flat, samples=series([21.5] * 9))), {})
        self.assertEqual(ids(report(21.5, job=CUT, settings=self.flat, samples=series([21.5] * 5 + [21.44] + [21.5] * 5))), {})

    def test_oldest_allowed_reading_does_not_break_the_checks(self):
        result = t.evaluate(now=NOW + .1, water=reading(22, 60.0), job=CUT,
                            settings={"rise_limit_c": 3, "rise_window_min": 1, "flat_after_min": 1})
        self.assertEqual(result["level"], "none")


class Care(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.now = Path(folder.name) / "shop", NOW
        self.care = t.TubeCare(self.folder, clock=lambda: self.now)

    def test_starts_empty_and_writes_nothing(self):
        s = self.care.settings()
        self.assertFalse(any(f["set"] for f in s["fields"]))
        result = self.care.observe(reading(21))
        self.assertEqual(result["level"], "none")
        self.assertIn("do not show that water is flowing", result["note"])
        self.assertFalse(self.folder.exists())
        json.dumps(result, allow_nan=False)

    def test_room_reading_is_kept_then_expires(self):
        self.care.save_settings({"room_valid_min": 30})
        self.care.set_room("24", 70)
        again = t.TubeCare(self.folder, clock=lambda: self.now)
        self.assertIn("condensation", ids(again.observe(reading(15))))
        self.now += 31 * 60
        self.assertNotIn("condensation", ids(again.observe(reading(15))))
        self.assertIn("condensation", ids(again.observe(reading(15), room=room() | {"unix": self.now, "humidity_pct": 90})))
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE((self.folder / "tubecare.json").stat().st_mode), 0o600)

    def test_polling_finds_a_stuck_reading_and_a_rise(self):
        self.care.save_settings({"flat_after_min": 5, "rise_limit_c": 2, "rise_window_min": 5})
        first = None
        for second in range(400):
            self.now = NOW + second
            if first is None and "water_unchanged" in ids(self.care.observe(reading(21), CUT)):
                first = second
        self.assertTrue(300 <= first <= 311, first)
        self.assertIn("water_rising", ids(self.care.observe(reading(23.1), CUT)))
        # One old reading repeated by the driver is not new evidence.
        self.assertEqual(self.care.observe(reading(21, 90), CUT)["level"], "unknown")

    def test_history_is_bounded_and_survives_a_clock_change(self):
        for i in range(2 * t.KEEP):
            self.now = NOW + 11 * i
            self.care.observe(reading(20))
        self.assertEqual(len(self.care.samples), t.KEEP)
        self.now = NOW - 5000
        self.care.observe(reading(20))
        self.assertEqual(len(self.care.samples), 1)

    def test_service(self):
        item = self.care.set_service("Clean the lens", None)
        self.assertEqual(self.care.observe(hours=100)["service"][0]["why"], "Interval not set.")
        self.care.set_service("Clean the lens", 20, item["id"])
        self.assertIn("Mark it done", self.care.observe(hours=100)["service"][0]["why"])
        self.care.service_done(item["id"], 100)
        self.assertEqual(self.care.observe(hours=119.5)["service"][0]["hours_left"], .5)
        due = self.care.observe(reading(20), hours=120)
        self.assertEqual(ids(due), {"service_" + item["id"]: "info"})
        self.assertIn("hours are not known", self.care.observe()["service"][0]["why"])
        reset = self.care.observe(hours=3)["service"][0]
        self.assertIn("lower than", reset["why"])
        self.assertEqual((reset["hours_left"], reset["due"]), (None, None))
        self.care.remove_service(item["id"])
        self.assertEqual(self.care.settings()["services"], [])
        for call in (lambda: self.care.service_done(item["id"], 5), lambda: self.care.set_service("", 5),
                     lambda: self.care.set_service("x", 0), lambda: self.care.remove_service("no")):
            with self.assertRaises(t.TubeCareError):
                call()

    def test_limits_must_make_sense_together(self):
        with self.assertRaises(t.TubeCareError):
            self.care.save_settings({"water_low_c": 26})
        self.care.save_settings({"water_low_c": 26, "water_high_c": 30})

    def test_damaged_file_is_kept(self):
        self.folder.mkdir()
        path = self.folder / "tubecare.json"
        for text in ("{broken", '{"schema":1}', '{"schema":1,"settings":{"x":1},"room":null,"services":[]}'):
            path.write_text(text)
            with self.assertRaises(ValueError):
                self.care.set_room(20, 50)
            self.assertEqual(path.read_text(), text)

    def test_state_from_the_live_interface_and_the_monitor(self):
        state = {"sensors": {"water_c": reading(46.0), "laser_hours": reading(12.5)}, "job": CUT,
                 "faults": [{"code": "Qx08_0", "text": "The water pump is not working."}]}
        self.assertEqual(ids(self.care.observe_state(state)), {"water_pump": "urgent", "water_too_hot": "urgent"})
        from laserbox.live_api import clean_state
        from laserbox.live_sensors import Monitor
        clean = clean_state(state)
        self.assertEqual(clean["sensors"]["laser_hours"]["value"], 12.5)
        self.assertEqual(self.care.observe_state(clean)["job_hours"], 12.5)
        quiet = self.care.observe_state(Monitor(SimpleNamespace(host="nowhere.invalid")).snapshot())
        self.assertEqual((quiet["level"], quiet["job_hours"]), ("unknown", None))
        self.assertEqual(self.care.observe_state(None)["level"], "unknown")

    def test_wording_never_promises_cooling(self):
        texts = []
        settings = {"room_valid_min": 60, "rise_limit_c": 1, "rise_window_min": 10, "flat_after_min": 5}
        for value in (2, 4.5, 20, 30, 50, 0):
            for samples in ((), series([value] * 8), series([value - 5, value - 1])):
                r = report(value, job=CUT, room=room(30, 95), settings=settings, samples=samples, alarms=list(t._ALARMS))
                for m in r["messages"]:
                    self.assertTrue(m["do"] and m["source"]["ref"])
                    texts += [m["title"], m["text"], m["do"]]
                texts.append(r["summary"])
        for text in texts:
            self.assertNotRegex(text.lower(), r"flow is|is flowing|cooling (is|works)|is safe|all good|confirmed")


if __name__ == "__main__":
    unittest.main()
