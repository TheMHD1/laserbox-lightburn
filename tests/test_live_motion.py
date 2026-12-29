"""Head moves and homing against a fake Laserbox. No machine is contacted."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import inspect
import json
import threading
import time
import unittest
from urllib.parse import parse_qs, urlsplit

from laserbox import live_motion
from laserbox.live import Machine
from laserbox.live_motion import (MARGIN, RETURN, SETTLE, HeadBusy, Motion, MotionError, MovePermission, move_line,
                                move_time, read_move)


class Fake:
    def __init__(self):
        self.state, self.head, self.variant = "P_IDLE", "normal", "V_low_ST407"
        self.commands, self.actions, self.log = [], [], []
        self.lose, self.answer = False, {"result": "ok"}
        self.on_request = lambda path: None
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass

            def reply(self, data):
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                fake.log.append(self.path)
                fake.on_request(self.path)
                if self.path.startswith("/system"):
                    data = {"machine_type": "MLP123", "sub_version": fake.variant, "version": {}}
                elif self.path == "/peripherystatus?action=laserhead":
                    return self.reply(fake.head.encode())
                else:
                    data = {"STATUS": fake.state}
                self.reply(json.dumps(data).encode())

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                fake.log.append(self.path)
                url = urlsplit(self.path)
                query = parse_qs(url.query)
                if url.path == "/cnc/cmd":
                    fake.commands.append(query["cmd"][0])
                else:
                    fake.actions.append(query["action"][0])
                fake.on_request(self.path)
                if fake.lose:
                    return self.connection.close()
                self.reply(json.dumps(fake.answer).encode())

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, args=(.02,), daemon=True).start()


class Case(unittest.TestCase):
    def setUp(self):
        self.fake, self.now = Fake(), 100.0
        self.addCleanup(self.fake.http.server_close)
        self.addCleanup(self.fake.http.shutdown)
        machine = Machine("127.0.0.1", self.fake.http.server_port, source=None)
        self.motion = Motion(machine, clock=lambda: self.now)

    def watch(self, seconds, **kw):
        for _ in range(int(seconds)):
            self.now += 1
            place = self.motion.update(**kw)
        return place

    def homed(self):
        self.watch(RETURN + 1)
        self.motion.home()
        self.fake.head = "homing"
        self.watch(2)
        self.fake.head = "normal"
        self.assertTrue(self.watch(SETTLE + 1).known)
        self.fake.commands.clear()

    def refused(self, call, *args, **kw):
        before = len(self.fake.commands), len(self.fake.actions)
        with self.assertRaises(MotionError) as caught:
            call(*args, **kw)
        self.assertEqual((len(self.fake.commands), len(self.fake.actions)), before)
        return str(caught.exception)


class LineTest(unittest.TestCase):
    def test_line_is_dark_absolute_and_negated(self):
        self.assertEqual(move_line(10, 7.5, 3000), "G0X-10.000Y-7.500S0F3000")
        self.assertEqual(move_line(0, 0), "G0X0.000Y0.000S0F2000")
        self.assertEqual(move_line(490, 290, 99999), "G0X-490.000Y-290.000S0F6000")

    def test_refuses_outside_and_nonsense(self):
        for x, y, feed in ((-.02, 0, 100), (490.02, 0, 100), (0, 290.02, 100), (0, -5, 100),
                           (float("nan"), 0, 100), (float("inf"), 0, 100), ("1", 0, 100), (True, 0, 100),
                           (1, 1, 0), (1, 1, -5), (1, 1, float("nan"))):
            with self.subTest(x=x, y=y, feed=feed), self.assertRaises(MotionError):
                move_line(x, y, feed)

    def test_time(self):
        self.assertEqual(move_time(0, 0), 0)
        self.assertAlmostEqual(move_time(100, 0, 3000), 100/50, delta=.12)
        self.assertGreater(move_time(100, 0, 60), 99)

    def test_nothing_forbidden_in_source(self):
        source = inspect.getsource(live_motion)
        self.assertNotRegex(source, r"simulate_|/debug|/mcu|setconfig|M[34]\b")
        self.assertNotRegex(source, r"action=start|/cnc/data\?\w+=(?!stop)|send_start")


class MoveTest(Case):
    def test_home_then_move_then_jog(self):
        self.assertFalse(self.motion.position().known)
        self.homed()
        self.assertEqual((self.motion.position().x, self.motion.position().y), (0, 0))
        seconds = self.motion.move_to(100, 50, path_clear=True, feed=3000)
        self.assertEqual(self.fake.commands, ["G0X-100.000Y-50.000S0F3000"])
        place = self.motion.position()
        self.assertEqual((place.x, place.y, place.known, place.moving), (100, 50, True, True))
        self.refused(self.motion.jog, 1, 0, path_clear=True)        # still moving
        self.watch(seconds + 1)
        self.assertFalse(self.motion.position().moving)
        self.motion.jog(-10, 5, path_clear=True)
        self.assertEqual(self.fake.commands[-1], "G0X-90.000Y-55.000S0F2000")

    def test_every_move_checks_machine_first(self):
        self.homed()
        self.fake.log.clear()
        self.motion.move_to(1, 1, path_clear=True)
        self.assertEqual([p.split("?")[0] for p in self.fake.log],
                         ["/system", "/cnc/status", "/peripherystatus", "/cnc/cmd"])

    def test_path_clear_must_be_said(self):
        self.homed()
        with self.assertRaises(TypeError):
            self.motion.move_to(1, 1)
        for value in (False, None, 1, "yes"):
            self.refused(self.motion.move_to, 1, 1, path_clear=value)

    def test_unknown_position_refused(self):
        self.watch(10)
        self.assertIn("not known", self.refused(self.motion.move_to, 1, 1, path_clear=True))

    def test_bounds(self):
        self.homed()
        self.refused(self.motion.move_to, 491, 0, path_clear=True)
        self.refused(self.motion.jog, -1, 0, path_clear=True)
        self.refused(self.motion.jog, 0, 291, path_clear=True)
        self.motion.jog(490.004, 289.9999, path_clear=True)
        self.assertEqual(self.fake.commands, ["G0X-490.000Y-290.000S0F2000"])

    def test_only_at_idle(self):
        for state in ("P_ONLINE_READY_WORK", "P_WORKING", "P_HUNG", "P_ERROR", "P_NONE", "P_SLEEP", "P_FOCUS"):
            with self.subTest(state=state):
                self.fake.state = "P_IDLE"
                self.homed()
                self.fake.state = state
                self.assertIn(state, self.refused(self.motion.move_to, 1, 1, path_clear=True))
                self.assertFalse(self.motion.position().known)
                self.watch(9)
                self.refused(self.motion.home)
        self.fake.state = "P_FINISH"
        self.homed()
        self.motion.move_to(1, 1, path_clear=True)

    def test_must_settle_first(self):
        self.assertIn("returning", self.refused(self.motion.home))
        self.watch(RETURN - 1)
        self.refused(self.motion.home)
        self.watch(3)
        self.now += 60                       # nobody was looking
        self.refused(self.motion.home)
        self.watch(RETURN + 1)
        self.motion.home()
        self.assertEqual(self.fake.commands, ["$H"])

    def test_wrong_machine(self):
        self.homed()
        self.fake.variant = "V_high_GD407"
        self.refused(self.motion.move_to, 1, 1, path_clear=True)

    def test_lost_reply_drops_position(self):
        self.homed()
        self.fake.lose = True
        with self.assertRaises(MotionError):
            self.motion.move_to(1, 1, path_clear=True)
        self.assertEqual(len(self.fake.commands), 1)        # sent once, not repeated
        self.assertFalse(self.motion.position().known)

    def test_failed_answer_drops_position(self):
        self.homed()
        self.fake.answer = {"result": "failed"}
        with self.assertRaises(MotionError):
            self.motion.move_to(1, 1, path_clear=True)
        self.assertFalse(self.motion.position().known)

    def test_one_command_in_flight(self):
        self.homed()
        inside, go = threading.Event(), threading.Event()

        def hold(path):
            if "/cnc/cmd" in path:
                inside.set()
                go.wait(5)
        self.fake.on_request = hold
        worker = threading.Thread(target=self.motion.move_to, args=(5, 5), kwargs={"path_clear": True})
        worker.start()
        self.assertTrue(inside.wait(5))
        with self.assertRaises(MotionError):
            self.motion.move_to(9, 9, path_clear=True)
        go.set()
        worker.join(5)
        self.assertEqual(self.fake.commands, ["G0X-5.000Y-5.000S0F2000"])

    def test_halt(self):
        self.homed()
        self.assertFalse(self.motion.halt())
        self.assertEqual(self.fake.commands, [])
        self.motion.move_to(400, 200, path_clear=True)
        self.assertTrue(self.motion.halt())
        self.assertEqual(self.fake.commands[-1], "M22S9")
        self.assertFalse(self.motion.position().known)
        self.now += MARGIN
        self.assertIn("not known", self.refused(self.motion.move_to, 1, 1, path_clear=True))
        self.refused(self.motion.home)                      # must settle again
        self.assertFalse(self.watch(20).known)
        self.motion.home()

    def test_last_word_before_sending(self):
        self.homed()
        for call in (lambda **kw: self.motion.move_to(5, 5, path_clear=True, **kw), self.motion.home):
            self.assertIn("Stop", self.refused(call, last=lambda: "Stop was pressed."))
        self.assertTrue(self.motion.position().known)

    def test_halt_that_overtakes_the_move_is_repeated(self):
        self.homed()

        def stop(path):
            if "G0X" in path:
                self.fake.on_request = lambda path: None
                self.motion.halt()                  # may reach the controller before the move does
        self.fake.on_request = stop
        with self.assertRaises(MotionError):
            self.motion.move_to(400, 200, path_clear=True)
        self.assertEqual(self.fake.commands[1:], ["M22S9", "M22S9"])

    def test_halt_during_the_request_wins(self):
        self.homed()

        def stop(path):
            if "G0X" in path:
                self.motion.halt()
        self.fake.on_request = stop
        with self.assertRaises(MotionError):
            self.motion.move_to(400, 200, path_clear=True)
        self.assertFalse(self.motion.position().known)


class HomeTest(Case):
    def test_home_needs_homing_then_steady_normal(self):
        self.watch(RETURN + 1)
        self.motion.home()
        self.assertTrue(self.motion.position().moving)
        self.watch(2)
        self.fake.head = "homing"
        self.watch(20)
        self.fake.head = "normal"
        self.assertFalse(self.watch(1).known)
        self.fake.head = "homing"                           # the machine may home twice
        self.watch(5)
        self.fake.head = "normal"
        self.assertFalse(self.watch(SETTLE).known)
        self.assertTrue(self.watch(1).known)
        self.assertFalse(self.motion.position().moving)

    def test_stale_normal_is_not_a_home(self):
        self.watch(RETURN + 1)
        self.motion.home()
        place = self.watch(30)
        self.assertFalse(place.known or place.moving)
        self.assertIn("not seen", place.note)

    def test_failed_home_is_a_fault(self):
        self.watch(RETURN + 1)
        self.motion.home()
        self.fake.head = "homing"
        self.watch(3)
        self.fake.head = "normal"
        self.watch(1)
        self.fake.state = "P_ERROR"
        place = self.watch(20)
        self.assertFalse(place.known or place.moving)

    def test_home_that_never_ends(self):
        self.watch(RETURN + 1)
        self.motion.home()
        self.fake.head = "homing"
        place = self.watch(130)
        self.assertFalse(place.known or place.moving)

    def test_wait(self):
        self.motion.clock = time.monotonic
        for name in ("SETTLE", "RETURN"):
            self.addCleanup(setattr, live_motion, name, getattr(live_motion, name))
            setattr(live_motion, name, .1)
        self.motion.wait(5, poll=.02)
        self.motion.home()
        self.fake.head = "homing"
        threading.Timer(.2, setattr, (self.fake, "head", "normal")).start()
        self.assertTrue(self.motion.wait(5, poll=.02).known)


class DatumTest(Case):
    def test_position_returns_after_the_job_homes(self):
        self.homed()
        self.motion.claim()
        self.fake.state, self.fake.head = "P_WORKING", "homing"
        self.assertFalse(self.watch(5, state="P_WORKING").known)
        self.motion.release()
        self.fake.state = "P_FINISH"
        self.assertFalse(self.watch(5).known)
        self.refused(self.motion.move_to, 1, 1, path_clear=True)
        self.fake.head = "normal"
        self.assertTrue(self.watch(SETTLE + 1).known)

    def test_job_that_never_started_leaves_it_unknown(self):
        self.homed()
        self.motion.claim()
        self.motion.release()
        self.assertFalse(self.watch(20).known)

    def test_dropped_on_lid_contact_and_foreign_work(self):
        self.homed()
        self.motion.note_event("Wx01\0")
        self.assertFalse(self.motion.position().known)
        self.watch(5)
        self.assertIn("lid", self.refused(self.motion.home))
        self.motion.note_event("Wx02")
        self.homed()
        self.fake.state = "P_WORKING"
        self.assertFalse(self.watch(1).known)
        self.fake.state = "P_IDLE"
        self.homed()
        port, self.motion.machine.port = self.motion.machine.port, 1
        self.assertFalse(self.watch(1).known)
        self.motion.machine.port = port
        self.homed()
        self.motion.note_event("Qx14 2")
        self.assertFalse(self.motion.position().known)


class JogLineTest(Case):
    def test_lightburn_lines(self):
        self.homed()
        for text, sent in (("$J=G91X10Y5F3000", "G0X-10.000Y-5.000S0F3000"),
                           ("$J=G91 G21 Y-5 F9000", "G0X-10.000Y0.000S0F6000"),
                           ("$j=g90x200f600", "G0X-200.000Y0.000S0F600")):
            self.watch(self.motion.jog_line(text, path_clear=True) + 1)
            self.assertEqual(self.fake.commands[-1], sent)

    def test_refused_lines(self):
        self.homed()
        for text in ("$J=G91X10", "$J=X10F100", "$J=G91F100", "$J=G91X1S5F100", "$J=G91X1Z1F100",
                     "$J=G91X1M3F100", "$J=G20G91X1F100", "$J=G53G90X1F100", "$J=G91X-1F100",
                     "$J=G90X491F100", "$J=G91X1F0", "G91X1F100", "$J=", "$J=G1G91X1F100"):
            with self.subTest(text=text):
                self.refused(self.motion.jog_line, text, path_clear=True)


class ReadMoveTest(unittest.TestCase):
    def test_lightburn_moves(self):
        for text, move in (("G21 G54\nG91\nG1 X-10 Y0 F6000 S0\nG90\n", (True, -10, 0, 6000)),
                           ("G21\nG91\nG1 X10 Y0 F6000 S0\nM2\n", (True, 10, 0, 6000)),
                           ("G21 G54\nG90\nG1 X231.5 Y7.5 F4800 S0\nG90\nM5\nM2\n", (False, 231.5, 7.5, 4800)),
                           ("G91 G0 Y5\n", (True, None, 5, None))):
            with self.subTest(text):
                self.assertEqual(read_move(text.encode()), move)

    def test_everything_else(self):
        for text in ("", "G21 G54\nG91\n", "G0 X10\n", "G91\nG1 X10F600\n", "G91\nG1 X10F600S1\n",
                     "G91\nG1 X10F600S0\nG1 X10\n", "G90\nM4\nG0 X1Y1\n", "G90\nM3 S0\nG0 X1Y1\n", "G90\nM8\nG0 X1\n",
                     "G00 G17 G40 G21 G54\nG90\nG0 X1Y1\n", "G21 G90 G94\nG0 X1Y1\n", "G90 G2 X1Y1I1J0S0F5\n",
                     "G91\nX10S0F600\n", "G91 G0 Z5\n", "G91 G0 X1 (note)\n", "G92 X0Y0\n"):
            with self.subTest(text):
                self.assertIsNone(read_move(text.encode()))


class PermissionTest(unittest.TestCase):
    def setUp(self):
        self.now, self.wall, self.why, self.said = 0.0, 0.0, None, []
        self.permit = MovePermission(lambda: self.why, say=self.said.append,
                                     clock=lambda: self.now, wall=lambda: self.wall)

    def test_off_at_first_and_after_its_time_on_either_clock(self):
        self.assertIn("$MOVE", self.permit.refusal())
        for name in ("now", "wall"):                # one of them stands still while a Mac sleeps
            self.permit.allow("me", 10)
            self.assertIsNone(self.permit.refusal())
            setattr(self, name, getattr(self, name) + 601)
            self.assertFalse(self.permit.on())
            self.assertIn("time is up", self.said[-1])

    def test_lid_is_asked_every_time(self):
        self.why = "The lid is open."
        with self.assertRaises(MotionError):
            self.permit.allow("me")
        self.assertFalse(self.permit.on())
        self.why = None
        self.permit.allow("me")
        self.why = "The lid is open."
        self.assertEqual(self.permit.refusal(), self.why)

    def test_lease_and_owner(self):
        self.permit.allow("page", lease=5)
        self.now += 4
        self.permit.touch("someone else")
        self.permit.touch("page")
        self.now += 4
        self.assertTrue(self.permit.on())
        self.assertFalse(self.permit.end("gone", "someone else"))
        self.now += 2
        self.assertFalse(self.permit.on())
        for minutes in (0, 31, -1, float("nan")):
            with self.assertRaises(MotionError):
                self.permit.allow("page", minutes)


class ClaimTest(Case):
    def test_unused_claim_changes_nothing(self):
        self.homed()
        self.motion.move_to(30, 20, path_clear=True)
        self.watch(5)
        self.motion.claim()
        self.motion.release(used=False)
        place = self.motion.position()
        self.assertEqual((place.x, place.y, place.known), (30, 20, True))
        self.motion.claim()                                 # and the next job need not wait
        self.fake.state = "P_WORKING"                       # someone else used the machine meanwhile
        self.watch(1)
        self.motion.release(used=False)
        self.assertFalse(self.motion.position().known)

    def test_only_an_unrested_head_is_worth_waiting_for(self):
        with self.assertRaises(HeadBusy):
            self.motion.claim()
        self.homed()
        self.fake.state = "P_WORKING"
        with self.assertRaises(MotionError) as caught:
            self.motion.claim()
        self.assertNotIsInstance(caught.exception, HeadBusy)

    def test_no_job_while_homing(self):
        self.watch(RETURN + 1)
        self.motion.home()
        self.refused(self.motion.claim)
        self.fake.head = "homing"
        self.watch(2)
        self.refused(self.motion.claim)
        self.fake.head = "normal"
        self.watch(1)
        self.refused(self.motion.claim)               # not settled yet
        self.watch(SETTLE + 1)
        self.motion.claim()

    def test_no_job_during_a_move_or_unseen_homing(self):
        self.homed()
        self.motion.move_to(10, 10, path_clear=True)
        self.refused(self.motion.claim)
        self.watch(SETTLE + 2)
        self.motion.claim()
        self.motion.release()
        self.watch(RETURN + 1)
        self.fake.head = "homing"
        self.refused(self.motion.claim)

    def test_open_lid_stops_moves_but_not_sending(self):
        self.motion.note_event("Wx01")
        self.watch(RETURN + 1)
        self.assertIn("lid", self.refused(self.motion.home))
        self.motion.claim()

    def test_busy_reason_refuses_everything_but_halt(self):
        self.homed()
        why = ["A start is still in progress."]
        self.motion.busy = lambda: why[0]
        for call in (self.motion.home, self.motion.claim,
                     lambda: self.motion.move_to(1, 1, path_clear=True),
                     lambda: self.motion.jog(1, 1, path_clear=True),
                     lambda: self.motion.jog_line("$J=G91X1F500", path_clear=True)):
            self.assertIn("in progress", self.refused(call))
        why[0] = None
        self.motion.move_to(300, 200, path_clear=True)
        why[0] = "A start is still in progress."
        self.assertTrue(self.motion.halt())

    def test_becoming_busy_during_the_last_check(self):
        self.homed()
        why = [None]
        self.motion.busy = lambda: why[0]

        def begin(path):
            if "laserhead" in path:
                why[0] = "Starting."
        self.fake.on_request = begin
        self.assertIn("Starting", self.refused(self.motion.home))

    def test_nothing_moves_until_the_job_has_ended(self):
        self.homed()
        self.motion.claim()
        self.watch(SETTLE + 1)                              # still P_IDLE during the upload
        self.assertIn("busy", self.refused(self.motion.home))
        self.refused(self.motion.move_to, 1, 1, path_clear=True)
        self.refused(self.motion.claim)
        self.motion.release()
        self.refused(self.motion.move_to, 1, 1, path_clear=True)
        self.watch(RETURN + 1)
        self.motion.home()

    def test_head_returning_after_a_job(self):
        self.homed()
        self.motion.claim()
        self.motion.release()
        self.fake.state = "P_FINISH"                        # idle and "normal", yet still travelling
        self.watch(12)
        self.assertIn("returning", self.refused(self.motion.claim))
        self.refused(self.motion.home)
        self.fake.head = "homing"
        self.watch(3)
        self.fake.head = "normal"
        self.watch(1)
        self.refused(self.motion.claim)
        self.assertTrue(self.watch(SETTLE).known)
        self.motion.claim()

    def test_driver_started_just_after_a_job(self):
        for state in ("P_FINISH", "P_IDLE"):                # a stopped job reads P_IDLE at once
            with self.subTest(state):
                self.motion = Motion(self.motion.machine, clock=lambda: self.now)
                self.fake.state = state
                self.watch(SETTLE + 5)
                self.refused(self.motion.claim)
                self.watch(RETURN)
                self.motion.claim()


if __name__ == "__main__":
    unittest.main()
