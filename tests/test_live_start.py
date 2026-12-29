"""Attended start against a fake Laserbox on loopback. No machine is contacted."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import inspect
import json
import threading
import time
import unittest
from urllib.parse import parse_qs, urlsplit

import laserbox.live_start as live_start
from laserbox.live import Driver, Machine
from laserbox.live_start import AttendedStart, StartRefused, new_job_id, safety_problem

GOOD = {"fresh": True, "age": .2, "lid": "closed", "lid_confirmed": True, "faults": []}
JOB = "G21 G90 G94\nM4\nG0 X10Y20\nG1 X30Y20S0F6000\nM5\nM2\n"


class Fake:
    """Start, stop and the reply behave as in analysis/live/check_start_paths.py."""

    def __init__(self):
        self.state, self.log = "P_ONLINE_READY_WORK", []
        self.on_start = "P_WORKING"
        self.lose_start = self.offline = False
        self.status_delay = 0
        self.hold_start = threading.Event()
        self.hold_start.set()
        self.start_seen = threading.Event()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass

            def reply(self, obj):
                data = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if fake.offline:
                    return self.connection.close()
                if self.path.startswith("/system"):
                    return self.reply({"machine_type": "MLP123", "sub_version": "V_low_ST407", "version": {}})
                time.sleep(fake.status_delay)
                self.reply({"STATUS": fake.state, "WATER_TEMP": "20", "CPU_TEMP": "30"})

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                action = parse_qs(urlsplit(self.path).query).get("action", [""])[0]
                fake.log.append(action)
                if action == "upload":
                    fake.state = "P_ONLINE_READY_WORK"
                elif action == "stop":
                    fake.state = "P_FINISH"
                elif action == "start":
                    fake.start_seen.set()
                    fake.hold_start.wait(5)
                    if fake.on_start:
                        fake.state = fake.on_start      # even after a stop
                    if fake.lose_start:
                        return self.connection.close()
                self.reply({"result": "ok"})

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        threading.Thread(target=self.http.serve_forever, args=(.02,), daemon=True).start()

    def close(self):
        self.hold_start.set()
        self.http.shutdown()
        self.http.server_close()


class Clock:
    """Real time plus a jump, so expiry needs no waiting."""

    def __init__(self, source):
        self.source, self.jump = source, 0.0

    def __call__(self):
        return self.source() + self.jump


class Base(unittest.TestCase):
    countdown = .12

    def setUp(self):
        self.fake = Fake()
        self.addCleanup(self.fake.close)
        self.machine = Machine("127.0.0.1", self.fake.http.server_port, source=None)
        self.sensors, self.said, self.stops = dict(GOOD), [], []
        self.clock, self.wall = Clock(time.monotonic), Clock(time.time)
        self.gate = self.build(lambda: self.stops.append(1))
        self.addCleanup(self.gate.disarm)

    def build(self, stop_job, **changes):
        options = dict(countdown=self.countdown, confirm=.3, guard=.06, poll=.01, watch=.02,
                       log=self.said.append, clock=self.clock, wall=self.wall)
        return AttendedStart(self.machine, lambda: self.sensors, stop_job, **{**options, **changes})

    def ready(self, job="K7Q4"):
        self.gate.job_waiting(job)
        self.gate.arm("me")

    def until(self, test, what="condition"):
        deadline = time.monotonic() + 4
        while not test():
            self.assertLess(time.monotonic(), deadline, f"{what}: {self.said}")
            time.sleep(.004)

    def result(self):
        self.until(lambda: self.gate.last, "result")
        return self.gate.last

    def refused(self, text, job="K7Q4", owner="me"):
        with self.assertRaises(StartRefused) as caught:
            self.gate.request(job, owner)
        self.assertIn(text, str(caught.exception))
        self.assertNotIn("start", self.fake.log)

    @property
    def starts(self):
        return self.fake.log.count("start")


class SafetyTest(unittest.TestCase):
    def test_only_a_complete_good_reading_passes(self):
        self.assertIsNone(safety_problem(GOOD))
        for change in ({"lid": "open"}, {"lid": None}, {"lid": "CLOSED"}, {"lid": True}, {"lid": 0},
                       {"lid_confirmed": False}, {"lid_confirmed": 1}, {"lid_confirmed": None},
                       {"fresh": False}, {"fresh": None}, {"fresh": 1}, {"age": None}, {"age": 4.1},
                       {"age": -1}, {"age": float("nan")}, {"age": True}, {"age": "0"},
                       {"faults": None}, {"faults": ["Water level"]}, {"faults": "none"}):
            with self.subTest(change=change):
                self.assertTrue(safety_problem({**GOOD, **change}))

    def test_every_missing_field_is_unknown(self):
        for name in GOOD:
            with self.subTest(name=name):
                self.assertTrue(safety_problem({k: v for k, v in GOOD.items() if k != name}))
        for bad in (None, [], "closed", {}):
            self.assertTrue(safety_problem(bad))

    def test_plain_reasons(self):
        self.assertEqual(safety_problem({**GOOD, "lid": "open"}), "The lid is open.")
        self.assertIn("Water level", safety_problem({**GOOD, "faults": ["Water level"]}))

    def test_job_codes(self):
        codes = {new_job_id() for _ in range(200)}
        self.assertGreater(len(codes), 190)
        self.assertTrue(all(len(c) == 4 and not set(c) & set("ILOU01") for c in codes))


class ArmingTest(Base):
    def test_off_by_default_and_uploading_never_starts(self):
        self.gate.job_waiting("K7Q4")
        self.assertFalse(self.gate.status()["armed"])
        self.refused("is off")
        self.gate.arm("me")
        time.sleep(self.countdown * 2)
        self.assertEqual(self.starts, 0)

    def test_nothing_enables_it_from_outside(self):
        source = inspect.getsource(live_start)
        for word in ("environ", "open(", "argparse", "simulate_", "cnc/cmd"):
            self.assertNotIn(word, source)
        self.assertEqual(source.count('action=start"'), 1)

    def test_minutes(self):
        self.assertAlmostEqual(self.gate.arm("me")["armed_seconds"], 900, delta=2)
        self.assertAlmostEqual(self.gate.arm("me", 60)["armed_seconds"], 3600, delta=2)
        for bad in (0, -1, 61, 60.01, float("nan"), float("inf"), True, None, "15"):
            with self.subTest(bad=bad), self.assertRaises(StartRefused):
                self.gate.arm("me", bad)
        with self.assertRaises(StartRefused):
            self.gate.arm(None)

    def test_expires_by_itself_on_either_clock(self):
        for clock in (self.clock, self.wall):      # wall only: the Mac slept
            self.gate.arm("me")
            clock.jump += 901
            self.until(lambda: self.gate.arming is None, "expiry")
            self.assertIn("time is up", self.said[-1])
            clock.jump = 0

    def test_expired_is_refused(self):
        self.ready()
        self.clock.jump = 901
        self.refused("is off")

    def test_fault_disarms(self):
        for change in ("state", "sensor", "driver"):
            self.fake.state, self.sensors = "P_IDLE", dict(GOOD)
            self.gate.arm("me")
            if change == "state":
                self.fake.state = "P_ERROR"
            elif change == "sensor":
                self.sensors = {**GOOD, "faults": ["Water level"]}
            else:
                self.gate.fault("P_RESET")
            self.until(lambda: self.gate.arming is None, change)
            self.assertIn("fault", self.said[-1])

    def test_lost_contact_disarms(self):
        self.gate.arm("me")
        self.fake.offline = True
        self.until(lambda: self.gate.arming is None, "lost contact")
        self.assertIn("Lost contact", self.said[-1])
        with self.assertRaisesRegex(StartRefused, "Not armed"):
            self.gate.arm("me")

    def test_not_armed_during_a_fault(self):
        self.fake.state = "P_ERROR"
        with self.assertRaisesRegex(StartRefused, "fault"):
            self.gate.arm("me")
        self.fake.state, self.sensors["faults"] = "P_IDLE", ["Water leak"]
        with self.assertRaisesRegex(StartRefused, "Water leak"):
            self.gate.arm("me")

    def test_client_disconnect(self):
        self.ready()
        self.gate.client_gone("someone else")
        self.assertTrue(self.gate.status()["armed"])
        self.gate.client_gone("me")
        self.refused("is off")

    def test_lease_for_a_client_without_a_connection(self):
        self.gate.arm("page", lease=5)
        self.clock.jump = 4
        self.gate.touch("page")
        self.clock.jump = 8
        self.assertTrue(self.gate.status("page")["yours"])
        self.gate.touch("other")
        self.clock.jump = 10
        self.assertFalse(self.gate.status()["armed"])

    def test_second_client_cannot_take_over(self):
        self.ready()
        with self.assertRaisesRegex(StartRefused, "Another program"):
            self.gate.arm("other")
        self.refused("Another program", owner="other")
        self.assertFalse(self.gate.status("other")["yours"])


class RefusalTest(Base):
    def test_wrong_or_missing_job(self):
        self.gate.arm("me")
        self.refused("No job from this driver")
        self.gate.job_waiting("K7Q4")
        self.refused("not the job", job="K7Q5")
        self.refused("not the job", job="")
        self.gate.job_gone()
        self.refused("No job from this driver")

    def test_every_other_state(self):
        for n, state in enumerate(("P_IDLE", "P_FINISH", "P_WORKING", "P_HUNG", "P_SLEEP", "P_NONE",
                                   "P_OFFLINE_BEGIN")):
            self.fake.state = "P_ONLINE_READY_WORK"
            self.ready(f"K7Q{n}")
            self.fake.state = state
            self.refused(state, job=f"K7Q{n}")

    def test_any_doubt_voids_the_code_for_good(self):
        """Another program's job may be waiting afterwards. The state names no job."""
        def other_state():
            self.fake.state = "P_ONLINE_BEGIN"
            self.refused("not waiting", job=self.gate.job)
            self.fake.state = "P_ONLINE_READY_WORK"

        def no_contact():
            self.fake.offline = True
            self.refused("No contact", job=self.gate.job)
            self.fake.offline = False

        def taken():
            self.sensors = {**GOOD, "warnings": [{"code": "Wx11", "text": "x"}]}
            self.refused("taken over", job=self.gate.job)
            self.sensors = dict(GOOD)
        doubts = (other_state, no_contact, taken, self.gate.job_gone, self.gate.cancel,
                  lambda: self.gate.void("The driver lost sight of it."))
        for n, doubt in enumerate(doubts):
            job = f"K7Q{n}"
            with self.subTest(n):
                self.ready(job)
                doubt()
                self.ready(job)                 # armed, READY, lid closed, the same code
                self.refused("only be started with the button", job=job)
        self.assertEqual(self.starts, 0)

    def test_a_full_disk_does_not_break_stop(self):
        def full(text):
            raise OSError(28, "No space left on device")
        self.gate = self.build(lambda: self.stops.append(1), log=full)
        self.ready()
        self.gate.request("K7Q4", "me")
        self.gate.cancel()
        self.assertIn("cancelled", self.result()[0])
        self.assertEqual(self.starts, 0)

    def test_fault_state_refuses_and_disarms(self):
        self.gate = self.build(None, watch=60)
        self.ready()
        time.sleep(.05)
        self.fake.state = "P_ERROR"
        self.refused("fault")
        self.assertFalse(self.gate.status()["armed"])

    def test_no_contact_refuses_and_disarms(self):
        self.gate = self.build(None, watch=60)
        self.ready()
        time.sleep(.05)
        self.fake.offline = True
        self.refused("No contact")
        self.assertFalse(self.gate.status()["armed"])

    def test_lid_or_sensor_unknown(self):
        self.ready()
        for change, text in (({"lid": "open"}, "lid is open"), ({"lid": None}, "lid state is unknown"),
                             ({"lid_confirmed": False}, "Open and close the lid"),
                             ({"fresh": False}, "not reporting"), ({"faults": None}, "fault state")):
            self.sensors = {**GOOD, **change}
            self.refused(text)

    def test_broken_sensor_reader(self):
        def broken():
            raise RuntimeError("no sensors")
        self.gate.snapshot = broken
        self.ready()
        self.refused("could not be read")

    def test_slow_answer(self):
        self.ready()
        self.gate.request("K7Q4", "me")
        old, live_start.DECISION_AGE = live_start.DECISION_AGE, .01
        self.addCleanup(setattr, live_start, "DECISION_AGE", old)
        self.fake.status_delay = .03
        self.assertIn("too slowly", self.result()[1])
        self.assertEqual(self.starts, 0)


class StartTest(Base):
    def test_countdown_then_one_confirmed_start(self):
        self.ready()
        shown = self.gate.request("k7q4 ", "me")
        self.assertEqual((shown["phase"], shown["countdown"]), ("countdown", 1))
        self.assertEqual(self.starts, 0)
        self.assertEqual(self.result()[0], "running")
        self.assertEqual(self.starts, 1)
        self.assertEqual(self.stops, [])
        self.assertTrue(any("Press Stop to cancel" in s for s in self.said))

    def test_once_per_job(self):
        self.fake.on_start = None              # the machine ignores it
        self.ready()
        self.gate.request("K7Q4", "me")
        word, message = self.result()
        self.assertEqual(word, "unconfirmed")
        self.assertIn("P_ONLINE_READY_WORK", message)
        self.assertIn("will not be sent again", message)
        with self.assertRaisesRegex(StartRefused, "already sent"):
            self.gate.request("K7Q4", "me")
        time.sleep(.1)
        self.assertEqual(self.starts, 1)
        self.gate.job_waiting("NEXT")          # a new upload may start once
        self.fake.on_start = "P_WORKING"
        self.gate.request("NEXT", "me")
        self.until(lambda: self.starts == 2)

    def test_status_says_why_not(self):
        blocked = lambda owner="me": self.gate.status(owner)["blocked"]
        self.assertIn("is off", blocked())
        self.gate.arm("me")
        self.assertIn("No job", blocked())
        self.gate.job_waiting("k7q4")
        self.assertIsNone(blocked())
        self.assertIn("Another program", blocked("other"))
        self.sensors = {**GOOD, "lid": "open"}
        self.assertEqual(blocked(), "The lid is open.")
        self.sensors = dict(GOOD)
        self.gate.request("K7Q4", "me")
        self.assertIn("in progress", blocked())
        self.result()
        self.assertIn("already sent", blocked())

    def test_double_click(self):
        self.ready()
        outcomes, go = [], threading.Barrier(8)

        def click():
            go.wait()
            try:
                self.gate.request("K7Q4", "me")
                outcomes.append("yes")
            except StartRefused as exc:
                outcomes.append(str(exc))
        clicks = [threading.Thread(target=click) for _ in range(8)]
        for t in clicks: t.start()
        for t in clicks: t.join()
        self.assertEqual(outcomes.count("yes"), 1, outcomes)
        self.assertEqual(self.result()[0], "running")
        self.assertEqual(self.starts, 1)

    def test_lost_reply_but_running(self):
        self.fake.lose_start = True
        self.ready()
        self.gate.request("K7Q4", "me")
        self.assertEqual(self.result()[0], "running")
        self.assertEqual(self.starts, 1)
        self.assertIn("lost", self.gate.blocks_upload())
        self.clock.jump = 11
        self.assertIsNone(self.gate.blocks_upload())

    def test_lost_reply_and_not_running(self):
        self.fake.lose_start, self.fake.on_start = True, None
        self.ready()
        self.gate.request("K7Q4", "me")
        word, message = self.result()
        self.assertEqual(word, "unconfirmed")
        self.assertIn("answer to the start was lost", message)
        self.assertEqual(self.starts, 1)

    def test_no_contact_after_start(self):
        self.ready()
        self.fake.hold_start.clear()
        self.gate.request("K7Q4", "me")
        self.fake.start_seen.wait(3)
        self.fake.offline = True
        self.fake.hold_start.set()
        word, message = self.result()
        self.assertEqual(word, "unconfirmed")
        self.assertIn("does not answer", message)
        self.assertEqual(self.starts, 1)

    def test_unexpected_error_after_sending_stops(self):
        self.ready()
        self.gate._confirm = lambda *args: 1 / 0
        self.gate.request("K7Q4", "me")
        word, message = self.result()
        self.assertEqual(word, "failed")
        self.assertIn("Stop sent", message)
        self.assertEqual(self.fake.log, ["start", "stop"])

    def test_other_states_after_start_are_not_success(self):
        for number, (state, word) in enumerate((("P_HUNG", "paused"), ("P_IDLE", "ended"),
                                                ("P_FINISH", "ended"), ("P_ERROR", "fault"))):
            self.fake.state, self.fake.on_start = "P_ONLINE_READY_WORK", state
            self.gate.last = None
            self.ready(f"JOB{number}")
            self.gate.request(f"JOB{number}", "me")
            self.assertEqual(self.result()[0], word)
        self.assertEqual(self.starts, 4)


class RaceTest(Base):
    def test_stop_during_countdown_sends_nothing(self):
        self.ready()
        self.gate.request("K7Q4", "me")
        self.assertFalse(self.gate.cancel())
        self.assertEqual(self.result()[0], "cancelled")
        time.sleep(self.countdown * 1.5)
        self.assertEqual(self.starts, 0)
        self.assertFalse(self.gate.status()["armed"])
        self.refused("is off")

    def test_stop_at_any_moment_never_leaves_it_running(self):
        for number in range(30):
            self.fake.state, self.fake.log[:] = "P_ONLINE_READY_WORK", []
            self.gate = self.build(lambda: None, countdown=.03)
            self.ready()
            self.gate.request("K7Q4", "me")
            time.sleep(.03 + number * .0006)
            # A busy runner can resume this thread after confirmation has
            # ended. cancel() reports only a request still in flight.
            with self.gate.lock:
                finished = self.gate.last
                sent = self.gate.cancel()
            self.machine.stop()                # what Driver does next
            self.until(lambda: self.gate.run is None, "end")
            if finished is None:
                self.assertEqual(self.starts, int(sent), number)
            else:
                self.assertFalse(sent)
                self.assertEqual(finished[0], "running")
                self.assertEqual(self.starts, 1)
            self.assertEqual(self.fake.log[-1], "stop", number)
            self.assertEqual(self.fake.state, "P_FINISH", number)

    def test_stop_after_start_confirmation_is_complete(self):
        self.ready()
        self.gate.request("K7Q4", "me")
        self.assertEqual(self.result()[0], "running")
        self.assertFalse(self.gate.cancel())   # no longer in flight
        self.machine.stop()
        self.assertEqual(self.fake.log, ["start", "stop"])
        self.assertEqual(self.fake.state, "P_FINISH")

    def test_stop_overtaken_by_the_start_is_repeated(self):
        self.ready()
        self.fake.hold_start.clear()
        self.gate.request("K7Q4", "me")
        self.fake.start_seen.wait(3)
        self.assertEqual(self.gate.status()["phase"], "sending")
        self.assertIn("in progress", self.gate.blocks_upload())
        self.assertTrue(self.gate.cancel())
        self.machine.stop()
        self.assertEqual(self.fake.state, "P_FINISH")
        self.fake.hold_start.set()             # the start now overwrites that stop
        self.assertEqual(self.result()[0], "stopping")
        self.assertEqual(self.fake.log, ["start", "stop", "stop"])
        self.assertEqual(self.fake.state, "P_FINISH")
        self.assertEqual(self.stops, [1])

    def test_lid_or_sensors_change_during_countdown(self):
        for change in ({"lid": "open"}, {"fresh": False}, {"faults": ["Water level"]}):
            self.sensors, self.gate.last = dict(GOOD), None
            self.ready()
            self.gate.request("K7Q4", "me")
            self.sensors = {**GOOD, **change}
            self.assertIn(self.result()[0], ("refused", "cancelled"))
            self.until(lambda: self.gate.run is None)
        self.assertEqual(self.starts, 0)

    def test_lid_opens_as_the_start_is_sent(self):
        self.ready()
        self.fake.hold_start.clear()
        self.gate.request("K7Q4", "me")
        self.fake.start_seen.wait(3)
        self.sensors = {**GOOD, "lid": "open"}
        self.fake.hold_start.set()
        word, message = self.result()
        self.assertEqual(word, "stopping")
        self.assertIn("lid is open", message)
        self.assertEqual(self.fake.log, ["start", "stop"])
        self.assertEqual(self.stops, [1])
        self.assertFalse(self.gate.status()["armed"])

    def test_late_lid_report_just_after_running(self):
        self.gate = self.build(lambda: self.stops.append(1), guard=2)
        self.ready()
        self.gate.request("K7Q4", "me")
        self.until(lambda: any("Started" in s for s in self.said))
        self.sensors = {**GOOD, "lid": "open"}
        self.assertEqual(self.result()[0], "stopping")
        self.assertEqual(self.fake.state, "P_FINISH")

    def test_countdown_ends_with_arming_client_or_job(self):
        for n, end in enumerate((lambda: self.gate.client_gone("me"), lambda: self.gate.disarm(),
                    lambda: self.gate.job_gone(), lambda: self.gate.job_waiting("OTHR"),
                    lambda: self.gate.lost_contact(), lambda: self.gate.fault("P_ERROR"),
                    lambda: setattr(self.wall, "jump", 3700))):
            self.gate.last, self.wall.jump = None, 0
            self.ready(f"K7Q{n}")
            self.gate.request(f"K7Q{n}", "me")
            end()
            self.assertIn(self.result()[0], ("cancelled", "refused"))
        self.assertEqual(self.starts, 0)

    def test_button_pressed_during_countdown(self):
        self.ready()
        self.gate.request("K7Q4", "me")
        self.fake.state = "P_WORKING"
        self.assertIn("not waiting", self.result()[1])
        self.assertEqual(self.starts, 0)

    def test_computer_sleep_during_countdown(self):
        self.ready()
        self.gate.request("K7Q4", "me")
        self.wall.jump = 30
        self.assertIn("held up", self.result()[1])
        self.assertEqual(self.starts, 0)

    def test_stop_not_confirmed_is_said(self):
        self.ready()
        self.fake.hold_start.clear()
        self.gate.request("K7Q4", "me")
        self.fake.start_seen.wait(3)
        self.gate.cancel()

        def no_answer():
            raise live_start.Offline("No answer.")
        self.machine.stop = no_answer
        self.fake.hold_start.set()
        self.assertIn("STOP NOT CONFIRMED", self.result()[1])
        self.assertEqual(self.stops, [1])


class WiredDriver(Driver):
    """The live.py changes recommended in analysis/live/start.md."""
    gate = job_id = None

    @property
    def phase(self):
        return self._phase

    @phase.setter
    def phase(self, value):
        self._phase = value
        if self.gate:
            self.gate.job_waiting(self.job_id) if value == "waiting" else self.gate.job_gone()

    def submit(self, text):
        self.job_id = new_job_id()
        return super().submit(text)

    def stop(self):
        self.gate.cancel()
        return super().stop()


class DriverTest(Base):
    def setUp(self):
        super().setUp()
        self.fake.state = "P_IDLE"
        self.driver = WiredDriver(self.machine, poll=.02, log=self.said.append)
        self.driver.thickness = 3
        self.gate = self.driver.gate = self.build(self.driver.stop, log=self.driver.say)

    def upload(self):
        self.driver.submit(JOB)
        self.until(lambda: self.gate.job, "waiting")
        self.gate.arm("me")

    def test_upload_start_finish(self):
        self.upload()
        time.sleep(.1)
        self.assertEqual(self.fake.log, ["upload"])
        self.gate.request(self.driver.job_id, "me")
        self.assertEqual(self.result()[0], "running")
        self.until(lambda: self.driver.phase == "running")
        self.fake.state = "P_FINISH"
        self.until(lambda: not self.driver.busy)
        self.assertEqual(self.driver.outcome[0], "ended")
        self.assertEqual(self.fake.log, ["upload", "start"])

    def test_stop_while_the_start_is_in_flight(self):
        self.upload()
        self.fake.hold_start.clear()
        self.gate.request(self.driver.job_id, "me")
        self.fake.start_seen.wait(3)
        self.assertTrue(self.driver.stop())
        self.until(lambda: "stop" in self.fake.log)
        self.fake.hold_start.set()
        self.until(lambda: self.gate.run is None and not self.driver.busy)
        self.assertEqual(self.fake.state, "P_FINISH")
        self.assertEqual(self.starts, 1)

    def test_idle_before_protective_stop_reply_is_not_a_cancellation(self):
        self.upload()
        self.fake.hold_start.clear()
        self.gate.request(self.driver.job_id, "me")
        self.assertTrue(self.fake.start_seen.wait(3))
        self.sensors = {**GOOD, "lid": "open"}
        # Deliver idle to the job monitor before releasing the stop reply.
        arrived, release, observed = threading.Event(), threading.Event(), threading.Event()
        stop, status = self.machine.stop, self.machine.status

        def delayed_stop():
            result = stop()
            arrived.set()
            release.wait(4)
            return result

        def read(*args, **kwargs):
            sample = status(*args, **kwargs)
            if arrived.is_set() and sample[0] == "P_FINISH":
                observed.set()
            return sample

        self.machine.stop, self.machine.status = delayed_stop, read
        self.fake.hold_start.set()
        try:
            self.assertTrue(observed.wait(3))
            self.assertTrue(self.gate.start_in_flight())
            self.assertTrue(self.driver.busy)
        finally:
            release.set()
        self.until(lambda: not self.driver.busy and not self.gate.start_in_flight())
        self.assertEqual(self.driver.outcome[0], "stopped")
        self.assertEqual(self.fake.state, "P_FINISH")
        self.assertEqual(self.fake.log[-1], "stop")

    def test_open_lid_stops_through_the_driver(self):
        self.upload()
        self.fake.hold_start.clear()
        self.gate.request(self.driver.job_id, "me")
        self.fake.start_seen.wait(3)
        self.sensors = {**GOOD, "lid": "open"}
        self.fake.hold_start.set()
        self.until(lambda: not self.driver.busy)
        self.assertEqual(self.driver.outcome[0], "stopped")
        self.assertEqual(self.fake.state, "P_FINISH")


if __name__ == "__main__":
    unittest.main()
