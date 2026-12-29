"""A simulated Laserbox on this computer, for `laserbox demo` and for the tests.

It speaks like the real machine as far as this driver uses it: commands and job upload,
the event stream, a camera picture, the lid, the button, sleep, faults and the stock
copier mode. It listens only on 127.0.0.1. No real machine is ever contacted.

    python -m laserbox.fake --port-base 20100

Then start any part of this program with LASERBOX_SIMULATOR=20100. The three ports are
the base (commands), base + 1 (events) and base + 2 (camera). The behaviour was written
from what one real machine did. It proves nothing about other machines.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import math
import random
import re
import socket
import struct
import sys
import threading
import time
from urllib.parse import parse_qs, urlsplit
import zipfile

from .connect.device import OwnPort
from .profiles import TESTED_MOTION, TESTED_SERVICE

IDLE = ("P_IDLE", "P_FINISH")
SIZE = (2592, 1944)
HELP = ("button, lid open, lid close, wake, sleep, offline SECONDS, fault Qx08 0, slow SECONDS, damaged on, "
        "damaged off, stops ignored, stops obeyed, status, quit")


def grid():
    """A made-up camera grid. The real one is measured in the factory for each machine."""
    return {"type": "second", "focus": 3,
            "points": [[{"x": 200 + 40 * i, "y": 300 + 40 * j} for i in range(50)] for j in range(30)]}


def grey_jpeg(width=SIZE[0], height=SIZE[1]):
    """A plain grey JPEG without any imaging library: two code tables with one code each."""
    def part(marker, body):
        return bytes((255, marker)) + struct.pack(">H", len(body) + 2) + body
    blocks = math.ceil(width / 8) * math.ceil(height / 8)
    one_code = bytes([1] + 15 * [0]) + b"\0"                 # the only code is a single 0 bit
    return (b"\xff\xd8" + part(0xE0, b"JFIF\0\1\1\0\0\1\0\1\0\0") + part(0xDB, b"\0" + 64 * b"\x10")
            + part(0xC0, struct.pack(">BHHB", 8, height, width, 1) + b"\1\x11\0")
            + part(0xC4, b"\0" + one_code) + part(0xC4, b"\x10" + one_code)
            + part(0xDA, b"\1\1\0\0\x3f\0") + bytes(blocks // 4) + b"\0\xff\xd9")


def bed_jpeg(marks=()):
    """A picture of an empty bed with the marks of earlier jobs, or plain grey without Pillow.

    `marks` are lines (x0, y0, x1, y1) in bed millimetres from the top left.
    """
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return grey_jpeg()
    picture = Image.new("RGB", SIZE, "#1b2429")
    draw = ImageDraw.Draw(picture)

    def spot(x, y):                          # the camera sees the bed turned by half a turn
        return 200 + 4 * (490 - x), 300 + 4 * (290 - y)
    draw.rectangle((*spot(490, 290), *spot(0, 0)), fill="#39464c")
    for x in range(0, 491, 10):
        draw.line((*spot(x, 0), *spot(x, 290)), fill="#4a5960", width=2)
    for y in range(0, 291, 10):
        draw.line((*spot(0, y), *spot(490, y)), fill="#4a5960", width=2)
    draw.rectangle((*spot(420, 250), *spot(70, 40)), fill="#d9b783")
    for x0, y0, x1, y1 in marks:
        draw.line((*spot(x0, y0), *spot(x1, y1)), fill="#4b2e16", width=3)
    out = BytesIO()
    picture.save(out, "JPEG", quality=85)
    return out.getvalue()


def read_job(gcode):
    """(seconds, lines with the laser on) of a converted job."""
    x = y = z = feed = power = 0.0
    seconds, marks = 0.0, []
    for line in gcode.splitlines():
        words = {k: float(v) for k, v in re.findall(r"([A-Z])(-?[0-9.]+)", line)}
        if words.get("G") not in (0.0, 1.0):
            continue
        feed, power = words.get("F", feed), words.get("S", power)
        nx, ny, nz = -words["X"] if "X" in words else x, -words["Y"] if "Y" in words else y, words.get("Z", z)
        seconds += max(math.hypot(nx - x, ny - y) * 60 / max(feed, 60), abs(nz - z) / 4)
        if words["G"] == 1 and power > 0 and (nx, ny) != (x, y):
            marks.append((x, y, nx, ny))
        x, y, z = nx, ny, nz
    return seconds, marks


class Fake:
    """Use it as a context manager, or start() and close().

    The owner's part: press(), open_lid(), close_lid(), sleep(), wake().
    Trouble, set at any time: offline, slow (seconds before each answer), drip (seconds
    between the bytes of an answer), damaged, ignore_stops, refuse_upload, lose_reply,
    serial, variant, service, and fault("Qx08 0").
    To look at: state, jobs (converted G-code), log (requests that change something).
    """

    def __init__(self, port_base=None, *, serial="MLPSIMULATED0001", variant="V_low_ST407",
                 service=TESTED_SERVICE, pace=1.0, prepare=.5, copy_wait=6.0, auto_button=None):
        self.serial, self.variant, self.service = serial, variant, service
        self.pace = pace                     # 10 makes jobs, homing and waits ten times as fast
        self.prepare, self.copy_wait, self.auto_button = prepare, copy_wait, auto_button
        self.address, self.points = "192.168.1.50", json.dumps(grid()).encode()
        self.offline = self.damaged = self.ignore_stops = self.refuse_upload = self.lose_reply = False
        self.slow = self.drip = 0.0
        self.state, self.lid, self.water, self.level = "P_IDLE", "closed", 21.3, 1
        self.jobs, self.log, self.marks, self.worked = [], [], [], []
        self.gcode, self.length, self.done, self.running_at, self.copying = "", 0.0, 0.0, None, False
        self.homing = self.homed = 0.0       # clock times between which the head homes
        self.lock, self.quit = threading.RLock(), threading.Event()
        self.clients = []
        self.turn = 0                        # goes up with every new job, so that old timers do nothing
        self.picture = None, b""
        for _ in range(200):
            base = port_base or random.randrange(20100, 60000)
            opened = []
            try:
                for number, handler in enumerate((_Commands, _Events, _Camera)):
                    server = _Server(("127.0.0.1", base + number), handler)
                    server.laser = self
                    opened.append(server)
                break
            except OSError:
                for server in opened:
                    server.server_close()
                if port_base:
                    raise
        else:
            raise OSError("No free ports for the simulated Laserbox.")
        self.base, self.servers = base, opened
        self.ports = base, base + 1, base + 2
        self.environment = {"LASERBOX_SIMULATOR": str(base)}

    def start(self):
        for server in self.servers:
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True).start()
        threading.Thread(target=self._beat, daemon=True).start()
        return self

    def close(self):
        self.quit.set()
        for server in self.servers:
            server.shutdown()
            server.server_close()
        self._drop_clients()

    def __enter__(self):
        return self.start()

    def __exit__(self, *_):
        self.close()

    # -- events

    def tell(self, text, main=1, sub=2):
        body = text.encode()
        message = struct.pack("<HIHH", 0, len(body), main, sub) + body
        size = bytes([len(message)]) if len(message) < 126 else b"\x7e" + struct.pack(">H", len(message))
        for link in list(self.clients):
            try:
                link.sendall(b"\x82" + size + message)
            except OSError:
                if link in self.clients:
                    self.clients.remove(link)

    def _beat(self):
        while not self.quit.wait(1.0):
            if self.offline:
                self._drop_clients()
            else:
                self.tell("", 10, 20)

    def _drop_clients(self):
        while self.clients:
            try:
                self.clients.pop().close()
            except (OSError, IndexError):
                pass

    def _to(self, state):
        with self.lock:
            if state != self.state:
                self.state = state
                self.tell(state)

    def _later(self, seconds, work):
        """Do it after a while, unless another job or an end came in between."""
        turn = self.turn

        def run():
            with self.lock:
                if turn == self.turn and not self.quit.is_set():
                    work()
        timer = threading.Timer(seconds / self.pace, run)
        timer.daemon = True
        timer.start()

    # -- what a person does at the machine

    def press(self):
        """The button. Returns what happened, in words."""
        with self.lock:
            if self.lid == "open":
                return "Nothing. The lid is open."
            if self.state == "P_ONLINE_READY_WORK":
                self._work()
                return "The job starts."
            if self.state == "P_WORKING":
                self.pause()
                return "Paused."
            if self.state == "P_HUNG":
                self._resume()
                return "It continues."
            if self.state in IDLE:           # the stock copier: it burns along what it sees
                self.turn += 1
                self.copying, self.length, self.done = True, 60.0, 0.0
                self.gcode = "G0 X-100 Y-100\nG1 F1000\nG1 X-200 Y-100 S300\n"
                self._to("P_OFFLINE_BEGIN")
                self._later(self.copy_wait, self._work)
                return "No job is waiting, so the copier mode begins."
            return f"Nothing. The state is {self.state}."

    def open_lid(self):
        with self.lock:
            if self.lid == "open":
                return
            self.lid = "open"
            self.tell("Wx01")
            if self.state == "P_WORKING":
                self.pause()
            elif self.state in ("P_ONLINE_BEGIN", "P_ONLINE_READY_WORK", "P_OFFLINE_BEGIN"):
                self._end("P_IDLE", None)
            elif self.state == "P_SLEEP":
                self.wake()

    def close_lid(self):
        if self.lid == "open":
            self.lid = "closed"
            self.tell("Wx02")

    def sleep(self):
        self.tell("Wx07")
        self._to("P_SLEEP")

    def wake(self):
        self.tell("Wx08")
        self._to("P_IDLE")

    def fault(self, code="Qx08 0"):
        """A code that starts with Qx09 0, Qx08, Qx03, Qx01 or Qx04 ends the job, others only warn."""
        self.tell(code)
        if code.startswith(("Qx01", "Qx02", "Qx03", "Qx04", "Qx08", "Qx09")):
            with self.lock:
                self.turn += 1
                self._to("P_ERROR")

    # -- the job

    def _work(self):
        self.running_at = time.monotonic()
        self.worked.append([time.time(), None])
        self.tell("Wx04")
        self._to("P_WORKING")
        self._later(self.length - self.done, lambda: self._end("P_FINISH", "Wx09 0"))

    def _resume(self):
        self.turn += 1
        self._work()

    def _progress(self):
        if self.running_at is not None:
            now = time.monotonic()
            self.done = min(self.length, self.done + (now - self.running_at) * self.pace)
            self.running_at = now
        return self.done / self.length if self.length else 0.0

    def pause(self):
        with self.lock:
            self._progress()
            self.running_at = None
            self.turn += 1
            self.worked[-1][1] = time.time()
            self.tell("Wx05")
            self._to("P_HUNG")

    def _end(self, state, code):
        with self.lock:
            ran = self.state in ("P_WORKING", "P_HUNG")
            self._progress()
            self.turn += 1
            self.running_at = None
            if ran:
                if self.worked[-1][1] is None:
                    self.worked[-1][1] = time.time()
                part = self.done / self.length if self.length else 1.0
                lines = read_job(self.gcode)[1]
                self.marks += lines[:math.ceil(len(lines) * part)]
                self.homing = time.monotonic() + 1.0 / self.pace
                self.homed = self.homing + 3.0 / self.pace
            self.copying = False
            if code:
                self.tell(code)
            self._to(state)

    def upload(self, body):
        try:
            gcode = zipfile.ZipFile(BytesIO(body)).read("gcodes.txt").decode()
        except (OSError, ValueError, KeyError, zipfile.BadZipFile):
            return False
        with self.lock:
            if self.refuse_upload or self.state not in IDLE or self.head() != "normal":
                return False
            self.turn += 1
            self.jobs.append(gcode)
            self.gcode, self.done, self.copying = gcode, 0.0, False
            self.length = max(read_job(gcode)[0], .2)
            self._to("P_ONLINE_BEGIN")
            self._later(self.prepare, self._job_ready)
        return True

    def _job_ready(self):
        self._to("P_ONLINE_READY_WORK")
        if self.auto_button is not None:
            self._later(self.auto_button, self.press)

    def stop(self):
        if self.state in IDLE or self.ignore_stops:
            return
        self._end("P_FINISH", "Wx06")

    def head(self):
        return "homing" if self.homing <= time.monotonic() < self.homed else "normal"

    def command(self, line):
        if line == "$H":
            self.homing = time.monotonic()
            self.homed = self.homing + 3.0 / self.pace
        return True

    # -- answers

    def version(self):
        motion = "motion_gd407_app" if "GD407" in self.variant else "motion_st407_app"
        return {"machine_type": self.serial, "sub_version": self.variant, "package_version": "simulated",
                "version": {"master_h3_img": "simulated", "master_h3_laserservice": self.service,
                            motion: TESTED_MOTION if motion == "motion_st407_app" else "40.15.002.12.113",
                            "device_st103_app": "simulated", "rgb_gd330_app": "simulated"},
                "build_time": "simulated"}

    def board_log(self):
        """The lines of the machine's log that live_sensors reads, for the last ten minutes."""
        now, lines = time.time(), []
        for ago in range(600, -1, -5):
            at = now - ago
            on = any(begin <= at <= (end or now) for begin, end in self.worked)
            after = any(begin <= at <= (end or now) + 20 for begin, end in self.worked)
            readings = ["W:1 1", f"S:{self.level}", f"T:{self.water:.2f}", f"A:2.10 {int(on)}",
                        f"F1:{int(on)} {int(on)} F2:{int(on)} {int(on)}"] + (["S=5000,W=62,A=0"] if after else [])
            clock = time.strftime("%H:%M:%S", time.localtime(at))
            lines += [f"[info] [{clock}] [uartservice/UartController.cpp +100] Motion Frame say cmd:[12] [{text}]"
                      for text in readings]
        return "\n".join(lines).encode() + b"\n"

    def answer(self, method, path, query, body):
        """The answer as a dict, text or bytes, or None for an unknown path."""
        action, ok = query.get("action", ""), {"result": "ok"}
        if path == "/system":
            return {"version_v2": self.version, "log": self.board_log, "get_conn_num": lambda: "0",
                    "cancelautofocus": lambda: ok,
                    "get_task_number": lambda: {
                        "online_finished_number": len(self.jobs), "online_unfinished_number": 0,
                        "offline_finished_number": 0, "offline_unfinished_number": 0}}.get(action, lambda: None)()
        if path == "/cnc/status":
            return {"STATUS": self.state, "CPU_TEMP": "31", "WATER_TEMP": f"{self.water:g}", "Purifier": "normal"}
        if path == "/cnc/data" and query.get("query") == "progress":
            with self.lock:
                return {"progress": f"{self._progress():.4f}"}
        if path == "/cnc/data" and method == "POST":
            self.log.append(action)
            if action == "upload":
                return ok if self.upload(body) else {"result": "failed"}
            if action == "stop":
                self.stop()
            elif action == "pause" and self.state == "P_WORKING":
                self.pause()
            elif action == "start" and self.state == "P_ONLINE_READY_WORK":
                with self.lock:
                    self._work()             # like the real one, without a look at the lid
            return ok
        if path == "/cnc/cmd" and method == "POST":
            self.log.append(query.get("cmd", ""))
            return ok if self.command(query.get("cmd", "")) else {"result": "failed"}
        if path == "/peripherystatus":
            return {"laserhead": self.head(), "laserworktime": "360000"}.get(action)
        if path in ("/getdrawercheck", "/getfiltercheck", "/getpurifiercheck"):
            return {"result": "enable" if path == "/getpurifiercheck" else "disable"}
        if path == "/getpurifiercontinue":
            return {"result": "20"}
        if path == "/net" and action == "ifconfig":
            return {"eth0-ip": self.address, "eth0:0-ip": "169.254.2.1", "wlan0-ip": "", "usb0-ip": "201.234.3.1"}
        if path == "/file" and query.get("filename") == "points.json" and self.points:
            return self.points
        if path == "/snap":
            if self.picture[0] != len(self.marks):
                self.picture = len(self.marks), bed_jpeg(self.marks)
            return self.picture[1]
        if path == "/camera" and "focus" in query:
            time.sleep(1.0 / self.pace)
            return {"error": "door open"} if self.lid == "open" else {"measure": "3.00", "y": "0.00", "extend": ""}
        return None


class _Server(OwnPort, ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass                                 # a client that went away


class _Commands(BaseHTTPRequestHandler):
    cameras = ("/snap", "/camera")

    def log_message(self, *_):
        pass

    def _reply(self):
        laser = self.server.laser
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if laser.offline:
            return self.connection.close()
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query, keep_blank_values=True).items()}
        found = None
        if (url.path in _Camera.cameras) == isinstance(self, _Camera):
            found = laser.answer(self.command, url.path, query, body)
        if laser.slow:
            time.sleep(laser.slow)
        if query.get("action") == "upload" and laser.lose_reply or laser.offline:
            return self.connection.close()
        data = found if isinstance(found, bytes) else (
            json.dumps(found) if isinstance(found, dict) else found or "").encode()
        if laser.damaged:
            data = data[:len(data) // 2] + b"\xff"
        self.send_response(404 if found is None else 200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if laser.drip:
            for byte in data:
                self.wfile.write(bytes([byte]))
                time.sleep(laser.drip)
        else:
            self.wfile.write(data)

    do_GET = do_POST = _reply


class _Camera(_Commands):
    pass


class _Events(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        laser = self.server.laser
        if laser.offline:
            return self.connection.close()
        key = self.headers.get("Sec-WebSocket-Key", "").encode()
        accept = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
        self.connection.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                                b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
        laser.clients.append(self.connection)
        laser.tell("", 10, 20)
        try:
            while self.connection.recv(4096):
                pass                         # the real one would now count us as a controlling program
        except OSError:
            pass
        if self.connection in laser.clients:
            laser.clients.remove(self.connection)


def obey(laser, text):
    """One command from the keyboard. Returns the answer."""
    words = text.split()
    name, rest = (words[0].lower(), words[1:]) if words else ("", [])
    try:
        if name == "button":
            return laser.press()
        if name == "lid" and rest in (["open"], ["close"]):
            laser.open_lid() if rest == ["open"] else laser.close_lid()
            return f"The lid is {laser.lid}."
        if name in ("wake", "sleep"):
            getattr(laser, name)()
            return laser.state
        if name == "offline":
            seconds = float(rest[0])
            laser.offline = True
            threading.Timer(seconds, setattr, (laser, "offline", False)).start()
            return f"Not reachable for {seconds:g} seconds."
        if name == "fault":
            laser.fault(" ".join(rest))
            return laser.state
        if name == "slow":
            laser.slow = float(rest[0])
            return f"Every answer now takes {laser.slow:g} seconds."
        if name == "damaged":
            laser.damaged = rest == ["on"]
            return "Answers are damaged." if laser.damaged else "Answers are good."
        if name == "stops":
            laser.ignore_stops = rest == ["ignored"]
            return "Stop is ignored." if laser.ignore_stops else "Stop is obeyed."
        if name == "status":
            return f"{laser.state}, lid {laser.lid}, {len(laser.jobs)} jobs"
    except (ValueError, IndexError):
        pass
    return "Commands: " + HELP


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port-base", type=int, default=20100, help="first of three ports")
    parser.add_argument("--variant", default="V_low_ST407")
    parser.add_argument("--serial", default="MLPSIMULATED0001")
    parser.add_argument("--service", default=TESTED_SERVICE, help="software version it reports")
    parser.add_argument("--auto-button", type=float, metavar="SECONDS", help="press the button for each job")
    parser.add_argument("--pace", type=float, default=1.0, help="10 is ten times as fast")
    args = parser.parse_args(argv)
    with Fake(args.port_base, variant=args.variant, serial=args.serial, service=args.service,
              auto_button=args.auto_button, pace=args.pace) as laser:
        print(f"Simulated Laserbox on ports {laser.ports[0]} to {laser.ports[2]}. No real machine is used.\n"
              f"Start the other programs with LASERBOX_SIMULATOR={laser.base}\nCommands: {HELP}", flush=True)
        try:
            for line in sys.stdin:
                if line.strip() == "quit":
                    return 0
                print(obey(laser, line), flush=True)
            threading.Event().wait()         # started without a keyboard
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
