"""Live driver against a fake Laserbox on loopback. No machine is contacted."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import re
import socket
import tempfile
import threading
import time
import os
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import zipfile

from laserbox import live, live_motion
from laserbox.live import Driver, JobError, Machine, Server, convert, is_frame
from laserbox.live_motion import MotionError, Position
from laserbox.live_sensors import Measurement
from laserbox.preview import analyze_preview

HEAD = "G21 G90 G94\nG00 G17 G40 G21 G54\nG90\nM4\n"
SQUARE = HEAD + "M8\nG0 X10Y20\nG1 X30Y20S600F900\nG1 X30Y40\nG1 X10\nG1 Y20\nM9\nG1 S0\nM5\nG90\nM2\n"
FRAME = HEAD + "G0 X10Y20\nG1 X30Y20S0F6000\nG1 X30Y40\nM5\nM2\n"


class Fake:
    def __init__(self):
        self.state, self.jobs, self.log = "P_IDLE", [], []
        self.swallow_stops = 0
        self.variant, self.lose_upload = "V_low_ST407", False
        self.head, self.commands = "normal", []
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
                if self.path.startswith("/system"):
                    return self.reply({"machine_type": "MLP123", "sub_version": fake.variant, "version": {}})
                if self.path == "/peripherystatus?action=laserhead":
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(fake.head)))
                    self.end_headers()
                    return self.wfile.write(fake.head.encode())
                self.reply({"STATUS": fake.state, "WATER_TEMP": "20", "CPU_TEMP": "30"})

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                url = urlsplit(self.path)
                action = parse_qs(url.query).get("action", [""])[0]
                if url.path == "/cnc/cmd":
                    fake.commands.append(parse_qs(url.query)["cmd"][0])
                    return self.reply({"result": "ok"})
                fake.log.append((url.path, action))
                if action == "upload":
                    fake.jobs.append(zipfile.ZipFile(io.BytesIO(body)).read("gcodes.txt").decode())
                    fake.state = "P_ONLINE_READY_WORK"
                    if fake.lose_upload:
                        return self.connection.close()
                elif action == "pause":
                    fake.state = "P_HUNG"
                elif action == "start":
                    fake.state = "P_WORKING"
                elif action == "stop":
                    if fake.swallow_stops:
                        fake.swallow_stops -= 1
                    else:
                        fake.state = "P_FINISH"
                self.reply({"result": "ok"})

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()


class ConvertTest(unittest.TestCase):
    def test_matches_stock_layout_and_negates(self):
        out = convert(SQUARE, 3).gcode.splitlines()
        self.assertEqual(out[:8], ["G0 Z-18.00", "standard", "M34 S0", "M4 S0", "G1 F1000",
                                   "M19 S1", "M18 S0", "G0 F10000"])
        self.assertEqual(out[-2:], ["M6 P1", ""])
        self.assertIn("G0 X-10.000 Y-20.000", out)
        self.assertIn("G1 X-30.000 Y-20.000 S600", out)
        self.assertIn("G1 X-10.000 Y-20.000 S600", out)

    def test_round_trip_geometry_and_power(self):
        text = HEAD + "G0 X100Y100\nG1 X120Y100S500F1200\nG2 X140Y120I0J20S250\nG0 X5Y5\nM3\nG1 X6Y7S10\nM5\nM2\n"
        back = convert(text, 3).gcode
        moves, power = [], None
        for line in back.splitlines():
            m = re.fullmatch(r"(G[01]) X(-?[\d.]+) Y(-?[\d.]+)(?: S([\d.]+))?", line)
            if m:
                moves.append((-float(m[2]), -float(m[3]), float(m[4] or 0)))
        want = [(s[2], s[3], s[4]) for s in analyze_preview(text)["segments"]]
        self.assertEqual(len(moves), len(want))
        for a, b in zip(moves, want):
            for p, q in zip(a, b):
                self.assertAlmostEqual(p, q, delta=.0006)
        self.assertLess(back.index("M3 S0"), back.index("G1 X-6.000"))

    def test_every_cut_line_states_its_power(self):
        for line in convert(SQUARE, 3).gcode.splitlines():
            if line.startswith("G1 X"):
                self.assertRegex(line, r" S\d")

    def test_frame_never_fires(self):
        job = convert(FRAME, 3)
        self.assertFalse(job.fires)
        self.assertNotRegex(job.gcode, r"M[34] S[1-9]|X\S+ Y\S+ S[1-9]")

    def test_m5_means_dark(self):
        self.assertFalse(convert(HEAD + "M5\nG0 X1Y1\nG1 X5Y5S900F600\nM2\n", 3).fires)

    def test_fast_mode_only_for_engraving(self):
        rows = "".join(f"G0 X50Y{50+i/10:.1f}\nG1 X90S300F12000\n" for i in range(40))
        self.assertIn("M34 S1\nG0 F15000", convert(HEAD + rows + "M2\n", 3).gcode)
        self.assertNotIn("M34 S1", convert(SQUARE.replace("F900", "F9000"), 3).gcode)

    def test_refusals(self):
        body = "G0 X1Y1\nG1 X5Y5S100F600\n"
        for text in (HEAD + "G0 X1Y1\nG1 X491Y5S1F600\nM2\n", HEAD + "G0 X-1Y1\nM2\n",
                     HEAD + "G91\n" + body + "M2\n", HEAD + body, body + "M2\n",
                     HEAD + "G0 X1Y1\nG1 X5Y5S1001F600\nM2\n", HEAD + "G0 X1Y1\nG1 X5Y5S1F20000\nM2\n",
                     HEAD + "G0 X1Y1\nG1 X5Y5S1\nM2\n", HEAD + body + "M2\nG0 X2Y2\n",
                     HEAD + "G0 X1\nM2\n", HEAD + "G0 Z5\nM2\n", HEAD + "M2\n", HEAD + "G92 X0\nM2\n"):
            with self.subTest(text=text[-40:]), self.assertRaises(JobError):
                convert(text, 3)
        for bad in (-1, 21, float("nan"), None):
            with self.assertRaises(JobError):
                convert(SQUARE, bad)


class Rig(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        machine = Machine("127.0.0.1", self.fake.http.server_port, source=None)
        self.driver = Driver(machine, poll=.03)
        self.server = Server(self.driver, 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.fake.http.server_close)
        self.addCleanup(self.fake.http.shutdown)
        self.link = self.connect()
        self.until("help]")

    def connect(self):
        link = socket.create_connection(self.server.server_address, 5)
        self.addCleanup(link.close)
        self.seen = ""
        return link

    def until(self, text, seconds=5):
        deadline = time.monotonic() + seconds
        while text not in self.seen:
            self.link.settimeout(max(.01, deadline - time.monotonic()))
            self.seen += self.link.recv(4096).decode()
        found, self.seen = self.seen, ""
        return found

    def phase(self, wanted):
        deadline = time.monotonic() + 5
        while self.driver.phase != wanted:
            self.assertLess(time.monotonic(), deadline, f"{self.driver.phase} != {wanted}")
            time.sleep(.01)

    def send(self, text):
        self.link.sendall(text.encode())

    def begin(self, text=SQUARE):
        self.send("$T=3\n")
        self.until("ok")
        self.send(text)
        self.until("press the button on the Laserbox to start")
        self.phase("waiting")

    def actions(self):
        return [a for _, a in self.fake.log]

    def watch(self, events=(), **changes):
        """A monitor that reports a healthy, idle machine unless told otherwise."""
        known = lambda value: {"value": value, "known": True}
        data = {"online": True, "fresh": True, "age": .1, "state": "P_IDLE", "lid": "closed",
                "lid_confirmed": True, "faults": [], "warnings": [],
                "sensors": {"water_c": known(22), "purifier_check": known("on")}, **changes}
        found = list(events)

        class Stub:
            snapshot = staticmethod(lambda: data)
            events = staticmethod(lambda since=0: [e for e in found if e["id"] > since])
        self.driver.monitor, self.driver.sensors = Stub, Stub.snapshot
        self.seen_data = data
        return found


class SessionTest(Rig):
    def test_whole_job(self):
        self.begin()
        self.send("?")
        self.until("<Hold:0|MPos:0.000,0.000,0.000|")
        self.assertEqual(self.actions(), ["upload"])
        self.assertIn("G0 Z-18.00", self.fake.jobs[0])
        self.fake.state = "P_WORKING"
        self.phase("running")
        self.send("?")
        self.assertNotIn("ok", self.until("<Run|MPos:0.000,0.000,0.000|"))
        self.fake.state = "P_FINISH"
        self.until("has ended.]\r\nok")
        self.assertEqual(self.actions(), ["upload"])
        self.send("?")
        self.until("<Idle|MPos:0.000,0.000,0.000|")

    def test_pause_then_button_resumes(self):
        self.begin()
        self.fake.state = "P_WORKING"
        self.phase("running")
        self.send("!")
        self.phase("paused")
        self.send("~")
        self.until("Press the button on the Laserbox to continue")
        self.fake.state = "P_WORKING"
        self.phase("running")
        self.assertEqual(self.actions(), ["upload", "pause"])

    def test_stop_retries_until_idle(self):
        self.begin()
        self.fake.state = "P_WORKING"
        self.phase("running")
        self.fake.swallow_stops = 3
        self.send("\x18")
        self.until("reports idle")
        self.assertGreaterEqual(self.actions().count("stop"), 4)
        self.assertEqual(self.driver.outcome[0], "stopped")

    def test_connect_reset_does_not_touch_machine(self):
        self.send("\x18")
        self.until("help]")
        self.send("!~")
        self.send("?")
        self.until("<Idle|MPos:0.000,0.000,0.000|")
        self.assertEqual(self.fake.log, [])

    def test_disconnect_disarms_waiting_job(self):
        self.begin()
        self.link.close()
        self.phase(None)
        self.assertIn("stop", self.actions())

    def test_disconnect_leaves_running_job(self):
        self.begin()
        self.fake.state = "P_WORKING"
        self.phase("running")
        self.link.close()
        time.sleep(.4)
        self.assertEqual(self.driver.phase, "running")
        self.assertNotIn("stop", self.actions())

    def test_lost_upload_reply_is_cancelled(self):
        self.fake.lose_upload = True
        self.send("$T=3\n" + SQUARE)
        self.until("reports idle")
        self.assertIn("stop", self.actions())

    def test_refused_without_thickness_wrong_machine_or_busy(self):
        self.send(SQUARE)
        self.until("thickness first")
        self.send("$T=3\n")
        self.until("3 mm")
        self.fake.variant = "V_high_GD407"
        self.send(SQUARE)
        self.until("NOT SENT")
        self.fake.variant, self.fake.state = "V_low_ST407", "P_WORKING"
        self.send(SQUARE)
        self.until("not idle")
        self.assertEqual(self.fake.log, [])

    def test_fault_is_not_success(self):
        self.begin()
        self.fake.state = "P_ERROR"
        reply = self.until("help]")
        self.assertIn("fault", reply)
        self.assertNotIn("ok", reply)

    def test_lightburn_connect_queries(self):
        for query in ("$I", "$$", "$G", "$#", "$", "$X", "$N"):
            with self.subTest(query):
                self.send(query + "\n")
                self.assertNotIn("error", self.until("ok\r\n"))
        self.send("$30=500\n")
        self.until("error:3")
        self.assertEqual(self.fake.log, [])

    def test_empty_line_is_answered_before_a_job(self):
        self.send("\n")
        self.assertEqual(self.until("ok\r\n").count("ok"), 1)
        self.send("$T=3\r\n\r\n")                # two lines, not four
        self.until("3 mm]\r\nok\r\nok\r\n")
        self.send("?")
        self.assertNotIn("ok", self.until(">\r\n"))
        self.assertEqual(self.fake.log, [])

    def test_empty_line_during_a_job_is_not_its_end(self):
        self.begin()
        self.send("\n?")
        self.assertNotIn("ok", self.until("<Hold:0|"))

    # Exactly what LightBurn 2.2.00 sent on 29 December 2026.
    LIGHTBURN_FRAME = ("G00 G17 G40 G21 G54\nG90\nG0 X218.188Y95.086\nG1 Y131.086S0F6000\n"
                       "G1 X278.188S0\nG1 Y95.086S0\nG1 X218.188S0\nG90\n")

    def test_frame_without_program_end(self):
        self.send("$T=3\n")
        self.until("mm]\r\nok")
        self.send(self.LIGHTBURN_FRAME)
        for _ in range(3):                      # LightBurn's connection checks go on
            time.sleep(.3)
            self.send("\n")
        self.until("press the button on the Laserbox to start")
        self.assertEqual(self.actions(), ["upload"])
        self.assertNotRegex(self.fake.jobs[0], r"M[34] S[1-9]|X\S+.* S[1-9]")
        self.assertIn("X-278.188", self.fake.jobs[0])

    def test_unfinished_real_job_is_never_a_frame(self):
        self.assertTrue(is_frame(self.LIGHTBURN_FRAME.encode()))
        for text in (HEAD + "G0 X1Y1\nG1 X5S0F600\n", "G0 X1Y1\nG1 X5S0F600\nG1 X9S5\n",
                     "G0 X1Y1\nG1 X5F600\n", "G0 X1Y1\nM03\nG1 X5S0F600\n", "G1 X5S0F600\nS.5\n"):
            with self.subTest(text):
                self.assertFalse(is_frame(text.encode()))
        self.send("$T=3\n" + SQUARE[:SQUARE.index("M9")])
        time.sleep(1.6)
        self.assertEqual((self.fake.log, self.driver.busy), ([], False))

    def test_second_client_rejected(self):
        with socket.create_connection(self.server.server_address, 5) as other:
            self.assertIn(b"error:8", other.recv(200))

    def sensors(self, **changes):
        self.driver.gate.snapshot = lambda: {"fresh": True, "age": .1, "lid": "closed",
                                             "lid_confirmed": True, "faults": [], **changes}

    def test_attended_start_from_console(self):
        self.sensors()
        self.driver.gate.countdown = .2
        self.begin()
        self.send("$ARM\n")
        reply = self.until("type $START=")
        self.send(f"$START={self.driver.job_id}\n")
        reply += self.until("reports it is running")
        # The start observer and job monitor poll independently. Keep the
        # simulated job working until both have seen it before ending it.
        self.phase("running")
        self.assertNotIn("ok\r\n", reply)      # LightBurn would call the job done
        self.assertEqual(self.actions(), ["upload", "start"])
        self.fake.state = "P_FINISH"
        self.until("has ended.]\r\nok\r\nok\r\nok")

    def test_start_refused_when_off_unknown_or_open(self):
        self.driver.gate.countdown = .2
        self.begin()
        start = f"$START={self.driver.job_id}\n"
        self.send(start)
        self.until("Attended start is off")
        self.send("$ARM=5\n")
        self.until("ON for 5 minutes")
        self.send(start)                        # no sensor reader at all
        self.until("lid state is unknown")
        self.sensors(lid_confirmed=False)
        self.send(start)
        self.until("lid state is unknown")
        self.sensors(lid="open")
        self.send(start)
        self.until("lid is open")
        self.assertEqual(self.actions(), ["upload"])

    def test_stop_in_countdown_sends_no_start(self):
        self.sensors()
        self.begin()
        self.send("$ARM\n")
        self.until("type $START=")
        self.send(f"$START={self.driver.job_id}\n")
        self.until("Press Stop to cancel")
        self.send("\x18")
        self.until("reports idle")
        self.assertNotIn("start", self.actions())
        self.assertIsNone(self.driver.gate.arming)

    def test_disconnect_in_countdown_sends_no_start(self):
        self.sensors()
        self.driver.gate.countdown = .6
        self.begin()
        self.send("$ARM\n")
        self.until("type $START=")
        self.send(f"$START={self.driver.job_id}\n")
        self.until("Press Stop to cancel")
        self.link.close()
        self.phase(None)
        time.sleep(.8)
        self.assertNotIn("start", self.actions())
        self.assertIsNone(self.driver.gate.arming)

    def test_lb_reports_the_lid_only_when_confirmed(self):
        self.driver.sensors = lambda: {"fresh": True, "lid": "closed", "lid_confirmed": False}
        self.send("$LB\n")
        self.until("lid unknown")
        self.driver.sensors = lambda: {"fresh": True, "lid": "closed", "lid_confirmed": True}
        self.send("$LB\n")
        self.until("lid closed")

    def test_job_warnings_reach_the_console(self):
        switching = SQUARE.replace("M9\n", "M9\nG0 X50Y50\nM8\nG1 X60S600F900\nM9\nG0 X70\nG1 X80\n")
        found = convert(switching, 3, air_per_layer=True).warnings
        self.assertTrue(found)
        self.send("$T=3\n" + switching)
        self.until("Note: " + found[0][:30])

    def test_preflight_refuses_before_anything_is_sent(self):
        self.send("$T=3\n")
        self.until("ok")
        for changes, text in (({"lid": "open"}, "lid is open"), ({"faults": ["Water pump"]}, "Water pump"),
                              ({"online": False}, "not answering")):
            with self.subTest(text):
                self.watch(**changes)
                self.send(SQUARE)
                self.until(text)
                self.phase(None)
        self.assertEqual(self.fake.log, [])

    def test_stop_at_the_machine_is_not_reported_as_finished(self):
        for code, text in (("Wx06", "stopped at the Laserbox"), ("Wx09_1", "ended abnormally")):
            with self.subTest(code):
                self.fake.state = "P_IDLE"
                found = self.watch([{"id": 7, "code": code}])     # an old event does not count
                self.begin()
                self.fake.state = "P_WORKING"
                self.phase("running")
                self.fake.state = "P_IDLE"
                found.append({"id": 8, "code": code})
                self.until(text)
                self.phase(None)
                self.assertNotEqual(self.driver.outcome[0], "ended")

    def test_old_stop_event_and_silent_end(self):
        self.watch([{"id": 7, "code": "Wx06"}])
        self.begin()
        self.fake.state = "P_WORKING"
        self.phase("running")
        self.fake.state = "P_IDLE"
        self.until("did not say whether the job finished")

    def test_no_upload_while_the_head_returns(self):
        calls, busy = [], [True]

        class Head:
            def claim(self):
                calls.append("claim")
                if busy[0]:
                    raise MotionError("Wait. The head may still be returning from the last job.")

            def release(self):
                calls.append("release")

            def position(self):
                return Position(None, None, False, False, "")

            def halt(self):
                return False
        self.driver.motion = Head()
        self.send("$T=3\n" + SQUARE)
        self.until("NOT SENT - Wait")
        self.assertEqual((self.fake.log, self.driver.busy), ([], False))
        busy[0] = False
        self.begin()
        self.send("\x18")
        self.phase(None)
        self.assertEqual(calls, ["claim", "claim", "release"])

    def test_bad_attended_commands(self):
        for text in ("$ARM=0", "$ARM=61", "$ARM=X", "$START", "$START=AB", "$START=AB*D"):
            with self.subTest(text):
                self.send(text + "\n")
                self.until("ok\r\n")
        self.assertIsNone(self.driver.gate.arming)
        self.assertEqual(self.fake.log, [])

    # Findings of the review of 29 December 2026, each first shown to fail.

    def slow_preparation(self, polls):
        """The upload is accepted, but the machine reads idle and erases every stop until it is ready."""
        def slow(job):
            Machine.upload(self.driver.machine, job)
            self.fake.state, self.fake.swallow_stops = "P_IDLE", 10**6

            def ready():
                self.fake.swallow_stops, self.fake.state = 0, "P_ONLINE_READY_WORK"
            threading.Timer(polls * self.driver.poll, ready).start()
        self.driver.machine.upload = slow

    def test_stop_during_preparation_cannot_be_erased(self):
        for polls, stop in ((1, True), (6, True), (20, False)):
            with self.subTest(polls=polls, stop=stop):
                self.fake.state = "P_IDLE"
                self.slow_preparation(polls)
                self.send("$T=3\n" + SQUARE)
                self.phase("preparing")
                if stop:
                    self.send("\x18")
                self.phase(None)
                self.assertEqual(self.driver.outcome[0], "stopped")
                time.sleep(3 * self.driver.poll)
                self.assertEqual(self.fake.state, "P_FINISH")       # not ready for the button

    def test_stop_is_forwarded_without_a_job(self):
        self.fake.state = "P_WORKING"
        self.send("\x18")
        self.until("Stop requested. The Laserbox reports P_WORKING")
        end = time.monotonic() + 3
        while self.fake.state != "P_FINISH":
            self.assertLess(time.monotonic(), end)
            time.sleep(.01)
        time.sleep(.2)
        self.assertEqual(self.actions(), ["stop"])

    def test_stop_leaves_at_once_and_failure_is_said_at_once(self):
        self.driver.poll = 1.0
        self.begin()
        self.fake.state = "P_WORKING"
        self.phase("running")
        real, asked, dead = self.driver.machine._call, [], threading.Event()

        def call(method, path, body=None, timeout=5.0):
            if "action=stop" in path:
                asked.append(time.monotonic())
            dead.wait(timeout)
            raise live.Offline("timed out")
        self.driver.machine._call = call
        time.sleep(1.1)                          # the status reading hangs now
        began = time.monotonic()
        self.send("\x18")
        self.until("Stop requested. Not confirmed yet")
        self.until("STOP NOT CONFIRMED", 4)
        self.assertLess(asked[0] - began, .3)
        self.assertLess(time.monotonic() - began, live.STOP_TIMEOUT + .6)
        self.driver.machine._call = real
        dead.set()
        self.until("reports idle")

    def test_pause_just_after_the_start_is_not_lost(self):
        self.driver.poll = 1.0
        self.begin()
        self.fake.state = "P_WORKING"            # the driver has not read this yet
        self.assertEqual(self.driver.phase, "waiting")
        self.send("!")
        self.until("Pause requested")
        self.assertEqual(self.actions(), ["upload", "pause"])

    def test_pause_says_why_not_and_never_follows_a_stop(self):
        self.begin()
        self.send("!")
        self.until("has not started")
        self.fake.state = "P_WORKING"
        self.phase("running")
        self.fake.swallow_stops = 10**6
        self.send("\x18!")
        self.until("Stop was already requested")
        self.fake.swallow_stops = 0
        self.phase(None)
        self.assertNotIn("pause", self.actions())

    def test_a_failing_log_or_an_error_never_loses_stop(self):
        def full(text):
            raise OSError(28, "No space left on device")
        self.driver.log = live.quietly(full)
        self.begin()
        self.driver.gate.arm("x")
        self.fake.state = "P_WORKING"
        self.phase("running")
        watch, broken = self.driver._phase_of, [1, 1]

        def fail(state):
            if broken:
                broken.pop()
                raise RuntimeError("surprise")
            watch(state)
        self.driver._phase_of = fail
        self.phase(None)
        self.assertIn("stop", self.actions())
        self.assertEqual((self.fake.state, self.driver.outcome[0]), ("P_FINISH", "stopped"))

    def test_a_web_page_cannot_use_the_port(self):
        self.link.close()
        body = "\x18$T=20\n" + SQUARE
        for start in ("POST / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n", "GET /!?\x18 HTTP/1.1\r\n\r\n", "\x16\x03\x01!!"):
            with self.subTest(start):
                time.sleep(.3)
                link = self.connect()
                for piece in (start[:2], start[2:] + body):     # also when it arrives in parts
                    try:
                        link.sendall(piece.encode("latin-1"))
                    except OSError:
                        pass
                    time.sleep(.1)
                data = b""
                try:
                    while part := link.recv(4096):
                        data += part
                except (ConnectionResetError, ConnectionAbortedError):
                    pass  # Platforms report a rejected socket differently.
                finally:
                    link.close()
                self.assertNotIn(b"ok", data)
        self.assertIsNone(self.driver.thickness)
        self.assertEqual((self.fake.log, self.driver.busy), ([], False))

    def test_start_works_after_a_refused_frame(self):
        self.driver.set_thickness(3)
        self.driver.submit(SQUARE, source="dashboard")
        self.phase("waiting")
        self.send(self.LIGHTBURN_FRAME)
        self.until("error: NOT SENT")
        self.driver.stop()
        self.phase(None)
        self.fake.state = "P_IDLE"
        time.sleep(.6)
        self.send(SQUARE)
        self.until("press the button on the Laserbox to start")

    def test_only_working_counts_as_running(self):
        self.begin()
        self.fake.state = "P_NONE"
        time.sleep(.2)
        self.assertEqual(self.driver.phase, "waiting")
        self.fake.state = "P_IDLE"
        self.until("cancelled at the Laserbox")
        self.begin()                                # as seen on the machine on 29 December
        for state in ("P_WORKING", "P_NONE"):
            self.fake.state = state
            self.phase("running")
        self.fake.state = "P_FINISH"
        self.until("has ended.]\r\nok")

    def test_power_loss_is_not_a_finished_job(self):
        self.begin()
        self.fake.state = "P_WORKING"
        self.phase("running")
        self.fake.state = "P_IDLE"
        reply = self.until("help]")
        self.assertIn("did not say whether the job finished", reply)
        self.assertNotIn("ok\r\n", reply)
        self.assertEqual(self.driver.outcome[0], "unknown")

    def test_disconnect_cancels_a_job_in_long_preparation(self):
        upload = self.driver.machine.upload

        def slow(job):
            upload(job)
            self.fake.state = "P_ONLINE_BEGIN"
        self.driver.machine.upload = slow
        self.send("$T=3\n" + SQUARE)
        self.phase("preparing")
        time.sleep(12 * self.driver.poll)
        self.assertEqual(self.driver.phase, "preparing")
        self.link.close()
        self.phase(None)
        self.assertIn("stop", self.actions())

    def test_the_rest_of_a_stalled_job_is_swallowed(self):
        self.send("$T=3\n" + HEAD + "G0 X10Y10\nG1 X30S600F900\n")
        self.until("Incomplete job discarded", 13)
        self.send("G1 X10\nG90\nM4\nG0 X200Y200\nG1 X210S700F600\nM5\nM2\n")
        time.sleep(.5)
        self.assertEqual((self.fake.log, self.driver.busy), ([], False))
        self.begin()

    def test_thickness_is_read_once_per_job(self):
        self.driver.set_thickness(3)

        def slow(*args, **kw):
            self.driver.set_thickness(10)
            return convert(*args, **kw)
        with patch.object(live, "convert", slow):
            self.driver.submit(SQUARE)
        self.phase("waiting")
        self.assertIn("G0 Z-18.00", self.fake.jobs[0])
        self.assertEqual(self.driver.record["thickness_mm"], 3)

    def test_start_code_is_void_after_any_doubt(self):
        self.sensors()
        self.driver.gate.countdown = .1
        for doubt in ("other state", "lost contact"):
            with self.subTest(doubt):
                self.fake.state = "P_IDLE"
                self.begin()
                real = self.driver.machine._call
                if doubt == "other state":
                    self.fake.state = "P_ONLINE_BEGIN"
                else:
                    self.driver.machine._call = lambda *a, **k: (_ for _ in ()).throw(live.Offline("off"))
                time.sleep(.2)
                self.driver.machine._call, self.fake.state = real, "P_ONLINE_READY_WORK"
                time.sleep(.2)
                self.send(f"$ARM\n$START={self.driver.job_id}\n")
                self.until("only be started with the button")
                self.send("\x18")
                self.phase(None)
        self.assertNotIn("start", self.actions())

    def test_no_start_request_exists(self):
        import inspect, laserbox.live as live
        source = inspect.getsource(live)
        self.assertNotRegex(source, r"action=start|simulate_|cnc/cmd")

    def test_questions_during_a_job_are_answered_without_an_ok(self):
        self.begin()
        self.send("$LB\n$T\n$AIR=OFF\n$J=G91X5F600\n$30=5\n")
        reply = self.until("Not possible during a job")
        for text in ("Laserbox online", "Material thickness 3 mm", "not to the present one", "not started yet"):
            self.assertIn(text, reply)
        self.assertNotRegex(reply, r"(?m)^(ok|error)")
        self.fake.state = "P_WORKING"
        self.phase("running")
        self.fake.state = "P_FINISH"
        self.until("has ended.]\r\n" + "ok\r\n" * 6)

    def test_air_choice(self):
        self.send("$AIR\n")
        self.until("Air assist is AUTO")
        for choice, job, air in (("AUTO", SQUARE, "on"), ("OFF", SQUARE, "off"), ("ON", SQUARE.replace("M8", "M9"), "on"),
                                 ("AUTO", SQUARE.replace("M8", "M9"), "off")):
            with self.subTest(choice, air=air):
                self.fake.state = "P_IDLE"
                self.send(f"$AIR={choice}\n$T=3\n{job}")
                self.until("air assist " + air)
                self.phase("waiting")
                self.assertEqual("M15 S0" in self.fake.jobs[-1], air == "off")
                self.assertEqual(self.driver.record["air"], air)
                self.send("\x18")
                self.phase(None)
        self.send("$AIR=MAYBE\n")
        self.until("error:3")

    def test_fast_options_are_off_until_chosen_and_survive_a_restart(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "driver-choices.json"
        self.driver.load_choices(path)
        asked = []

        def spy(*args, **kw):
            asked.append(kw)
            return convert(*args, **kw)
        with patch.object(live, "convert", spy):
            for choice, on in ((None, False), ("1", True), ("0", False), ("1", True)):
                self.fake.state = "P_IDLE"
                self.send("$FAST" + (f"={choice}" if choice else "") + "\n$T=3\n" + SQUARE)
                reply = self.until("press the button on the Laserbox to start")
                self.assertIn("Fast options are " + ("ON" if on else "OFF"), reply)
                self.assertEqual("fast options on]" in reply, on)
                self.assertEqual([asked[-1][k] for k in ("fast_travel", "fast_gaps", "trim_overscan")], [on] * 3)
                self.assertIs(asked[-1]["air_per_layer"], True)
                again = Driver(self.driver.machine)         # as after a restart
                again.load_choices(path)
                self.assertIs(again.fast, on)
                self.send("$FAST\n\x18")
                self.phase(None)
        if os.name != "nt":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        for text in ('{"fast": 1}', '["fast"]', '{"fa'):    # unclear is off
            path.write_text(text)
            again.load_choices(path)
            self.assertIs(again.fast, False)

    def test_a_choice_that_cannot_be_saved_is_said(self):
        # A missing directory may be creatable, especially on Windows runners.
        # Use a regular file as the parent to force the real save path to fail.
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory) / "file"
            parent.write_bytes(b"unchanged")
            self.driver.load_choices(parent / "driver-choices.json")
            self.send("$FAST=1\n")
            self.until("could not be saved and is off after a restart.]\r\nok")
            self.assertEqual(parent.read_bytes(), b"unchanged")
        self.send("$FAST=2\n")
        self.until("error:3")

    def test_refusals_carry_one_sentence_and_the_next_start_works(self):
        self.send(SQUARE)
        reply = self.until("then press Start again.\r\n")
        self.assertIn("\r\nerror: NOT SENT - Set the material thickness first.", reply)
        self.assertNotIn("error:9", reply)
        self.send("G92 X0 Y0\n")
        self.until("error: NOT SENT - A custom origin does not work")
        self.begin()

    def test_large_job_does_not_hold_up_stop(self):
        self.driver.set_thickness(3)
        inside, go = threading.Event(), threading.Event()

        def slow(*args, **kw):
            inside.set()
            go.wait(5)
            return convert(*args, **kw)
        with patch.object(live, "convert", slow):
            self.send(SQUARE)
            inside.wait(3)
            self.send("?")
            self.until("<Hold:0")
            self.send("\x18")
            self.assertNotIn("Not confirmed", self.until("[MSG:Cancelled. Nothing was sent to the Laserbox.]"))
            self.phase(None)
        self.begin()                                # while the first conversion still runs
        self.send("\x18")
        self.phase(None)
        go.set()
        time.sleep(.2)
        self.assertEqual(self.actions().count("upload"), 1)


class CopyTest(unittest.TestCase):
    """The stock copy job, started by the button when no job waits."""

    def rig(self, states, *, busy=False, events=("P_FINISH", "P_OFFLINE_BEGIN")):
        said, stops, states = [], [], list(states)

        class Machine:
            def status(self, timeout=None):
                state = states[0] if len(states) == 1 else states.pop(0)
                if state is None:
                    raise live.Offline("no answer")
                return state, {}

            def stop(self):
                stops.append(1)

        class Events:
            def events(self, since=0):
                return [{"id": n, "code": code, "text": "", "level": "info"}
                        for n, code in enumerate(events, 1) if n > since]

        driver = type("D", (), {"machine": Machine(), "monitor": Events(), "busy": busy,
                                "log": staticmethod(said.append),
                                "say": lambda self, text, code=None, level="info": said.append(text)})()
        quit = threading.Event()
        thread = threading.Thread(target=live.no_copies, args=(driver, quit, .01), daemon=True)
        with patch.object(live.time, "sleep"):
            thread.start(); quit.wait(.15); quit.set(); thread.join(2)
        self.assertFalse(thread.is_alive())
        return len(stops), said

    def test_it_is_stopped_once_and_explained(self):
        stops, said = self.rig(["P_OFFLINE_BEGIN", "P_IDLE"])
        self.assertEqual((stops, len(said)), (1, 1))
        self.assertIn("no job waiting", said[0])

    def test_a_copy_already_running_is_stopped(self):
        self.assertEqual(self.rig(["P_WORKING", "P_WORKING", "P_IDLE"])[0], 2)

    def test_no_answer_still_stops(self):
        self.assertEqual(self.rig([None, "P_IDLE"])[0], 1)

    def test_our_own_running_job_is_never_stopped(self):
        self.assertEqual(self.rig(["P_WORKING"], busy=True), (0, []))
        self.assertEqual(self.rig([None], busy=True)[0], 0)

    def test_a_normal_job_does_not_trigger_it(self):
        self.assertEqual(self.rig(["P_WORKING"], events=("P_ONLINE_READY_WORK", "P_WORKING", "P_FINISH")), (0, []))

    def test_a_copy_that_goes_on_is_reported(self):
        stops, said = self.rig(["P_OFFLINE_BEGIN"])
        self.assertEqual(stops, 20)
        self.assertIn("Open the lid", said[-1])


class FollowTest(Rig):
    """With the head, the lid and the event stream, as main() wires them."""

    def setUp(self):
        for name, value in (("SETTLE", .1), ("RETURN", .3), ("MARGIN", .15)):
            swap = patch.object(live_motion, name, value)
            swap.start()
            self.addCleanup(swap.stop)
        super().setUp()
        self.events = self.watch()
        self.driver.motion = self.motion = live_motion.Motion(self.driver.machine, busy=self.driver.head_busy)
        quit = threading.Event()
        self.addCleanup(quit.set)
        threading.Thread(target=live.follow, args=(self.driver, quit, .03), daemon=True).start()

    def event(self, code, level="info", text="text"):
        self.events.append({"id": len(self.events) + 1, "code": code, "level": level, "text": text})

    def home(self):
        self.send("$MOVE\n")
        self.until("ON for 10 minutes")
        self.send("$H\n")
        self.until("Homing, laser off")
        self.fake.head = "homing"
        threading.Timer(.4, setattr, (self.fake, "head", "normal")).start()
        self.send("?")
        self.until("<Home|FS")
        self.until("ok\r\n")
        self.assertEqual(self.fake.commands, ["$H"])
        self.fake.commands.clear()

    # Real lines: $J from forum topic 180473, the others from 22130, 77732 and 177941.
    JOGS = (("$J=G91G21 X10 Y0 F4000\n", (10, 0)), ("$J=G21 G90 X45 Y10 F1000\n", (45, 10)),
            ("G21 G54\nG91\nG1 X-10 Y0 F6000 S0\nG90\n", (35, 10)),
            ("G21\nG91\nG1 X10 Y5 F6000 S0\nM2\n", (45, 15)),
            ("G21 G54\nG90\nG1 X31.5 Y7.5 F4800 S0\nG90\nM2\n", (31.5, 7.5)),
            ("G21 G54\nG90\nG1 X20 Y7.5 F4800 S0\nG90\nM5\n", (20, 7.5)), ("G90 G0 X0 Y0\n", (0, 0)))

    def test_moves_are_off_until_allowed(self):
        for line in ("$H\n", "$M\n", *(text for text, _ in self.JOGS)):
            with self.subTest(line):
                self.send(line)
                reply = self.until("Console first.\r\n")
                self.assertIn("error: Moving the head is off", reply)
                self.assertLess(reply.count("ok\r\n"), line.count("\n") + 1)
        self.assertEqual((self.fake.commands, self.fake.log), ([], []))

    def test_permission_needs_a_lid_known_to_be_closed(self):
        for change, text in (({"lid_confirmed": False}, "Open and close the lid once"), ({"lid": "open"}, "lid is open"),
                             ({"fresh": False}, "not reporting"), ({"faults": ["Water pump"]}, "Water pump")):
            with self.subTest(text):
                old = {key: self.seen_data[key] for key in change}
                self.seen_data.update(change)
                self.send("$MOVE\n")
                self.until(text)
                self.assertFalse(self.driver.permit.on())
                self.seen_data.update(old)
        for text in ("$MOVE=0", "$MOVE=31"):
            self.send(text + "\n")
            self.until("error: Choose 1 to 30 minutes")

    def test_home_and_every_kind_of_jog(self):
        self.send("?")
        self.until("<Idle|FS:")                     # no position before homing
        self.home()
        for text, (x, y) in self.JOGS:
            with self.subTest(text):
                before = len(self.fake.commands)
                self.send(text)
                reply = ""
                while reply.count("ok\r\n") < text.count("\n"):
                    reply += self.until("ok\r\n")
                self.assertNotIn("error", reply)
                self.assertRegex(self.fake.commands[before], rf"^G0X-?{x:.3f}Y-?{y:.3f}S0F\d+$")
                self.send("?")
                self.until(f"|MPos:{x:.3f},{y:.3f},0.000|")
        self.assertEqual((len(self.fake.commands), self.fake.log), (len(self.JOGS), []))

    def test_quick_jogs_follow_each_other(self):
        self.home()
        self.send("$J=G91X10F6000\n" * 3)
        end = time.monotonic() + 5
        while len(self.fake.commands) < 3:
            self.assertLess(time.monotonic(), end)
            time.sleep(.01)
        self.assertEqual([c.split("Y")[0] for c in self.fake.commands], ["G0X-10.000", "G0X-20.000", "G0X-30.000"])

    def test_a_job_or_frame_is_never_a_move(self):
        for text in (SQUARE, FRAME, self.LIGHTBURN_FRAME):
            with self.subTest(text[:40]):
                self.fake.state = "P_IDLE"
                self.home()
                self.driver.set_thickness(3)
                self.send(text)
                self.until("press the button on the Laserbox to start")
                self.assertFalse(self.driver.permit.on())           # a job ends the permission
                self.send("$J=G91X10F600\n")
                self.until("not started yet")
                self.send("\x18")
                self.phase(None)
        self.assertEqual((self.fake.commands, self.actions().count("upload")), ([], 3))     # and no direct stop

    LIGHTBURN_FRAME = SessionTest.LIGHTBURN_FRAME

    def test_what_ends_the_permission(self):
        for name, act in (("Stop", lambda: self.send("\x18")), ("lid", lambda: self.event("Wx01")),
                          ("lid can no longer", lambda: self.event("sensors_lost", "warning")),
                          ("Switched off", lambda: self.send("$MOVE=OFF\n"))):
            with self.subTest(name):
                self.send("$MOVE\n")
                self.until("ON for 10 minutes")
                act()
                self.until("Moving the head is OFF")
        self.send("$MOVE=5\n")
        self.until("ON for 5 minutes")
        self.link.close()
        end = time.monotonic() + 3
        while self.driver.permit.on():
            self.assertLess(time.monotonic(), end)
            time.sleep(.01)

    def test_lid_stop_and_jog_cancel_halt_a_move(self):
        for name, act, still_on in (("cancel", lambda: self.link.sendall(b"\x85"), True),
                                    ("hold", lambda: self.send("!"), True),
                                    ("Stop", lambda: self.send("\x18"), False),
                                    ("lid", lambda: self.event("Wx01"), False)):
            with self.subTest(name):
                self.home()
                self.send("$J=G91X400F600\n")
                self.until("ok\r\n")
                act()
                end = time.monotonic() + 3
                while self.fake.commands[-1] != "M22S9":
                    self.assertLess(time.monotonic(), end)
                    time.sleep(.01)
                time.sleep(.05)
                self.assertEqual(self.driver.permit.on(), still_on)
                self.send("?")
                self.until("FS:0,0")
                self.assertFalse(self.motion.position().known)
                self.fake.commands.clear()
                self.event("Wx02")
                time.sleep(.5)

    def test_cancel_reaches_jogs_that_were_not_sent_yet(self):
        self.home()
        self.send("$J=G91X400F600\n$J=G91X-5F600\n")
        self.until("ok\r\n")
        self.link.sendall(b"\x85")
        reply = self.until("ok\r\n")
        self.assertNotIn("error", reply)
        self.assertEqual([c[:3] for c in self.fake.commands], ["G0X", "M22"])

    def test_a_job_waits_for_the_returning_head(self):
        self.begin()                                # held since the driver just started
        self.fake.state = "P_WORKING"
        self.phase("running")
        with patch.object(live_motion, "RETURN", 30):
            self.fake.state = "P_FINISH"
            self.until("has ended.]\r\nok")
            self.send(SQUARE)
            self.until("This job is sent as soon as it is at rest")
            self.send("\x18")
            self.phase(None)
            self.assertEqual(self.actions(), ["upload"])
            self.send(SQUARE)
            self.until("as soon as it is at rest")
            self.fake.head = "homing"
            time.sleep(.2)
            self.assertEqual(self.actions(), ["upload"])
            self.fake.head = "normal"
            self.until("press the button on the Laserbox to start")
        self.assertEqual(self.actions(), ["upload", "upload"])

    def test_a_job_is_refused_when_the_head_never_rests(self):
        with patch.object(live_motion, "RETURN", 30), patch.object(live, "HOLD", .3):
            self.send("$T=3\n" + SQUARE)
            self.until("error: NOT SENT - Wait. The head may still be returning")
            self.phase(None)
        self.assertEqual(self.fake.log, [])
        self.begin()

    def test_measure(self):
        asked = []

        def measured(machine, x, y, width, height, *, snapshot=None):
            asked.append((x, y, width, height))
            with self.assertRaises(JobError):
                self.driver.submit(SQUARE)
            return Measurement(3.02, None)
        self.driver.set_thickness(5)
        self.home()
        with patch.object(live, "measure_thickness", measured):
            self.send("$M=100,80\n")
            self.until("Measured 3.02 mm")
            self.assertEqual((asked, self.driver.thickness_from), ([(95, 75, 10, 10)], "measured"))
            self.send("$M=5,80\n")
            self.until("error: Measure at least 15 mm")
        self.assertFalse(self.motion.position().known)

    def test_problems_reach_the_console_once(self):
        self.begin()
        self.fake.state = "P_WORKING"
        self.phase("running")
        for _ in range(3):
            self.event("Qx05_0", "warning", "Airflow is low.")
        self.until("Laserbox: Airflow is low.")
        time.sleep(.3)
        self.event("Qx05_0", "info", "No longer reported")
        self.event("Qx05_0", "warning", "Airflow is low.")
        self.assertEqual(self.until("Laserbox: Airflow is low.").count("Airflow is low"), 1)
        self.assertEqual(self.driver.phase, "running")          # nothing pauses or stops by itself
        self.seen_data["warnings"] = [{"code": "Qx05_0", "text": "Airflow is low."}]
        self.fake.state = "P_FINISH"
        self.until("Check the hose and change the filter.]\r\n[MSG:The Laserbox reports the job has ended")
        self.send("$LB\n")
        self.assertRegex(self.until("Moving is off"), "Airflow is low(?s:.*)Head position not known")

    def test_exhaust_readings_are_said_after_every_job(self):
        for level in ("info", "warning", "warning"):
            self.event("exhaust_readings", level, "Suction was read.")
            self.until("Laserbox: Suction was read.")

    def test_long_log_is_not_asked_for_when_it_could_be_in_the_way(self):
        quiet = self.driver.wants_quiet
        self.assertFalse(quiet())
        with patch.object(self.driver, "measuring", True):
            self.assertTrue(quiet())
        self.home()
        self.send("$J=G91X100F600\n")
        self.until("ok\r\n")
        self.assertTrue(quiet())                            # the head moves
        self.send("\x18")
        time.sleep(.5)
        self.begin()
        self.assertTrue(quiet())                            # waiting for the button
        self.fake.state = "P_WORKING"
        self.phase("running")
        self.assertFalse(quiet())                           # reading during a job is off in the monitor
        self.fake.swallow_stops = 10**6
        self.send("\x18")
        self.until("Not confirmed")
        self.assertTrue(quiet())
        self.fake.swallow_stops = 0
        self.phase(None)
        self.driver.motion = None
        self.assertTrue(quiet())                            # unsure

    def test_cooling_is_shown(self):
        self.seen_data["water"] = {"on": True, "sensed": True, "level": True, "c": 21.0, "age_s": 5.0}
        self.send("$LB\n")
        self.until("[MSG:Water pump on, level or flow signal good, 21.0 C.")

    def test_status_words_without_a_job(self):
        self.seen_data["online"] = False
        self.until("The Laserbox is not answering. Check its power")
        self.send("?")
        self.until("<Alarm|")
        self.seen_data["online"] = True
        self.until("answers again")
        self.send("?")
        self.until("<Idle|")


if __name__ == "__main__":
    unittest.main()
