"""Dashboard controller, history and driver together, against a fake Laserbox."""
import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest

from unittest.mock import patch

from laserbox import live, live_motion
from laserbox.live_api import LiveAPI
from laserbox.live_control import Controller, History, KEEP_JOBS
from laserbox.live_sensors import Measurement
from tests.test_live import FRAME, SQUARE, Fake

JPEG = b"\xff\xd8photo\xff\xd9"
SENSORS = {"online": True, "fresh": True, "age": .1, "state": "P_IDLE", "lid": "closed", "lid_confirmed": True,
           "faults": [], "fault_details": [], "warnings": [],
           "sensors": {"state": {"value": "P_IDLE", "known": True, "stale": False, "age_s": .1},
                       "lid": {"value": "closed", "known": True, "stale": False, "age_s": 3.0},
                       "water_c": {"value": 22.0, "known": True, "stale": False, "age_s": .1}}}


class Monitor:
    def __init__(self): self.data = dict(SENSORS)
    def snapshot(self): return self.data
    def events(self, since=0): return []


class ControlTest(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        self.addCleanup(self.fake.http.server_close)
        self.addCleanup(self.fake.http.shutdown)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "jobs"
        machine = live.Machine("127.0.0.1", self.fake.http.server_port, source=None)
        self.monitor = Monitor()
        self.driver = live.Driver(machine, poll=.03, monitor=self.monitor)
        self.driver.gate.countdown = .2
        # A job can be idle before the history and final photo reach disk.
        # Track the real worker threads so teardown can join them before
        # TemporaryDirectory removes their files. Keep the fake server up.
        self.workers = []
        threads = patch.object(live, "threading", wraps=threading)
        threads.start().Thread.side_effect = self.track_thread
        self.addCleanup(threads.stop)
        self.addCleanup(self.finish_workers)
        self.photos = [JPEG]
        self.driver.history = self.history = History(self.folder, lambda: self.photos[0])
        self.controller = Controller(self.driver, self.history)
        self.api = LiveAPI(self.controller, "a" * 64, 0, notify=lambda *text: None)
        threading.Thread(target=self.api.serve_forever, args=(.01,), daemon=True).start()
        self.addCleanup(self.api.server_close)
        self.addCleanup(self.api.shutdown)

    def track_thread(self, *args, **kwargs):
        worker = threading.Thread(*args, **kwargs)
        self.workers.append(worker)
        return worker

    def finish_workers(self):
        if self.driver.busy:
            self.driver.stop()
        # A running job may append a photo worker while it finishes.
        for worker in self.workers:
            worker.join(timeout=6)
            self.assertFalse(worker.is_alive(), worker.name)

    def ask(self, method, path, body=None):
        link = http.client.HTTPConnection("127.0.0.1", self.api.server_port, timeout=5)
        data = json.dumps(body).encode() if isinstance(body, dict) else (body or "").encode()
        kind = "application/json" if isinstance(body, dict) else "text/plain"
        link.request(method, path, data if method == "POST" else None,
                     {"X-Laserbox-Live-Token": "a" * 64, "Content-Type": kind})
        reply = link.getresponse()
        data = reply.read()
        link.close()
        return reply.status, data if reply.getheader("Content-Type", "").startswith("image") else json.loads(data)

    def act(self, name, **more): return self.ask("POST", "/action", {"action": name, **more})

    def until(self, test, what=""):
        end = time.monotonic() + 4
        while not test():
            self.assertLess(time.monotonic(), end, what or self.driver.phase)
            time.sleep(.01)

    def actions(self): return [a for _, a in self.fake.log]

    def send(self, text=SQUARE):
        self.assertEqual(self.act("thickness", mm=3)[0], 200)
        status, reply = self.ask("POST", "/jobs?name=Box", text)
        self.assertEqual(status, 200, reply)
        self.until(lambda: self.driver.phase == "waiting")
        return reply["job"]

    def run_to_end(self):
        self.fake.state = "P_WORKING"
        self.until(lambda: self.driver.phase == "running")
        self.fake.state = "P_FINISH"
        self.until(lambda: not self.driver.busy)

    def test_whole_job_with_photos_outline_and_resend(self):
        job = self.send()
        status, state = self.ask("GET", "/state")
        self.assertEqual((status, state["job"]["id"], state["job"]["phase"], state["job"]["name"]),
                         (200, job, "waiting", "Box"))
        self.assertEqual((state["job"]["source"], state["job"]["kind"], state["job"]["peak_power_pct"],
                          state["job"]["peak_speed_mm_s"]), ("dashboard", "cut", 60, 15))
        self.assertEqual((state["machine"]["online"], state["thickness"]["mm"]), (True, 3))
        self.assertEqual(self.actions(), ["upload"])
        self.run_to_end()
        self.until(lambda: self.history.get(job)["after_unix"])
        found = self.ask("GET", "/jobs")[1]["jobs"][0]
        self.assertEqual((found["outcome"], found["phase"], found["can_resend"]), ("ended", None, True))
        self.assertGreater(found["duration_s"], 0)
        self.assertEqual(self.ask("GET", f"/jobs/{job}/photo?which=before"), (200, JPEG))
        self.assertTrue(self.ask("GET", f"/jobs/{job}/outline")[1]["segments"])
        self.assertIsNone(self.ask("GET", "/state")[1]["job"])
        self.fake.state = "P_IDLE"
        status, again = self.ask("POST", f"/jobs/{job}/resend")
        self.assertEqual(status, 200, again)
        self.assertNotEqual(again["job"], job)
        self.until(lambda: self.driver.phase == "waiting")
        self.assertEqual(self.actions(), ["upload", "upload"])      # neither was started
        self.assertEqual(self.fake.jobs[0], self.fake.jobs[1])
        codes = [e["code"] for e in self.ask("GET", "/events?since=0")[1]["events"]]
        for code in ("job_sending", "job_ready", "job_running", "job_finished"):
            self.assertIn(code, codes)

    def test_pause_and_stop(self):
        self.send()
        self.assertEqual(self.act("pause")[0], 409)
        self.fake.state = "P_WORKING"
        self.until(lambda: self.driver.phase == "running")
        self.assertEqual(self.act("pause")[0], 200)
        self.until(lambda: self.driver.phase == "paused")
        self.assertEqual(self.act("resume")[1]["code"], "button_required")
        self.assertEqual(self.act("stop")[0], 200)
        self.until(lambda: not self.driver.busy)
        self.assertEqual(self.driver.outcome[0], "stopped")
        self.assertNotIn("start", self.actions())

    def test_start_needs_arming_the_right_job_and_a_closed_lid(self):
        job = self.send()
        self.assertEqual(self.act("start", job=job)[1]["code"], "not_armed")
        self.assertEqual(self.act("arm_start")[0], 200)
        self.assertEqual(self.act("start", job="ZZZZ")[1]["code"], "not_waiting")
        for change in ({"lid": "open"}, {"lid_confirmed": False}, {"fresh": False}):
            self.monitor.data = {**SENSORS, **change}
            self.assertEqual(self.act("start", job=job)[1]["code"], "blocked", change)
        self.monitor.data = dict(SENSORS)
        self.assertNotIn("start", self.actions())
        self.assertEqual(self.act("start", job=job)[0], 200)
        self.until(lambda: self.driver.phase == "running")
        self.assertEqual(self.actions().count("start"), 1)

    def test_state_does_not_wait_for_a_slow_machine(self):
        with self.driver.lock:
            began = time.monotonic()
            self.assertEqual(self.ask("GET", "/state")[0], 200)
            self.assertLess(time.monotonic() - began, 1)

    def test_not_tried_yet_and_busy(self):
        for name in ("home", "measure"):
            self.assertEqual(self.act(name)[0], 501)
        self.assertEqual(self.act("jog", dx=5, dy=0)[0], 501)
        self.send()
        self.assertEqual(self.ask("POST", "/jobs?name=x", SQUARE)[1]["code"], "busy")
        self.assertEqual(self.act("thickness", mm=5)[1]["code"], "busy")
        self.assertEqual(self.act("retire")[1]["code"], "busy")
        self.assertEqual(self.actions(), ["upload"])

    def with_head(self):
        for name, value in (("SETTLE", .05), ("RETURN", .1), ("MARGIN", .1)):
            swap = patch.object(live_motion, name, value)
            swap.start()
            self.addCleanup(swap.stop)
        self.driver.motion = live_motion.Motion(self.driver.machine, busy=self.driver.head_busy)
        self.monitor.data = {**SENSORS, "sensors": dict(SENSORS["sensors"])}
        quit = threading.Event()
        follower = threading.Thread(target=live.follow, args=(self.driver, quit, .03), daemon=True)
        follower.start()
        self.addCleanup(follower.join, 3)
        self.addCleanup(quit.set)

    def test_head_moves_only_with_permission(self):
        self.with_head()
        self.assertLessEqual({"home", "jog", "measure"}, set(self.ask("GET", "/state")[1]["can"]))
        for ask in (lambda: self.act("home"), lambda: self.act("measure"), lambda: self.act("jog", dx=5, dy=0)):
            status, reply = ask()
            self.assertEqual((status, reply["code"]), (409, "blocked"))
            self.assertIn("$MOVE", reply["error"])
        self.assertEqual((self.fake.commands, self.fake.log), ([], []))
        self.driver.allow_moves("LightBurn")
        self.assertEqual(self.act("home")[0], 200)
        self.until(lambda: self.fake.commands == ["$H"])
        self.fake.head = "homing"
        time.sleep(.3)
        self.fake.head = "normal"
        self.until(lambda: self.driver.motion.position().known)
        self.assertEqual(self.act("jog", dx=5, dy=7)[0], 200)
        self.until(lambda: self.fake.commands[-1].startswith("G0X-5.000Y-7.000S0"))
        # The fake records the request before sending its HTTP response. The
        # driver publishes the new target only after it accepts that response.
        self.until(lambda: self.driver.motion.position().x == 5, "jog acknowledgement")
        self.assertEqual(self.controller.state()["head"], {"x": 5, "y": 7, "moving": True, "allowed": True})
        self.monitor.data["lid"] = "open"
        self.assertIn("lid is open", self.act("jog", dx=5, dy=0)[1]["error"])
        self.monitor.data["lid"] = "closed"
        self.act("stop")
        self.assertFalse(self.driver.permit.on())

    def test_measure_from_the_page(self):
        self.with_head()
        self.driver.allow_moves("LightBurn")
        self.until(lambda: not self.driver.motion.restless())
        with patch.object(live, "measure_thickness", lambda *a, **k: Measurement(None, "The lid is open.")):
            self.assertEqual(self.act("measure")[0], 200)
            self.until(lambda: any("Not measured" in e["text"] for e in self.driver.heard_events))
        self.assertIsNone(self.driver.thickness)

    def test_page_permission_ends_with_the_page(self):
        self.with_head()
        self.assertIn("allowed", self.controller.action("allow_move", {}))
        self.controller.attending()
        self.assertTrue(self.driver.permit.on())
        self.driver.permit.clock = lambda: time.monotonic() + 6
        self.assertFalse(self.driver.permit.on())

    def test_exhaust_and_last_thickness(self):
        self.assertEqual(self.ask("GET", "/state")[1]["exhaust"]["state"], "idle")
        self.assertEqual(self.controller.state()["cooling"]["state"], "unknown")
        self.assertIsNone(self.ask("GET", "/state")[1]["thickness"]["last_mm"])
        self.send()
        self.fake.state = "P_WORKING"
        self.until(lambda: self.driver.phase == "running")
        self.assertEqual(self.ask("GET", "/state")[1]["exhaust"]["state"], "checking")
        self.driver.record["started_unix"] -= 600
        self.assertEqual(self.ask("GET", "/state")[1]["exhaust"]["state"], "no_problem")
        self.driver.paused_s = 590                          # a pause does not count
        self.assertEqual(self.ask("GET", "/state")[1]["exhaust"]["state"], "checking")
        self.fake.state = "P_FINISH"
        self.until(lambda: not self.driver.busy)
        self.driver.thickness = None                        # as after a restart
        self.assertEqual(self.ask("GET", "/state")[1]["thickness"]["last_mm"], 3)
        with self.assertRaisesRegex(live.JobError, "Last time it was 3 mm"):
            self.driver.submit(SQUARE)

    def test_retire_takes_no_more_jobs(self):
        self.act("thickness", mm=3)
        self.assertEqual(self.act("retire")[0], 200)
        self.assertEqual(self.ask("POST", "/jobs?name=x", SQUARE)[0], 409)
        self.assertEqual(self.fake.log, [])

    def test_unattended_dashboard_job_is_cancelled(self):
        self.addCleanup(setattr, live, "WAITING", live.WAITING)
        live.WAITING = .2
        self.send()
        self.until(lambda: not self.driver.busy)
        self.assertIn("stop", self.actions())
        self.assertNotIn("start", self.actions())

    def test_photo_or_disk_failure_never_stops_a_job(self):
        self.photos[0] = None
        self.history._write = lambda *args: (_ for _ in ()).throw(OSError("disk full"))
        job = self.send()
        self.run_to_end()
        self.assertEqual(self.driver.outcome[0], "ended")
        self.assertFalse(self.history.get(job)["can_resend"])

    def test_stop_during_the_first_photo_sends_nothing(self):
        self.act("thickness", mm=3)
        inside, go = threading.Event(), threading.Event()
        def slow():
            inside.set()
            go.wait(3)
        self.history.photo = slow
        self.ask("POST", "/jobs?name=x", SQUARE)
        inside.wait(3)
        self.act("stop")
        go.set()
        self.until(lambda: not self.driver.busy)
        self.assertEqual((self.fake.log, self.driver.outcome[0]), ([], "cancelled"))

    def test_history_is_private_limited_and_survives_a_restart(self):
        keep = self.folder / "NOTE"
        keep.mkdir()
        (keep / "mine.txt").write_text("x")
        for n in range(KEEP_JOBS + 3):
            self.history.add({"id": f"A{n:03}", "sent_unix": float(n), "outcome": "ended"}, "G0")
        again = History(self.folder)
        self.assertEqual(len(again.listing()), KEEP_JOBS)
        self.assertEqual(again.listing()[0]["id"], f"A{KEEP_JOBS + 2:03}")
        self.assertTrue((keep / "mine.txt").exists())
        self.assertIsNone(again.read("../jobs", "job.json"))
        if os.name != "nt":
            self.assertEqual(os.stat(self.folder).st_mode & 0o777, 0o700)
        if os.name != "nt":
            self.assertEqual(os.stat(self.folder / "A010" / "program.nc").st_mode & 0o777, 0o600)

    def test_frame_is_recorded_as_an_outline(self):
        self.send(FRAME)
        self.assertEqual(self.ask("GET", "/state")[1]["job"]["kind"], "outline")
        self.assertIsNone(self.driver.record["before_unix"])


if __name__ == "__main__":
    unittest.main()
