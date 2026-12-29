"""The live driver's JSON interface and the dashboard's relay, against a fake controller."""
import copy
import http.client
import http.server
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from laserbox import live_api
from laserbox.connect import server as connect
from laserbox.connect.device import Offline
from laserbox.connect.receiver import PreviewStore
from laserbox.connect.server import Workspace, materials
from laserbox.live_api import LiveAPI, LiveClient, LiveDown, Refused, Settings, Unsupported
from laserbox.live_job import convert
from tests.dashboard_fixture import FixtureDevice

SQUARE = "G21 G90\nM4\nG0 X40 Y30\nG1 X100 S600 F900\nY70\nX40\nY30\nM5\nM2\n"
JOB = {"id": "ABCD", "name": "Box", "source": "lightburn", "phase": "waiting", "stopping": False,
       "bounds": (40, 30, 100, 70), "thickness_mm": 3.0, "before_unix": 5.0}
GOOD = {
    "machine": {"online": True, "state": "P_ONLINE_READY_WORK", "age_s": .3}, "job": JOB,
    "sensors": {"lid": {"value": "closed", "age_s": .2}, "water_c": {"value": 21.5, "age_s": .3}},
    "attended_start": {"available": True, "armed": True, "expires_in_s": 60}, "can": ["thickness", "jog", "fly"]}


class Fake:
    def __init__(self):
        self.now = copy.deepcopy(GOOD)
        self.calls, self.log = [], []
        self.fail = None

    def state(self):
        return self.now

    def events(self, since):
        return {"events": [e for e in self.log if e["id"] > since], "missed": False}

    def say(self, code, level="info"):
        self.log.append({"id": len(self.log) + 1, "unix": 1.0, "level": level, "code": code, "text": code})

    def action(self, name, params):
        if self.fail:
            raise self.fail
        self.calls.append((name, params))
        return name + " sent."


class Full(Fake):
    jpeg = b"\xff\xd8raw\xff\xd9"

    def jobs(self):
        return [{**JOB, "phase": None, "outcome": "ended", "secret": "x"}, {"id": "../etc"}, "junk"]

    def outline(self, job_id):
        return convert(SQUARE, 3).outline() if job_id == "ABCD" else None

    def photo(self, job_id, which):
        return self.jpeg if which == "before" else None

    def submit(self, name, text):
        if "G1" not in text:
            raise ValueError("The job has no movement.")
        self.calls.append(("submit", name, text))
        return "NEW1"

    def resend(self, job_id):
        self.calls.append(("resend", job_id))
        return "NEW2" if job_id == "ABCD" else None


class Case(unittest.TestCase):
    TOKEN = "a" * 64

    def serve(self, controller, **options):
        self.controller = controller
        api = LiveAPI(controller, self.TOKEN, 0, notify=lambda *text: self.fail("unexpected"), **options)
        threading.Thread(target=api.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(api.server_close)
        self.addCleanup(api.shutdown)
        return api

    def ask(self, api, path, body=None, *, method=None, **headers):
        """Return (status, decoded reply, headers). Header names use underscores."""
        link = http.client.HTTPConnection("127.0.0.1", api.server_port, timeout=5)
        self.addCleanup(link.close)
        given = {"X-Laserbox-Live-Token": self.TOKEN}
        given.update({k.replace("_", "-"): v for k, v in headers.items()})
        if isinstance(body, dict):
            body = json.dumps(body)
        link.request(method or ("GET" if body is None else "POST"), path, body,
                     {k: v for k, v in given.items() if v is not None})
        reply = link.getresponse()
        data = reply.read()
        return reply.status, (json.loads(data) if reply.headers.get_content_type() == "application/json"
                              else data), reply.headers


class ProtectionTests(Case):
    def test_other_pages_hosts_and_missing_tokens_are_refused(self):
        api = self.serve(Full())
        here = f"http://127.0.0.1:{api.server_port}"
        bad = [dict(Host="laser.example"), dict(Host=f"localhost:{api.server_port}"), dict(Origin="https://example.com"),
               dict(Origin="null"), dict(Origin="http://127.0.0.1:20004"), dict(Sec_Fetch_Site="cross-site"),
               dict(Sec_Fetch_Site="same-site"), dict(X_Laserbox_Live_Token=None), dict(X_Laserbox_Live_Token=""),
               dict(X_Laserbox_Live_Token="b" * 64), dict(X_Laserbox_Live_Token="\u00e9")]
        for headers in bad:
            for path, body in (("/state", None), ("/jobs", None), ("/jobs/ABCD/photo?which=before", None),
                               ("/action", {"action": "stop"}), ("/jobs?name=a", SQUARE), ("/settings", {"notifications": False})):
                status, data, reply = self.ask(api, path, body, **headers)
                self.assertEqual((status, data["code"]), (403, "forbidden"), (headers, path))
                self.assertFalse([k for k in reply if k.lower().startswith("access-control")])
        self.assertEqual(self.controller.calls, [])
        self.assertEqual(self.ask(api, "/state", Origin=here, Sec_Fetch_Site="same-origin")[0], 200)
        status, _, reply = self.ask(api, "/action", method="OPTIONS")
        self.assertEqual(status, 501)
        self.assertNotIn("Access-Control-Allow-Origin", reply)

    def test_health_is_open_but_says_nothing_private(self):
        api = self.serve(Fake(), version="release-1")
        self.assertEqual(self.ask(api, "/health", X_Laserbox_Live_Token=None)[1],
                         {"app": "Laserbox Live", "api": 1, "version": "release-1"})
        self.assertEqual(self.ask(api, "/health", Host="laser.example")[0], 403)
        self.assertEqual(api.server_address[0], "127.0.0.1")

    def test_token_is_private_stable_and_checked(self):
        with TemporaryDirectory() as folder:
            private = Path(folder) / "private"
            self.assertIsNone(live_api.load_token(private))
            token = live_api.load_token(private, create=True)
            self.assertRegex(token, "^[0-9a-f]{64}$")
            self.assertEqual(live_api.load_token(private, create=True), token)
            path = private / "live-token"
            self.assertEqual({item.name for item in private.iterdir()}, {"live-token", ".live-token.lock"})
            self.assertEqual((private / ".live-token.lock").read_bytes(), b"")
            if os.name != "nt":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                path.chmod(0o644)
                with self.assertRaises(ValueError):
                    live_api.load_token(private)
                path.unlink()
                os.symlink(os.devnull, path)
                with self.assertRaises(ValueError):
                    live_api.load_token(private, create=True)

    def test_bodies_are_bounded(self):
        api = self.serve(Full())
        self.assertEqual(self.ask(api, "/action", "x" * 1025)[1]["code"], "too_large")
        self.assertEqual(self.ask(api, "/jobs", b"", Content_Length=str(17 * 1024 * 1024))[1]["code"], "too_large")
        self.assertEqual(self.ask(api, "/action", b"", Transfer_Encoding="chunked")[0], 400)
        self.assertEqual(self.ask(api, "/jobs/ABCD/resend", "x")[1]["code"], "too_large")


class StateTests(Case):
    def test_unknown_values_are_null_and_never_permission(self):
        api = self.serve(Fake())
        nan = float("nan")
        for broken in ({}, None, "junk", {"machine": 5, "job": "x", "sensors": [], "faults": 3, "can": "jog",
                                          "attended_start": {"available": 1, "armed": "yes"}, "thickness": {"mm": nan}}):
            self.controller.now = broken
            status, data, _ = self.ask(api, "/state")
            self.assertEqual(status, 200)
            self.assertEqual(data["machine"], {"online": None, "state": None, "message": None, "age_s": None})
            self.assertEqual((data["job"], data["sensors"], data["faults"], data["thickness"]["mm"]), (None, {}, [], None))
            self.assertEqual((data["attended_start"]["available"], data["attended_start"]["armed"]), (False, False))
            self.assertEqual(data["can"], ["pause", "stop"])

    def test_exhaust_and_last_thickness_are_never_better_than_reported(self):
        api = self.serve(Fake())
        unknown = {"state": "unknown", "text": "Exhaust unknown."}
        good = {"state": "low", "text": "Airflow is low."}
        for given, shown in ((good, good), ({**good, "extra": 1}, good), ({**good, "text": "x" * 900}, {**good, "text": "x" * 300}),
                             (None, unknown), ("no_problem", unknown), ({"state": "no_problem"}, unknown),
                             ({"state": "ok", "text": "OK"}, unknown), ({"state": ["low"], "text": "a"}, unknown),
                             ({"state": "no_problem", "text": 5}, unknown)):
            self.controller.now = {"exhaust": given, "cooling": given, "thickness": {"mm": None, "last_mm": 3}}
            data = self.ask(api, "/state")[1]
            self.assertEqual(data["exhaust"], shown)
            self.assertEqual(data["cooling"], {"state": "unknown", "text": "Water pump unknown."})     # none is a cooling state
            self.assertEqual((data["thickness"]["mm"], data["thickness"]["last_mm"]), (None, 3))

    def test_cooling_is_passed_on(self):
        api = self.serve(Fake())
        for state in ("failed", "problem", "running", "off"):
            self.controller.now = {"cooling": {"state": state, "text": "Water pump on.", "c": 21}}
            self.assertEqual(self.ask(api, "/state")[1]["cooling"], {"state": state, "text": "Water pump on."})

    def test_head_air_and_unknown_end(self):
        api = self.serve(Fake())
        nothing = {"x": None, "y": None, "moving": None, "allowed": False}
        for given, shown in ((None, nothing), ({"x": "1", "y": 900, "moving": 1, "allowed": 1}, nothing),
                             ({"x": 1, "y": 2.5, "moving": True, "allowed": True, "more": 1},
                              {"x": 1, "y": 2.5, "moving": True, "allowed": True})):
            self.controller.now = {"head": given, "last_job": {"id": "ABCD", "air": "off", "outcome": "unknown"}}
            data = self.ask(api, "/state")[1]
            self.assertEqual(data["head"], shown)
            self.assertEqual((data["last_job"]["air"], data["last_job"]["outcome"]), ("off", "unknown"))

    def test_projection_drops_extras_and_marks_age(self):
        api = self.serve(Full())
        self.controller.now["job"]["private_path"] = "/Users/user"
        self.controller.now["sensors"].update(
            old={"value": "open", "age_s": None}, warm_c={"value": float("inf"), "age_s": 1}, Bad={"value": 1})
        data = self.ask(api, "/state")[1]
        self.assertNotIn("private_path", data["job"])
        self.assertEqual(data["job"]["bounds"], [40, 30, 100, 70])
        self.assertIsNone(data["job"]["progress_pct"])
        self.assertFalse(data["sensors"]["lid"]["stale"])
        self.assertTrue(data["sensors"]["old"]["stale"])
        self.assertIsNone(data["sensors"]["warm_c"]["value"])
        self.assertNotIn("Bad", data["sensors"])
        self.assertEqual(data["can"], ["pause", "stop", "thickness", "jog", "jobs", "outline", "photo", "submit", "resend"])

    def test_events_page_and_restart(self):
        api = self.serve(Fake())
        for _ in range(250):
            self.controller.say("job_running")
        first = self.ask(api, "/events?since=0")[1]
        self.assertEqual((len(first["events"]), first["next"]), (200, 200))
        self.assertEqual(self.ask(api, "/events?since=200")[1]["next"], 250)
        self.assertEqual(self.ask(api, "/events?since=250")[1], {**first, "events": [], "next": 250})
        self.assertEqual(self.ask(api, "/events?since=-1")[0], 400)
        self.assertNotEqual(self.ask(self.serve(Fake()), "/events")[1]["instance"], first["instance"])

    def test_heartbeat_only_when_asked(self):
        api = self.serve(Fake())
        beats = []
        self.controller.attending = lambda: beats.append(1)
        self.ask(api, "/state")
        self.assertEqual(beats, [])
        self.ask(api, "/state?attending=1")
        self.assertEqual(beats, [1])

    def test_internal_errors_are_logged_once_without_details(self):
        log = []
        api = self.serve(Fake(), log=log.append)
        self.controller.state = lambda: 1 / 0
        for _ in range(3):
            status, data, _ = self.ask(api, "/state")
            self.assertEqual((status, data["code"]), (500, "internal"))
            self.assertNotIn("division", data["error"])
        self.assertEqual(len(log), 1)


class ActionTests(Case):
    def test_exact_requests_reach_the_controller(self):
        api = self.serve(Fake())
        for body, call in (({"action": "pause"}, ("pause", {})), ({"action": "stop"}, ("stop", {})),
                           ({"action": "thickness", "mm": 3}, ("thickness", {"mm": 3, "source": "set"})),
                           ({"action": "jog", "dx": -5, "dy": 0}, ("jog", {"dx": -5, "dy": 0})),
                           ({"action": "arm_start"}, ("arm_start", {})), ({"action": "allow_move"}, ("allow_move", {})),
                           ({"action": "end_move"}, ("end_move", {})), ({"action": "retire"}, ("retire", {}))):
            status, data, _ = self.ask(api, "/action", body)
            self.assertEqual((status, data["accepted"], self.controller.calls.pop()), (200, True, call))

    def test_malformed_requests_never_reach_it(self):
        api = self.serve(Fake())
        for body in ({}, [], {"action": "fire"}, {"action": "pause", "force": True}, {"action": "start"},
                     {"action": "start", "job": "ABCD", "ignore_lid": True}, {"action": "start", "job": 5},
                     {"action": "thickness", "mm": 21}, {"action": "thickness", "mm": True},
                     {"action": "thickness", "mm": "3"}, {"action": "thickness"}, {"action": "jog", "dx": 0, "dy": 0},
                     {"action": "jog", "dx": 500, "dy": 0}, {"action": ["stop"]}, {"action": "allow_move", "minutes": 99}):
            self.assertEqual(self.ask(api, "/action", json.dumps(body))[0], 400, body)
        self.assertEqual(self.ask(api, "/action", "{")[0], 400)
        self.assertEqual(self.ask(api, "/action", '{"action":"thickness","mm":NaN}')[0], 400)
        self.assertEqual(self.controller.calls, [])

    def test_resume_always_belongs_to_the_button(self):
        api = self.serve(Fake())
        status, data, _ = self.ask(api, "/action", {"action": "resume"})
        self.assertEqual((status, data["code"]), (409, "button_required"))
        self.assertEqual(self.controller.calls, [])

    def test_stop_does_not_depend_on_the_state(self):
        api = self.serve(Fake())
        self.controller.state = lambda: 1 / 0
        self.assertEqual(self.ask(api, "/action", {"action": "stop"})[0], 200)
        self.assertEqual(self.controller.calls, [("stop", {})])

    def test_refusals_and_failures_have_codes(self):
        api = self.serve(Fake())
        for error, status, code in ((Refused("No job.", "busy"), 409, "busy"), (ValueError("No."), 409, "refused"),
                                    (Offline("Unplugged."), 503, "offline"), (Unsupported(), 501, "unsupported"),
                                    (KeyError("x"), 500, "internal")):
            self.controller.fail = error
            reply = self.ask(api, "/action", {"action": "stop"})
            self.assertEqual((reply[0], reply[1]["code"]), (status, code))
        self.assertEqual(self.ask(api, "/action", {"action": "home"})[1]["code"], "unsupported")
        self.assertEqual(self.ask(api, "/jobs")[1]["code"], "unsupported")


class StartTests(Case):
    def test_start_needs_every_condition(self):
        api = self.serve(Fake())
        start = {"action": "start", "job": "ABCD"}
        self.assertEqual(self.ask(api, "/action", start)[0], 200)
        self.assertEqual(self.controller.calls, [("start", {"job": "ABCD"})])
        gate, job = GOOD["attended_start"], GOOD["job"]
        lid = lambda **reading: {"sensors": {"lid": reading}}
        for change in ({"attended_start": None}, {"attended_start": {}}, {"attended_start": {**gate, "available": False}},
                       {"attended_start": {**gate, "available": None}}, {"attended_start": {**gate, "armed": False}},
                       {"attended_start": {**gate, "armed": 1}}, {"attended_start": {**gate, "blocked_reason": "Lid."}},
                       {"attended_start": {**gate, "countdown_s": 3}}, {"attended_start": {**gate, "countdown_s": 0}},
                       {"job": None}, {"job": {**job, "id": "WXYZ"}}, {"job": {**job, "stopping": True}},
                       *({"job": {**job, "phase": p}} for p in ("sending", "preparing", "running", "paused", None)),
                       {"machine": {"online": False}}, {"machine": {}}, {"faults": [{"text": "Fire"}]}, {"sensors": {}},
                       lid(value="open", age_s=.1), lid(value=None, age_s=.1), lid(value="closed"),
                       lid(value="closed", age_s=.1, stale=True), lid(value="closed", age_s=.1, stale=None)):
            self.controller.now = {**copy.deepcopy(GOOD), **change}
            status, data, _ = self.ask(api, "/action", start)
            self.assertEqual(status, 409, change)
            self.assertIn(data["code"], ("not_armed", "not_waiting", "blocked"))
        self.assertEqual(len(self.controller.calls), 1)

    def test_uploading_never_starts(self):
        api = self.serve(Full())
        for path, body in (("/jobs?name=Box", SQUARE), ("/jobs/ABCD/resend", "")):
            status, data, _ = self.ask(api, path, body)
            self.assertEqual(status, 200)
            self.assertIn("press the button on the Laserbox", data["message"])
        self.assertEqual([c[0] for c in self.controller.calls], ["submit", "resend"])


class JobTests(Case):
    def test_list_outline_and_photo(self):
        api = self.serve(Full())
        jobs = self.ask(api, "/jobs")[1]["jobs"]
        self.assertEqual([j["id"] for j in jobs], ["ABCD"])
        self.assertNotIn("secret", jobs[0])
        found = self.ask(api, "/jobs/ABCD/outline")[1]
        self.assertEqual(found["bounds"], [40, 30, 100, 70])
        self.assertEqual(found["segments"][0], [40, 30, 100, 30])
        self.assertTrue(found["fires"])
        self.assertEqual(self.ask(api, "/jobs/ABCD/photo?which=before")[1], Full.jpeg)
        for path, status in (("/jobs/ABCD/photo?which=after", 404), ("/jobs/ABCD/photo?which=../x", 400),
                             ("/jobs/ABCD/photo", 400), ("/jobs/ZZZZ/outline", 404), ("/jobs/..%2Fx/outline", 404)):
            self.assertEqual(self.ask(api, path)[0], status, path)

    def test_submit_checks_and_refusals(self):
        api = self.serve(Full())
        self.assertEqual(self.ask(api, "/jobs?name=Caf%C3%A9.nc", SQUARE)[1]["job"], "NEW1")
        self.assertEqual(self.controller.calls[-1][1], "Caf\u00e9.nc")
        self.assertEqual(self.ask(api, "/jobs", "M2")[1], {"error": "The job has no movement.", "code": "refused"})
        self.assertEqual(self.ask(api, "/jobs", b"\xff\xfe")[0], 400)
        self.assertEqual(self.ask(api, "/jobs/ZZZZ/resend", "")[0], 404)

    def test_outline_of_dark_huge_and_broken_jobs(self):
        dark = live_api.clean_outline(convert("G90\nG0X1Y1\nG1X9F600\nM2", 3).outline(), "A")
        self.assertEqual((dark["fires"], dark["segments"][-1]), (False, [1, 1, 9, 1]))
        line = [[i % 400, i // 400] for i in range(live_api.MAX_SEGMENTS + 100)]
        found = live_api.clean_outline({"powered": [line]}, "A")
        self.assertEqual((len(found["segments"]), found["truncated"]), (live_api.MAX_SEGMENTS, True))
        odd = live_api.clean_outline({"powered": [[[1, 1], [float("nan"), 2], [3, 3], [4, 4], [5]]]}, "A")
        self.assertEqual(odd["segments"], [[3, 3, 4, 4]])
        self.assertEqual(live_api.clean_outline({}, "A")["bounds"], None)

    def test_the_sensor_monitor_fits_the_contract(self):
        from laserbox.live_sensors import SENSORS, Monitor
        found = live_api.clean_state({"sensors": Monitor(SimpleNamespace(host="127.0.0.1")).snapshot()["sensors"]})["sensors"]
        self.assertEqual(set(found), set(SENSORS))
        self.assertIsNone(found["lid"]["value"])


class SettingsAndWatcherTests(Case):
    def test_settings_persist_and_reject_nonsense(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "live-settings.json"
            api = self.serve(Fake(), settings=Settings(path))
            self.assertEqual(self.ask(api, "/settings")[1], live_api.SETTINGS)
            self.assertIsNone(live_api.SETTINGS["service_every_h"], "No interval may be suggested")
            self.assertEqual(self.ask(api, "/settings", {"service_every_h": 40, "service_label": "Lens"})[0], 200)
            for bad in ({}, {"notifications": 1}, {"service_every_h": 0}, {"service_label": "a\nb"}, {"x": 1}, []):
                self.assertEqual(self.ask(api, "/settings", json.dumps(bad))[0], 400, bad)
            self.assertEqual(Settings(path).values["service_every_h"], 40)
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            path.write_text("[broken")
            self.assertEqual(Settings(path).values, live_api.SETTINGS)

    def test_notifications_and_their_switch(self):
        api = self.serve(Fake())
        shown = []
        watcher = live_api.Watcher(api, lambda title, text: shown.append(title), clock=lambda: 0)
        self.controller.say("fault")
        watcher.tick()
        self.assertEqual(shown, [], "Old events stay silent after a restart")
        for code in ("job_ready", "job_running", "job_paused_lid", "job_finished", "stop_unconfirmed", None):
            self.controller.say(code)
        watcher.tick()
        self.assertEqual(shown, [live_api.NOTICES[c][0] for c in
                                 ("job_ready", "job_paused_lid", "job_finished", "stop_unconfirmed")])
        api.settings.update({"notifications": False})
        self.controller.say("fault")
        watcher.tick()
        self.assertEqual(len(shown), 4)

    def test_notification_text_is_never_script(self):
        with patch.object(live_api.sys, "platform", "darwin"), patch.object(live_api.subprocess, "run") as run:
            live_api.notify('a" & quit', "text")
        command = run.call_args[0][0]
        self.assertEqual(command[-2:], ['a" & quit', "text"])
        self.assertFalse([part for part in command[:-2] if "quit" in part])

    def test_trend_keeps_only_fresh_readings(self):
        api = self.serve(Fake())
        clock = [0]
        watcher = api.watcher = live_api.Watcher(api, lambda *text: None, clock=lambda: clock[0])
        water = self.controller.now["sensors"]["water_c"]
        for step, change in enumerate(({}, {"stale": True}, {"stale": False, "value": None}, {"value": 22, "age_s": 500},
                                       {"value": 23, "age_s": 1})):
            clock[0] = 60 * step
            water.update(change)
            watcher.tick()
        self.assertEqual(self.ask(api, "/trend")[1]["water"], [[0, 21.5], [240, 23]])


class RelayTests(Case):
    """The browser's side: 20004 with its own session, never the live token."""

    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.private = self.folder / "private"

    def dashboard(self, port, **options):
        client = LiveClient(self.private, port)
        app = Workspace(FixtureDevice(), None, PreviewStore(), "camera", 0, live=client, **options)
        threading.Thread(target=app.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(app.server_close)
        self.addCleanup(app.shutdown)
        self.session = {"X_Laserbox_Session": app.session}
        return app

    def pair(self, controller):
        self.TOKEN = live_api.load_token(self.private, create=True)
        return self.dashboard(self.serve(controller).server_port)

    def test_dashboard_works_without_the_driver(self):
        app = self.dashboard(1)
        for _ in range(2):
            status, data, _ = self.ask(app, "/api/live/state")
            self.assertEqual((status, data["running"]), (200, False))
            live_api.load_token(self.private, create=True)
        self.assertRegex(data["message"], "^The live driver (is not running|did not answer)")
        self.assertEqual(self.ask(app, "/api/live/jobs")[0], 503)
        status, data, _ = self.ask(app, "/api/live/action", {"action": "stop"}, **self.session)
        self.assertEqual((status, data["code"]), (503, "unconfirmed"))
        self.assertIn("open the lid", data["error"])
        self.assertEqual(self.ask(app, "/api/status")[0], 200)
        for path in ("/", "/live.js", "/live.css", "/bed.js", "/shop.js"):
            self.assertEqual(self.ask(app, path)[0], 200)

    def test_relay_keeps_the_token_and_the_dashboard_checks(self):
        app = self.pair(Full())
        for path in ("/api/live/state", "/api/session", "/", "/live.js", "/api/live/settings"):
            self.assertNotIn(self.TOKEN, str(self.ask(app, path)[1]))
        self.assertTrue(self.ask(app, "/api/live/state?attending=1")[1]["running"])
        stop = {"action": "stop"}
        self.assertEqual(self.ask(app, "/api/live/action", stop)[0], 403)
        self.assertEqual(self.ask(app, "/api/live/action", stop, Origin="https://example.com", **self.session)[0], 403)
        self.assertEqual(self.ask(app, "/api/live/state", Host="example.com")[0], 403)
        self.assertEqual(self.controller.calls, [])
        self.assertEqual(self.ask(app, "/api/live/action", stop, **self.session)[1]["message"], "stop sent.")

    def test_relay_allows_only_known_requests(self):
        app = self.pair(Full())
        self.assertEqual(self.ask(app, "/api/live/action", {"action": "retire"}, **self.session)[0], 400)
        for path in ("/api/live/health", "/api/live/../state", "/api/live/jobs/ABCD", "/api/live/jobs?x=1",
                     "/api/live/jobs/ABCD/outline?x=1"):
            self.assertEqual(self.ask(app, path)[0], 404, path)
        self.assertEqual(self.ask(app, "/api/live/state?since=1")[0], 400)
        self.assertEqual(self.ask(app, "/api/live/trend", "", **self.session)[0], 404)
        self.assertEqual(self.controller.calls, [])
        self.assertEqual(self.ask(app, "/api/live/jobs?name=Box", SQUARE, **self.session)[1]["job"], "NEW1")
        self.assertEqual(self.ask(app, "/api/live/jobs/ABCD/resend", "", **self.session)[1]["job"], "NEW2")
        self.assertEqual(self.ask(app, "/api/live/action", {"action": "resume"}, **self.session)[1]["code"], "button_required")

    def test_photo_is_corrected_to_the_bed_view(self):
        from io import BytesIO
        from PIL import Image
        controller = Full()
        controller.jpeg = FixtureDevice().image()
        app = self.pair(controller)
        status, data, reply = self.ask(app, "/api/live/jobs/ABCD/photo?which=before&height=30")
        self.assertEqual((status, reply["Content-Type"]), (200, "image/jpeg"))
        with Image.open(BytesIO(data)) as picture:
            self.assertEqual(picture.size, (1960, 1160))
        self.assertEqual(self.ask(app, "/api/live/jobs/ABCD/photo?which=after&height=30")[0], 404)
        self.assertEqual(self.ask(app, "/api/live/jobs/ABCD/photo?which=before&height=999")[0], 400)

    def test_client_rejects_garbage(self):
        class Junk(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"[1]")

            def log_message(self, *args):
                pass
        live_api.load_token(self.private, create=True)
        server = http.server.HTTPServer(("127.0.0.1", 0), Junk)
        threading.Thread(target=server.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with self.assertRaises(LiveDown):
            LiveClient(self.private, server.server_port).json("GET", "/state")


class MaterialTests(unittest.TestCase):
    def test_presets_are_grouped_and_implausible_rows_left_out(self):
        row = dict(material="Birch", thickness_mm=3, operation="cut", power_percent=50, speed_mm_s=9, passes=1)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "m.json"
            rows = [row, {**row, "operation": "engrave"}, {**row, "speed_mm_s": 0}, {**row, "power_percent": 101},
                    {**row, "passes": None}, {**row, "operation": "melt"}, {**row, "thickness_mm": "3"}]
            path.write_text(json.dumps({"presets": rows, "note": "Test first."}))
            found = materials(path)
            self.assertEqual([len(m["settings"]) for m in found["materials"]], [2])
            self.assertEqual(found["note"], "Test first.")
            path.write_text('{"presets": 5}')
            self.assertEqual(materials(path)["materials"], [])
            self.assertEqual(materials(Path(folder) / "none")["materials"], [])
        if connect.MATERIALS.is_file():
            self.assertTrue(materials()["materials"], "The shipped presets must be readable")


class ShopTests(Case):
    def test_shop_pages_and_routes_plug_in(self):
        app = Workspace(FixtureDevice(), None, PreviewStore(), "camera", 0)
        threading.Thread(target=app.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(app.server_close)
        self.addCleanup(app.shutdown)
        key = {"X_Laserbox_Session": app.session}

        def work(found, params):
            if "bad" in params:
                raise ValueError("Enter a size.")
            return ("image/jpeg", found.bed_photo(3)) if params else {"ok": True}
        with patch.object(connect, "shop_routes", lambda: {"demo/run": work}):
            self.assertEqual(self.ask(app, "/api/shop/demo/run", {}, **key)[1], {"ok": True})
            self.assertTrue(self.ask(app, "/api/shop/demo/run", {"p": 1}, **key)[1].startswith(b"\xff\xd8"))
            self.assertEqual(self.ask(app, "/api/shop/demo/run", {"bad": 1}, **key)[1]["error"], "Enter a size.")
            self.assertEqual(self.ask(app, "/api/shop/demo/run", {})[0], 403)
        self.assertEqual(self.ask(app, "/api/shop/none", {}, **key)[0], 404)
        self.assertIsInstance(self.ask(app, "/api/shop")[1]["scripts"], list)


if __name__ == "__main__":
    unittest.main()
