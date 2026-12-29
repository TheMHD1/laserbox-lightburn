"""Sensor monitor against a fake Laserbox on loopback. No machine is contacted."""
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import random
import re
import socket
import struct
import threading
import time
import unittest
from unittest import mock
from urllib.parse import unquote

from laserbox import live_sensors as ls
from laserbox.connect.device import Offline
from laserbox.live import Machine
from laserbox.live_start import safety_problem


def service(text="", main=1, sub=2):
    body = text.encode()
    return struct.pack("<HIHH", 0, len(body), main, sub) + body


def frame(message, first=0x82):
    size = bytes([len(message)]) if len(message) < 126 else b"\x7e" + struct.pack(">H", len(message))
    return bytes([first]) + size + message


BEAT = frame(service("", 10, 20))


def wait(check, seconds=4.0):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if check():
            return True
        time.sleep(.01)
    return False


class Box:
    """Port 8080 and 8329 on one HTTP server, and the 8081 stream on another."""

    def __init__(self):
        self.status = {"STATUS": "P_IDLE", "WATER_TEMP": "22.3", "CPU_TEMP": "35", "Purifier": "normal"}
        self.replies = {"/getdrawercheck": {"result": "disable"}, "/getfiltercheck": {"result": "enable"},
                        "/getpurifiercheck": {"result": "enable"}, "/getpurifiercontinue": {"result": "20"},
                        "/peripherystatus?action=laserhead": "normal",
                        "/peripherystatus?action=laserworktime": "7200",
                        "/system?action=get_conn_num": "0",
                        "/system?action=cancelautofocus": {"result": "ok"},
                        "/system?action=get_task_number": {
                            "offline_finished_number": 1, "offline_unfinished_number": 2,
                            "online_finished_number": 30, "online_unfinished_number": 4}}
        self.measure, self.measure_delay = {"measure": "3.02", "y": "0.00", "extend": ""}, 0
        self.variant, self.down = "V_low_ST407", False
        self.log, self.log_delay, self.log_missing, self.log_refused = b"", 0, 0, 0
        self.paths, self.clients, self.received, self.accepted = [], [], bytearray(), 0
        self.beating = True
        box = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass

            def answer(self):
                box.paths.append(self.command + " " + self.path)
                if box.down:
                    return self.connection.close()
                if self.path == "/cnc/status":
                    value = box.status
                elif self.path.startswith("/system?action=version"):
                    value = {"machine_type": "MLP123", "sub_version": box.variant,
                             "package_version": "p1", "version": {"rgb": "1"}}
                elif self.path.startswith("/camera?focus="):
                    time.sleep(box.measure_delay)
                    value = box.measure
                elif self.path == ls.LOG_PATH:
                    return self.log()
                elif self.path.startswith("/cnc/cmd"):
                    value = {"result": "ok"}
                else:
                    value = box.replies.get(self.path)
                data = (value if isinstance(value, str) else json.dumps(value)).encode()
                try:
                    self.send_response(200 if value is not None else 404)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

            def log(self):
                """Like the real service: the whole file, with its length."""
                self.send_response(200)
                self.send_header("Content-Length", str(len(box.log) + box.log_missing))
                self.end_headers()
                try:
                    for at in range(0, len(box.log), 8192):
                        self.wfile.write(box.log[at:at + 8192])
                        time.sleep(box.log_delay)
                except OSError:
                    box.log_refused += 1

            do_GET = do_POST = answer

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        self.http_port = self.http.server_address[1]
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.ws_port = self.listener.getsockname()[1]
        for work in (self.http.serve_forever, self.serve, self.beat):
            threading.Thread(target=work, daemon=True).start()

    def serve(self):
        while True:
            try:
                link, _ = self.listener.accept()
            except OSError:
                return
            try:
                head = b""
                while b"\r\n\r\n" not in head and len(head) < 16384:
                    part = link.recv(4096)
                    if not part:
                        break
                    head += part
                key = re.search(rb"Sec-WebSocket-Key: (\S+)", head)
                if key is None or b"\r\n\r\n" not in head:
                    link.close()
                    continue
                accept = base64.b64encode(hashlib.sha1(key[1] + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
                # The first heartbeat shares a packet with the handshake answer.
                link.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                             b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n" + BEAT)
            except OSError:
                link.close()
                continue
            self.accepted += 1
            self.clients.append(link)
            threading.Thread(target=self.listen, args=(link,), daemon=True).start()

    def listen(self, link):
        """Everything a client sends after the handshake lands in self.received."""
        try:
            while data := link.recv(4096):
                self.received += data
        except OSError:
            pass

    def beat(self):
        while self.listener.fileno() != -1:
            if self.beating:
                self.send(BEAT)
            time.sleep(.05)

    def send(self, data):
        for link in list(self.clients):
            try:
                link.sendall(data)
            except OSError:
                pass

    def say(self, *texts):
        for text in texts:
            self.send(frame(service(text)))

    def drop(self):
        for link in self.clients:
            try:
                link.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            link.close()
        self.clients = []

    def close(self):
        self.listener.close()
        self.drop()
        self.http.shutdown()
        self.http.server_close()

    def machine(self):
        return Machine("127.0.0.1", self.http_port, None)


class FrameTest(unittest.TestCase):
    def test_every_split_gives_the_same_messages(self):
        long = service("x" * 300)
        data = BEAT + frame(service("Wx01")) + frame(b"ping", 0x89) + frame(long)
        for size in range(1, len(data) + 1, 7):
            reader, found = ls.Frames(), []
            for at in range(0, len(data), size):
                found += reader.feed(data[at:at + size])
            self.assertEqual([ls.decode(m)[2] for m in found], ["", "Wx01", "x" * 300])

    def test_fragments(self):
        message, reader = service("Wx02"), ls.Frames()
        self.assertEqual(reader.feed(frame(message[:5], 0x02) + frame(b"", 0x89)), [])
        self.assertEqual(reader.feed(frame(message[5:], 0x80)), [message])

    def test_bad_frames(self):
        for data in (b"\x82\x84abcd", b"\x82\x7f" + bytes(8), b"\xf2\x00", b"\x88\x00",
                     b"\x80\x01a", b"\x02\x01a\x82\x01b", b"\x83\x00"):
            with self.assertRaises(ls.StreamError):
                ls.Frames().feed(data)

    def test_header(self):
        self.assertEqual(ls.decode(service("Qx01 0\0")), (1, 2, "Qx01 0"))
        for bad in (b"", b"123456789", service("Wx02")[:-1], service("Wx02") + b"x"):
            with self.assertRaises(ValueError):
                ls.decode(bad)


class Clocked(unittest.TestCase):
    """Rules that need no sockets, with clocks moved by hand."""

    def setUp(self):
        self.now, self.day = 100.0, 1000.0
        self.m = ls.Monitor(Machine("127.0.0.1", 1, None),
                            clock=lambda: self.now, wall=lambda: self.day)
        self.m.link, self.m.connects = True, 1

    def tick(self, seconds):
        self.now += seconds
        self.day += seconds

    def say(self, text):
        self.m._frame(service(text))

    def http(self, state="P_IDLE", water="22.3"):
        self.m.machine.status = lambda: (state, {"WATER_TEMP": water, "CPU_TEMP": "35"})
        self.m._read_status()
        return self.m.snapshot()


class RulesTest(Clocked):
    def test_nothing_reported_is_unknown(self):
        snap = self.m.snapshot()
        self.assertEqual(set(snap["sensors"]), set(ls.SENSORS))
        self.assertLessEqual(len(ls.SENSORS), 24)
        self.assertFalse(any(item["known"] for item in snap["sensors"].values()))
        self.assertFalse(snap["fresh"] or snap["online"] or snap["lid_confirmed"])
        self.assertIsNone(snap["lid"])
        self.assertTrue(ls.preflight(snap)["block"])
        self.assertIsNotNone(safety_problem(snap))
        json.dumps(snap)

    def test_lid_needs_an_unbroken_stream(self):
        self.say("Wx02")
        self.assertIsNone(safety_problem(self.m.snapshot()))
        self.tick(5)
        self.assertFalse(self.m.snapshot()["fresh"])
        self.assertFalse(self.m.snapshot()["lid_confirmed"])
        self.say("P_IDLE")                       # frames again, but the gap hid something
        snap = self.m.snapshot()
        self.assertTrue(snap["fresh"])
        self.assertEqual((snap["lid"], snap["lid_confirmed"]), ("closed", False))
        self.assertIsNotNone(safety_problem(snap))
        self.say("Wx02")
        self.assertIsNone(safety_problem(self.m.snapshot()))

    def test_sleeping_mac_breaks_the_stream(self):
        self.say("Wx02")
        self.day += 3600                         # monotonic time stood still
        self.assertFalse(self.m.snapshot()["fresh"])
        self.m._frame(service("", 10, 20))
        self.assertFalse(self.m.snapshot()["lid_confirmed"])

    def test_open_lid_stays_open_after_losing_the_stream(self):
        self.http()
        self.say("Wx01")
        self.m._down("test")
        snap = self.m.snapshot()
        self.assertEqual((snap["lid"], snap["lid_confirmed"]), ("open", False))
        self.assertIn("The lid is open.", ls.preflight(snap)["block"])

    def test_heartbeat_is_not_a_state(self):
        self.m._frame(service("", 10, 20))
        self.assertIsNone(self.m.snapshot()["state"])

    def test_fault_latches_and_clears_only_on_later_normal_states(self):
        self.say("Qx08 0")
        snap = self.http()
        self.assertEqual(snap["faults"], ["The water pump is not working"])
        self.assertEqual(snap["sensors"]["water_pump"]["value"], "fault")
        self.assertIn("fault", safety_problem(snap))
        self.http()
        self.http()
        self.assertTrue(self.m.snapshot()["faults"])
        self.tick(11)
        self.assertEqual(self.http("P_ERROR")["faults"], ["The water pump is not working"])
        self.assertTrue(self.http()["faults"])
        snap = self.http()
        self.assertEqual(snap["faults"], [])
        self.assertFalse(snap["sensors"]["water_pump"]["known"])

    def test_fault_state_without_an_event(self):
        snap = self.http("P_ERROR")
        self.assertEqual(snap["fault_details"][0]["code"], "P_ERROR")
        self.assertTrue(ls.preflight(snap)["block"])

    def test_explicit_clear(self):
        self.say("Qx09 1")
        self.say("Qx09 2")
        snap = self.m.snapshot()
        self.assertEqual((snap["faults"], snap["sensors"]["exhaust_fan"]["value"]), ([], "ok"))

    def test_repeated_warning_is_one_event_and_expires(self):
        for _ in range(5):
            self.say("Qx16")
            self.tick(3)
        self.assertEqual([e["code"] for e in self.m.events()], ["Qx16"])
        self.assertEqual(len(self.m.snapshot()["warnings"]), 1)
        self.tick(61)
        self.assertEqual(self.m.snapshot()["warnings"], [])

    def test_unknown_messages(self):
        self.say("Zz9 <b>\x01\u00e9")
        self.say("Qx77 5")
        self.say("M23 S137")
        snap = self.m.snapshot()
        self.assertEqual(len(snap["warnings"]), 1)
        self.assertEqual(len(snap["faults"]), 2)
        for event in self.m.events():
            self.assertRegex(event["code"], r"^[A-Za-z0-9_]{1,48}$")
            self.assertTrue(event["text"].isascii() and event["text"].isprintable())
        for n in range(100):
            self.say(f"spam {n}")
        self.assertLessEqual(len(self.m.trouble), 40)

    def test_malformed_does_not_refresh(self):
        self.say("Wx02")
        self.tick(5)
        self.m._frame(b"garbage")
        snap = self.m.snapshot()
        self.assertEqual((snap["fresh"], snap["connection"]["malformed"]), (False, 1))

    def test_malformed_drops_the_lid(self):
        self.say("Wx02")
        self.m._frame(service("Wx01")[:-1])      # the lid opened, but unreadable
        snap = self.m.snapshot()
        self.assertEqual((snap["fresh"], snap["lid_confirmed"]), (True, False))
        self.assertIsNotNone(safety_problem(snap))

    def test_ownership_change(self):
        self.http()
        self.say("Wx11 aabbccddeeff")
        snap = self.m.snapshot()
        self.assertTrue(any("Another program" in w for w in ls.preflight(snap)["warn"]))
        self.assertNotIn("aabbcc", json.dumps(snap) + json.dumps(self.m.events()))

    def test_newest_state_wins(self):
        self.say("P_WORKING")
        self.m._state("P_IDLE", self.now - 1)    # an HTTP answer asked for earlier
        self.assertEqual(self.m.snapshot()["state"], "P_WORKING")
        self.tick(1)
        self.assertEqual(self.http()["state"], "P_IDLE")
        self.tick(30)
        snap = self.m.snapshot()
        self.assertEqual((snap["online"], snap["state"]), (False, None))

    def test_water_stand_in_value(self):
        self.assertEqual(self.http(water="25.0")["sensors"]["water_c"]["value"], 25.0)
        self.assertEqual(self.http(water="44.0")["sensors"]["water_c"]["value"], 44.0)
        self.assertFalse(self.http(water="25.0")["sensors"]["water_c"]["known"])
        self.assertFalse(self.http(water="25.0")["sensors"]["water_c"]["known"])
        self.assertTrue(self.http(water="43.9")["sensors"]["water_c"]["known"])
        for bad in ("0.0", "TFF", "nan", None):
            self.assertFalse(self.http(water=bad)["sensors"]["water_c"]["known"])

    def test_event_ids(self):
        for text in ("Wx01", "Wx02", "Wx06"):
            self.say(text)
        self.assertEqual([e["id"] for e in self.m.events()], [1, 2, 3])
        self.assertEqual([e["code"] for e in self.m.events(2)], ["Wx06"])


class ExhaustTest(Clocked):
    def state(self, running=60):
        return ls.exhaust(self.m.snapshot(), running)["state"]

    def test_silence_counts_only_while_running_and_listening(self):
        self.assertEqual(ls.exhaust({})["state"], "unknown")
        self.assertEqual(ls.exhaust(None, 60)["state"], "unknown")
        self.m.link = True
        self.say("P_WORKING")
        self.assertEqual([self.state(None), self.state(5), self.state(60)], ["idle", "checking", "no_problem"])
        self.m._down("gone")
        self.assertEqual(self.state(), "unknown")

    def test_problems_come_first(self):
        for text, want in (("Qx05 0", "low"), ("Qx05 2", "not_connected"), ("Qx09 1", "failed"), ("Qx09 0", "failed")):
            self.say(text)
            self.assertEqual([self.state(), self.state(None)], [want, want], text)

    def test_it_never_claims_flow(self):
        for running in (None, 5, 60):
            text = ls.exhaust({"fresh": True}, running)["text"].lower()
            for word in ("ok", "good", "safe", "working", "normal"):
                self.assertNotIn(word, text)


def stamp(second):
    second %= 86400
    return f"{second // 3600:02}:{second // 60 % 60:02}:{second % 60:02}"


def heard(second, text):
    """One board line in the format of the real log. All values in these tests are invented."""
    return f"[debug] [{stamp(second)}] [uartservice/UartController.cpp +254] Motion Frame say cmd:[50] [{text}]"


def machine_log(end, *, job=(120, 40), run_on=20, speed=lambda s: (4998, 104), blocked=lambda s: 0, first=400,
                senses=(1, 1), air="2.61 1", water="1 1", level=1):
    """The last `first` seconds before `end` on the machine's clock. The job is given in ages."""
    lines = []
    for age in range(first, -1, -1):
        now, on = end - age, job[0] >= age > job[1]
        lines += [heard(now, "motion online."), heard(now, "A:" + (air if on else "0.07 0"))]
        if job[0] >= age > job[1] - run_on:
            since = job[0] - age
            rpm, watts = speed(since) if since > 12 else (400 * since, 6 * since)
            lines.append(heard(now, f"S={rpm},W={watts},A={int(blocked(since))}"))
        if age % 6 == 0:
            lines += [heard(now, "F1:{} 1 F2:{} 1".format(*senses) if on else "F1:0 0 F2:0 0"),
                      heard(now, f"W:{water}"), heard(now, f"S:{level}")]
        if age % 5 == 0:
            lines.append(heard(now, "T:24.88"))
        lines += [f"[error] [{stamp(now)}] [httpdataprocess/HttpDataProcessor.cpp +61] len=90, ptr=GET /secret?ssid=x",
                  "Host: 10.9.8.7:8080", ""]
    return "\n".join(lines).encode() + b"\n"


def parsed(data):
    return [r for r in map(ls.board_line, data.split(b"\n")) if r]


class LogLineTest(unittest.TestCase):
    def test_the_six_kinds(self):
        for text, kind, values in (("F1:1 1 F2:0 1", "fans", (1, 1, 0, 1)), ("S=5412,W=109,A=0", "purifier", (5412, 109, 0)),
                                   ("A:2.07 1", "air", (2.07, 1)), ("W:0 1", "water", (0, 1)), ("S:1", "level", (1,)),
                                   ("T:23.41", "water_c", (23.41,))):
            for end in ("", "\r"):
                self.assertEqual(ls.board_line((heard(3723, text) + end).encode()), (3723, kind, values))

    def test_everything_else_is_dropped(self):
        good = heard(5, "A:2.07 1")
        for line in ("", "Host: 10.9.8.7", good + " x", "x" + good, good[:-1], heard(5, "rgb online. cap:0"),
                     heard(5, "motion online."), heard(5, "F1:1 1"), heard(5, "F1:2 1 F2:1 1"), heard(5, "S=,W=1,A=0"),
                     heard(5, "S=5000,W=100,A=2"), heard(5, "S=-5,W=100,A=0"), heard(5, "A:nan 1"), heard(5, "A:1 1"),
                     heard(5, "T:TFF"), heard(5, "S:12"), heard(5, "W:1 1 1"), good.replace("Uart", "Http"),
                     good.replace("00:00:05", "24:00:05"), good.replace("Motion Frame", "Http Frame"),
                     "[debug] [00:00:05] [a.cpp +1] http recv: " + good):
            self.assertIsNone(ls.board_line(line.encode()), line)
        for junk in (None, 5, "text", [], b"\xff\0" * 50, b"[" * 100000, good.encode() * 2):
            self.assertIsNone(ls.board_line(junk))

    def test_random_damage_never_raises(self):
        line, seed = heard(86399, "S=5412,W=109,A=0").encode(), random.Random(7)
        for _ in range(5000):
            data = bytearray(line)
            for _ in range(seed.randint(1, 4)):
                data[seed.randrange(len(data))] = seed.randrange(256)
            ls.board_line(bytes(data))


class SummaryTest(unittest.TestCase):
    """`started` and `ended` are ages on this computer. The machine's clock is always another one."""

    def test_a_steady_job_in_the_owners_words(self):
        for end in (50000, 30, 86399):           # also a log that runs through midnight
            found = ls.summarise(parsed(machine_log(end)), 118, 38)
            self.assertTrue(found["whole"])
            self.assertEqual(found["fans"][0]["input_zero"], 0)
            self.assertGreater(found["fans"][0]["readings"], 10)
            self.assertEqual((found["purifier"]["first"], found["purifier"]["last"]), ((4998, 104), (4998, 104)))
            self.assertFalse(found["purifier"]["rising"] or found["purifier"]["blocked"] or found["purifier"]["no_power"])
            self.assertEqual((found["air_pump"]["lowest"], found["air_pump"]["low"]), (2.61, 0))
            self.assertEqual(ls._job_readings(found), {"state": "idle", "text":
                             "During the last job both fans were switched on and the purifier ran at 5000 rpm."})
            json.dumps(found)

    def test_rising_speed_is_told(self):
        def climbs(s):
            return 4998 + 6 * s, 86 + s // 4
        found = ls.summarise(parsed(machine_log(5000, speed=climbs)), 118, 38)
        self.assertEqual(found["purifier"]["highest_rpm"], found["purifier"]["last"][0])
        self.assertTrue(found["purifier"]["rising"])
        said = ls._job_readings(found)
        self.assertEqual(said["state"], "idle")
        self.assertIn("sped up to 5590 rpm, still rising. A filling filter or a blocked hose can", said["text"])
        steady = ls.summarise(parsed(machine_log(5000, speed=lambda s: (5394, 108))), 118, 38)
        self.assertIn("sped up to 5390 rpm. A", ls._job_readings(steady)["text"])

    def test_the_boards_own_alarms(self):
        def state(**how):
            return ls._job_readings(ls.summarise(parsed(machine_log(5000, **how)), 118, 38))["state"]
        self.assertEqual(state(blocked=lambda s: s > 60, speed=lambda s: (5796, 110)), "low")
        self.assertEqual(state(speed=lambda s: (0, 3)), "not_connected")
        self.assertEqual(state(speed=lambda s: (4998, 11)), "idle")

    def test_a_fan_input_is_a_reading_not_a_verdict(self):
        found = ls._job_readings(ls.summarise(parsed(machine_log(5000, senses=(1, 0))), 118, 38))
        self.assertEqual(found["state"], "idle")
        self.assertIn("both fans were switched on (sensor input 0 on fan 2)", found["text"])

    def test_a_job_longer_than_the_log(self):
        found = ls.summarise(parsed(machine_log(5000, job=(900, 40), first=300)), 900, 40)
        self.assertFalse(found["whole"])
        self.assertEqual((found["job_s"], found["covered_s"]), (860, 260))
        self.assertTrue(ls._job_readings(found)["text"].startswith("At the end of the last job both fans"))
        self.assertIsNone(ls.summarise(parsed(machine_log(5000, job=(120, 40), first=10)), 118, 38))  # begins too late

    def test_a_job_that_is_not_there(self):
        readings = parsed(machine_log(5000, job=(300, 250)))
        self.assertIsNone(ls.summarise(readings, 100, 30))
        self.assertIsNotNone(ls.summarise(readings, 300, 250))
        for nothing in ([], parsed(b'{"result":"failed"}')):
            self.assertIsNone(ls.summarise(nothing, 100, 30))
        self.assertIsNone(ls.summarise(readings, 30, 30))

    def test_a_clock_that_was_set_ends_the_usable_part(self):
        old, new = machine_log(80000, job=(900, 0), first=200), machine_log(5000, job=(900, 40), first=70)
        for before in (old, machine_log(4980, job=(900, 0), first=200)):       # forward or back
            found = ls.summarise(parsed(before + new), 200, 40)
            self.assertEqual((found["covered_s"], found["whole"]), (30, False))

    def test_a_short_job(self):
        found = ls.summarise(parsed(machine_log(5000, job=(31, 25))), 29, 24)
        self.assertEqual(found["purifier"]["last"], (4998, 104))             # reached in the run-on
        found = ls._job_readings(ls.summarise(parsed(machine_log(5000, job=(31, 25), run_on=2)), 29, 24))
        self.assertIn("had not reached its speed yet", found["text"])

    def test_low_air_pump_readings_are_counted_in_a_row(self):
        readings = [(100 + n, "air", (value, 1)) for n, value in enumerate((1.4, 1.5, 2.0, 1.2, 3.0))]
        self.assertEqual(ls.summarise(readings, 4, 0)["air_pump"],
                         {"readings": 5, "lowest": 1.2, "highest": 3.0, "low": 3, "low_in_a_row": 2})

    def test_every_text_fits_and_claims_nothing(self):
        for whole in (True, False):
            for how in ({}, {"senses": (0, 0)}, {"senses": (0, 0), "speed": lambda s: (5000 + 8 * s, 90)},
                        {"senses": (0, 0), "blocked": lambda s: 1}, {"senses": (0, 0), "speed": lambda s: (0, 0)}):
                found = ls.summarise(parsed(machine_log(5000, **how)), 118, 38)
                for live in (True, False):
                    text = ls._job_readings({**found, "whole": whole}, live)["text"]
                    self.assertLessEqual(len(text), 200, text)
                    self.assertNotRegex(text.lower(), r"\b(ok|okay|good|safe|working|normal|clean)\b")


class LogReadTest(unittest.TestCase):
    def setUp(self):
        self.box = Box()
        self.addCleanup(self.box.close)

    def test_only_board_readings_leave_the_reader(self):
        self.box.log = machine_log(5000)
        readings, at = ls.read_board_log(self.box.machine())
        self.assertEqual(readings, parsed(self.box.log))
        self.assertLessEqual(at, time.monotonic())
        self.assertNotIn("10.9.8.7", repr(readings))
        self.assertEqual(self.box.paths, ["GET " + ls.LOG_PATH])

    def test_limits(self):
        machine = self.box.machine()
        self.box.log = b"x" * 200000                     # no line end at all
        self.assertEqual(ls.read_board_log(machine)[0], [])
        with mock.patch.object(ls, "LOG_MAX", 100000), self.assertRaises(Offline):
            ls.read_board_log(machine)
        self.box.log_delay = .05
        with mock.patch.object(ls, "LOG_SECONDS", .1), self.assertRaises(Offline):
            ls.read_board_log(machine)

    def test_a_cut_answer_is_no_answer(self):
        self.box.log, self.box.log_missing = machine_log(5000), 10
        with self.assertRaises(Offline):
            ls.read_board_log(self.box.machine())

    def test_the_driver_gets_the_port_back(self):
        """The real service has one thread for this port, so Stop must not wait for a long answer."""
        self.box.log, self.box.log_delay = b"x\n" * 600000, .02
        began = time.monotonic()
        with self.assertRaises(ls.Held):
            ls.read_board_log(self.box.machine(), lambda: time.monotonic() - began > .15)
        self.assertLess(time.monotonic() - began, .6)
        self.assertTrue(wait(lambda: self.box.log_refused == 1))               # the machine stops sending
        self.box.paths.clear()
        with self.assertRaises(ls.Held):
            ls.read_board_log(self.box.machine(), lambda: True)
        self.assertEqual(self.box.paths, [])


class JobLogTest(Clocked):
    """When the log is read, with clocks moved by hand and a log written to match them."""

    def setUp(self):
        super().setUp()
        self.reads, self.log = 0, machine_log(5000)

        def read(machine, held, clock):
            self.reads += 1
            if isinstance(self.log, Exception):
                raise self.log
            return parsed(self.log), clock()
        patch = mock.patch.object(ls, "read_board_log", read)
        patch.start()
        self.addCleanup(patch.stop)
        self.m.idle_log_every = None

    def poll(self, state="P_IDLE", seconds=3):
        """One round of the slow thread."""
        self.tick(seconds)
        self.say(state)
        self.http(state)
        if self.m._log_due(state):
            self.m._read_log()
        return self.m.snapshot()

    def job(self, seconds=80):
        self.poll()
        for _ in range(seconds // 4):
            self.poll("P_WORKING", 4)

    def test_one_read_after_the_run_on(self):
        self.job()
        self.poll()
        self.assertEqual(ls.exhaust(self.m.snapshot())["text"], "Exhaust is checked while a job runs.")
        for _ in range(8):
            self.poll()
        self.assertEqual(self.reads, 0)                  # 24 s after the end the purifier has just stopped
        for _ in range(60):
            snap = self.poll()
        self.assertEqual(self.reads, 1)
        self.assertEqual(snap["job_log"]["state"], "ready")
        json.dumps(snap)
        want = "During the last job both fans were switched on and the purifier ran at 5000 rpm."
        self.assertEqual(ls.exhaust(snap), {"state": "idle", "text": want})
        self.assertEqual([(e["level"], e["text"]) for e in self.m.events() if e["code"] == "exhaust_readings"],
                         [("info", want)])
        self.poll("P_ONLINE_READY_WORK")
        self.assertEqual(ls.exhaust(self.m.snapshot())["text"], want)
        self.poll("P_WORKING")                           # a new job starts without the old readings
        self.assertIsNone(self.m.snapshot()["job_log"]["summary"])

    def test_problems_still_come_first(self):
        self.job()
        for _ in range(20):
            self.poll()
        self.say("Qx09 1")
        self.assertEqual(ls.exhaust(self.m.snapshot())["state"], "failed")
        self.m._down("gone")
        self.m.trouble.clear()
        self.assertEqual(ls.exhaust(self.m.snapshot())["state"], "unknown")

    def test_a_blocked_purifier_is_a_warning(self):
        self.log = machine_log(5000, blocked=lambda s: s > 50, speed=lambda s: (5796, 110))
        self.job()
        for _ in range(20):
            snap = self.poll()
        self.assertEqual(ls.exhaust(snap)["state"], "low")
        self.assertEqual(self.m.events()[-1]["level"], "warning")

    def test_failures_end_in_not_available(self):
        self.log = Offline("no")
        self.job()
        for _ in range(110):
            snap = self.poll()
        self.assertEqual((self.reads, snap["job_log"]["state"]), (5, "missing"))        # once a minute, five minutes
        self.assertEqual(ls.exhaust(snap)["state"], "unknown")
        self.log = machine_log(5000, job=(390, 380))     # an answer without this job
        self.job()
        for _ in range(20):
            snap = self.poll()
        self.assertEqual((self.reads, snap["job_log"]["state"]), (6, "missing"))

    def test_the_driver_comes_first(self):
        self.job()
        self.m.hold = lambda: True
        for _ in range(20):
            self.poll()
        self.assertEqual(self.reads, 0)
        self.m.hold = lambda: 1 / 0                      # no answer is no permission
        self.poll()
        self.assertEqual(self.reads, 0)
        self.m.hold = lambda: False
        self.poll()
        self.assertEqual(self.reads, 1)

    def test_never_during_a_job_unless_asked(self):
        self.m.idle_log_every = 60.0
        self.poll()
        self.assertEqual(self.reads, 1)
        for state in ("P_WORKING", "P_HUNG", ls.READY, "P_FOCUS", "P_SLEEP"):
            for _ in range(30):
                self.poll(state, 10)
        self.assertEqual(self.reads, 1)

    def test_during_a_job_at_most_once_a_minute(self):
        self.log = machine_log(5000, job=(300, 0))
        self.m.job_log_every = 1
        self.poll()
        for _ in range(75):
            snap = self.poll("P_WORKING", 4)
        self.assertEqual(self.reads, 5)
        self.m._set("purifier_check", "on", 100)
        self.assertEqual(ls.exhaust(snap, 300), {"state": "no_problem", "text":
                         "Both fans are switched on and the purifier runs at 5000 rpm."})
        self.poll("P_WORKING", 4)
        self.tick(ls.JOB_LOG_FRESH)
        self.m._frame(service("", 10, 20))
        self.assertIn("No fan", ls.exhaust(self.m.snapshot(), 450)["text"])

    def test_a_sleeping_mac_cannot_match_the_wrong_seconds(self):
        self.job()
        self.poll()
        self.day += 3600                                 # monotonic time stood still
        for _ in range(12):
            snap = self.poll()
        self.assertIsNone(snap["job_log"]["summary"])

    def test_a_job_that_was_running_already(self):
        self.poll("P_WORKING")
        for _ in range(20):
            self.poll("P_WORKING", 4)
        for _ in range(12):
            snap = self.poll()
        self.assertFalse(snap["job_log"]["summary"]["whole"])


class CoolingTest(Clocked):
    def read(self, **how):
        self.m.log_read = self.now, self.day
        self.m.water_now = ls._water(parsed(machine_log(5000, **how)))
        self.http()
        return ls.cooling(self.m.snapshot())

    def test_running(self):
        self.assertEqual(self.read(), {"state": "running", "text":
                         "Water pump on, level or flow signal good, 24.9 C. Read 0 s ago."})
        self.tick(20)
        self.http()
        self.assertIn("Read 20 s ago.", ls.cooling(self.m.snapshot())["text"])

    def test_old_is_unknown(self):
        self.read()
        self.tick(ls.COOLING_FRESH + 1)
        self.http()
        self.assertEqual(ls.cooling(self.m.snapshot()),
                         {"state": "unknown", "text": "Water pump unknown. The last reading is 3 min old."})
        self.say("P_WORKING")
        self.http("P_WORKING")
        self.assertEqual(ls.cooling(self.m.snapshot())["text"], "Water pump unknown. It is not read during a job. "
                         "The Laserbox reports no water fault.")
        self.read()
        self.day += 3600                                 # the Mac slept
        self.http()
        self.assertEqual(ls.cooling(self.m.snapshot())["state"], "unknown")

    def test_nothing_known(self):
        for data in (None, {}, [], {"online": True}, {"online": True, "water": 5}):
            self.assertEqual(ls.cooling(data)["state"], "unknown")
        self.read()
        self.tick(30)                                    # switched off: no HTTP answer
        self.assertIn("not answering", ls.cooling(self.m.snapshot())["text"])

    def test_the_input_is_the_first_number(self):
        for water, state, word in (("0 1", "problem", "switched on but its signal is missing"), ("0 0", "off", "pump off"),
                                   ("1 0", "problem", "switched off but still")):
            found = self.read(water=water)
            self.assertEqual(found["state"], state)
            self.assertIn(word, found["text"])
        self.assertEqual(self.read(level=0)["state"], "problem")

    def test_missing_lines_are_unknown(self):
        lines = parsed(machine_log(5000))
        for kind in ("water", "level", "water_c"):
            self.assertIsNone(ls._water([r for r in lines if r[1] != kind]))
            self.assertIsNone(ls._water([r for r in lines if r[1] != kind or r[0] < 4970]))

    def test_a_fault_comes_first(self):
        self.read()
        self.say("Qx08 0")
        self.http()
        self.assertEqual(ls.cooling(self.m.snapshot()), {"state": "failed", "text": "The water pump is not working."})


class PreflightTest(Clocked):
    def good(self, **readings):
        self.say("Wx02")
        for name, value in {"purifier_check": "on", "other_programs": 0, **readings}.items():
            self.m._set(name, value, 100)
        return self.http(readings.get("state", "P_IDLE"), readings.get("water", "22.3"))

    def test_good(self):
        self.assertEqual(ls.preflight(self.good()), {"block": [], "warn": []})

    def test_water_limits(self):
        for water, blocked in (("3.9", 1), ("4.0", 0), ("45.0", 0), ("45.1", 1)):
            self.assertEqual(len(ls.preflight(self.good(water=water))["block"]), blocked, water)
        result = ls.preflight(self.good(water="TFF"))
        self.assertEqual(result["block"], [])
        self.assertIn("The water temperature is unknown.", result["warn"])

    def test_states(self):
        for state in ("P_WORKING", "P_HUNG", ls.READY, "P_SLEEP", "P_ERROR", "P_NONE", "P_NEW_THING"):
            self.assertTrue(ls.preflight(self.good(state=state))["block"], state)
        self.assertEqual(ls.preflight(self.good(state="P_FINISH"))["block"], [])

    def test_unknown_lid_warns(self):
        self.good()
        self.m._down("test")
        result = ls.preflight(self.m.snapshot())
        self.assertEqual(result["block"], [])
        self.assertEqual(len(result["warn"]), 2)

    def test_purifier(self):
        self.good()
        self.say("Qx05 2")
        self.assertEqual(len(ls.preflight(self.m.snapshot())["block"]), 1)
        self.m._set("purifier_check", "off", 100)
        result = ls.preflight(self.m.snapshot())
        self.assertEqual((len(result["block"]), len(result["warn"])), (0, 2))

    def test_other_program(self):
        self.assertEqual(len(ls.preflight(self.good(other_programs=1))["warn"]), 1)

    def test_junk_blocks(self):
        for junk in (None, {}, [], {"online": True, "state": "P_IDLE"}, {"sensors": 3}):
            self.assertTrue(ls.preflight(junk)["block"])


class LiveTest(unittest.TestCase):
    def setUp(self):
        self.box = Box()
        self.addCleanup(self.box.close)
        self.m = ls.Monitor(self.box.machine(), ws_host="127.0.0.1", ws_port=self.box.ws_port,
                            poll=.05, slow=.2, rare=.2, backoff=(.05, .2))
        self.addCleanup(self.m.stop)

    def up(self):
        self.m.start()
        self.assertTrue(wait(lambda: self.m.snapshot()["fresh"] and self.m.snapshot()["online"]))

    def test_reads_everything_and_sends_nothing(self):
        self.up()
        self.box.say("Wx01", "Wx02")
        self.assertTrue(wait(lambda: self.m.snapshot()["lid_confirmed"]
                             and self.m.snapshot()["sensors"]["jobs_finished"]["known"]))
        snap = self.m.snapshot()
        value = {k: v["value"] for k, v in snap["sensors"].items()}
        self.assertEqual((value["water_c"], value["cpu_c"], value["laser_hours"], value["head"]),
                         (22.3, 35.0, 2.0, "normal"))
        self.assertEqual((value["jobs_finished"], value["jobs_unfinished"], value["purifier_run_on_s"]),
                         (31, 6, 20))
        self.assertEqual((value["drawer_check"], value["filter_check"], value["purifier_check"]),
                         ("off", "on", "on"))
        self.assertIsNone(value["drawer"])
        self.assertIsNone(value["purifier"])     # the fixed "normal" text is not evidence
        self.assertEqual(snap["versions"]["package"], "p1")
        self.box.send(frame(b"are you there", 0x89))
        time.sleep(.1)
        self.m.stop()
        time.sleep(.1)
        self.assertEqual(bytes(self.box.received), b"")
        paths = {unquote(p) for p in self.box.paths}
        self.assertTrue(all(p.startswith("GET ") for p in paths))
        self.assertFalse([p for p in paths if re.search("systemworktime|simulate|start|=set|/set|snap", p)])

    def test_partial_and_joined_frames(self):
        self.box.beating = False
        self.up()
        for byte in frame(service("Wx01")):
            self.box.send(bytes([byte]))
            time.sleep(.001)
        self.assertTrue(wait(lambda: self.m.snapshot()["lid"] == "open"))
        self.box.send(frame(service("Wx02")) + BEAT + frame(service("P_WORKING"))[:7])
        self.assertTrue(wait(lambda: self.m.snapshot()["lid"] == "closed"))
        self.box.send(frame(service("P_WORKING"))[7:])
        self.assertTrue(wait(lambda: "P_WORKING" in [e["code"] for e in self.m.events()]))

    def test_reconnects_quietly_and_forgets_the_lid(self):
        self.up()
        self.box.say("Wx02")
        self.assertTrue(wait(lambda: self.m.snapshot()["lid_confirmed"]))
        self.box.drop()
        self.assertTrue(wait(lambda: self.box.accepted == 2 and self.m.snapshot()["fresh"]))
        self.assertFalse(self.m.snapshot()["lid_confirmed"])
        self.box.down = True                     # machine off: many attempts, one message
        self.box.drop()
        time.sleep(.6)
        self.assertFalse(self.m.snapshot()["fresh"])
        codes = [e["code"] for e in self.m.events()]
        self.assertEqual((codes.count("sensors_lost"), codes.count("sensors_back")), (2, 1))

    def test_malformed_and_broken_streams(self):
        self.up()
        self.box.say("Wx02")
        self.assertTrue(wait(lambda: self.m.snapshot()["lid_confirmed"]))
        self.box.send(frame(b"not a service message"))
        self.assertTrue(wait(lambda: not self.m.snapshot()["lid_confirmed"]))
        self.assertTrue(self.m.snapshot()["fresh"])
        self.box.say("Wx02")
        self.assertTrue(wait(lambda: self.m.snapshot()["lid_confirmed"]))
        self.box.send(b"\xff\xff\xff\xff")       # not WebSocket at all: start over
        self.assertTrue(wait(lambda: self.box.accepted == 2 and self.m.snapshot()["fresh"]))
        self.assertFalse(self.m.snapshot()["lid_confirmed"])

    def test_silent_stream_goes_stale_then_reconnects(self):
        old, ls.FRESH = ls.FRESH, .2
        self.addCleanup(setattr, ls, "FRESH", old)
        self.up()
        self.box.say("Wx02")
        self.assertTrue(wait(lambda: self.m.snapshot()["lid_confirmed"]))
        self.box.beating = False                 # still connected, no data
        self.assertTrue(wait(lambda: not self.m.snapshot()["fresh"]))
        self.assertFalse(self.m.snapshot()["lid_confirmed"])
        self.assertTrue(wait(lambda: self.box.accepted >= 2))
        self.box.beating = True
        self.assertTrue(wait(lambda: self.m.snapshot()["fresh"]))
        self.assertFalse(self.m.snapshot()["lid_confirmed"])

    def test_snapshot_is_cached_and_thread_safe(self):
        self.up()
        me, errors, stop = threading.Thread, [], time.monotonic() + .5
        callers, real = set(), self.m.machine._call

        def call(*args, **more):
            callers.add(threading.current_thread().name)
            return real(*args, **more)
        self.m.machine._call = call

        def read():
            try:
                while time.monotonic() < stop:
                    json.dumps([self.m.snapshot(), self.m.events()])
            except Exception as exc:
                errors.append(exc)
        readers = [me(target=read, name="reader") for _ in range(6)]
        for thread in readers:
            thread.start()
        while time.monotonic() < stop:
            self.box.say("Wx01", "Wx02", "Qx05 0")
            time.sleep(.005)
        for thread in readers:
            thread.join()
        self.assertEqual(errors, [])
        self.assertNotIn("reader", callers)

    def test_offline_becomes_unknown(self):
        self.up()
        self.box.down = True
        self.assertTrue(wait(lambda: not self.m.snapshot()["online"], 6))
        self.assertIn("not answering", ls.preflight(self.m.snapshot())["block"][0])

    def test_wrong_machine_gets_no_stream(self):
        self.box.variant = "other"
        self.m.start()
        time.sleep(.3)
        self.assertEqual(self.box.accepted, 0)
        self.assertFalse(self.m.snapshot()["fresh"])

    def test_slow_reads_stop_during_a_job(self):
        self.box.status["STATUS"] = "P_WORKING"
        self.up()
        time.sleep(.4)
        self.assertFalse([p for p in self.box.paths if "/get" in p or "periphery" in p])

    def test_start_twice_and_stop(self):
        self.up()
        threads = list(self.m.threads)
        self.m.start()
        self.assertEqual(self.m.threads, threads)
        self.m.stop()
        self.assertFalse(any(t.is_alive() for t in threads))
        self.assertFalse(self.m.snapshot()["fresh"])
        self.up()


class ActiveTest(unittest.TestCase):
    def setUp(self):
        self.box = Box()
        self.addCleanup(self.box.close)
        self.machine = self.box.machine()

    def measure(self, *area, **more):
        more = {"camera_port": self.box.http_port, "timeout": 2, "settle": .1, "poll": .02, **more}
        return ls.measure_thickness(self.machine, *(area or (100, 50, 40, 20)), **more)

    def sent(self):
        return [p for p in self.box.paths if "/camera" in p]

    def test_value(self):
        self.assertEqual(self.measure()[:2], (3.02, None))
        self.assertEqual(self.sent(), ["GET /camera?focus=100.00,50.00,40.00,20.00"])

    def test_refused_before_any_motion(self):
        nan = float("nan")
        for area in ((-1, 0, 5, 5), (480, 0, 20, 5), (0, 285, 5, 10), (0, 0, 0, 5), (nan, 0, 5, 5), ("a", 0, 1, 1)):
            self.assertIsNone(self.measure(*area).mm)
        self.assertIn("lid", self.measure(snapshot={"lid": "open"}).reason)
        self.assertIn("fault", self.measure(snapshot={"faults": ["x"]}).reason)
        self.box.replies["/peripherystatus?action=laserhead"] = "homing"
        self.assertIn("head", self.measure().reason)
        self.box.status["STATUS"] = "P_WORKING"
        self.assertIn("not idle", self.measure().reason)
        self.box.down = True
        self.assertIsNone(self.measure().mm)
        self.assertEqual(self.sent(), [])

    def test_bad_answers(self):
        for answer in ({"error": "get_material_thick failed!"}, {"error": ""}, {"error": "gap open"}, [], "",
                       {"measure": "nan"}, {"measure": "0.00"}, {"measure": "-0.50"}, {"measure": "20.10"},
                       {"measure": None}, {"measure": True}):
            self.box.measure = answer
            result = self.measure()
            self.assertIsNone(result.mm, answer)
            self.assertTrue(result.reason)

    def test_timeout_cancels_and_says_it_may_move(self):
        self.box.measure_delay = .5
        result = self.measure(timeout=.1)
        self.assertEqual((result.mm, result.moving), (None, True))
        self.assertIn("GET /system?action=cancelautofocus", self.box.paths)

    def test_not_idle_afterwards(self):
        real, answers = self.machine.status, iter([("P_IDLE", {})])
        self.machine.status = lambda: next(answers, ("P_WORKING", {}))
        result = self.measure()
        self.assertEqual((result.mm, result.moving), (None, True))
        self.assertIn("3.02", result.reason)
        self.machine.status = real

    def test_one_at_a_time(self):
        self.box.measure_delay = .3
        first = []
        thread = threading.Thread(target=lambda: first.append(self.measure()))
        thread.start()
        self.assertTrue(wait(self.sent))
        self.assertIn("already", self.measure().reason)
        thread.join()
        self.assertEqual(first[0].mm, 3.02)
        self.assertEqual(len(self.sent()), 1)

    def test_bed_light(self):
        ls.set_bed_light(self.machine, True)
        ls.set_bed_light(self.machine, False)
        self.assertEqual([p for p in self.box.paths if p.startswith("POST")],
                         ["POST /cnc/cmd?cmd=M13%20S255%20S255", "POST /cnc/cmd?cmd=M13%20S0%20S0"])
        self.box.status["STATUS"] = "P_WORKING"
        with self.assertRaises(Offline):
            ls.set_bed_light(self.machine, True)

    def test_no_forbidden_route_in_the_module(self):
        source = Path(ls.__file__).read_text()
        for word in ("action=start", "simulate", "/set", "action=systemworktime", "mcu", "M11", "M18"):
            self.assertNotIn(word, source)


if __name__ == "__main__":
    unittest.main()
