"""The dashboard for other computers on the local network.

The dashboard itself answers only on this computer. This passes on fixed lists of
requests. Anyone on the network can look and press Stop. Everything else needs
the PIN. Starting a job, moving the head and quitting are never passed
on: they need a person at the Laserbox. The dashboard's session key
and private camera link do not leave this process.
Standard library only.
"""
from __future__ import annotations

import argparse
from collections import deque
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
from pathlib import Path
import re
import secrets
import threading
import time
from urllib.parse import parse_qs, urlsplit

from .connect.device import OwnPort
from .paths import write_private

PORT, DASHBOARD = 20080, 20004
VIEWERS = 24                       # connections at once
PRIVATE = [ipaddress.ip_network(n) for n in
           ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10")]
READS = re.compile(r"/|/[A-Za-z0-9_-]+\.(?:js|css|svg|pdf)"
                   r"|/api/(?:shop|session|status|playback|lightburn|grid|point|preview)"
                   r"|/api/live/(?:state|events|jobs|trend|settings|materials)"
                   r"|/api/live/jobs/[A-Za-z0-9_-]{1,64}/(?:outline|photo)")
CAMERA = re.compile(r"/feed/view/((?:[A-Za-z0-9_-]{1,40}/){0,4}snapshot\.jpg)")
QUERY = re.compile(r"[A-Za-z0-9_.=&-]{0,200}")
HOST = re.compile(r"(?:[A-Za-z0-9-]+|[A-Za-z0-9-]+\.local|[A-Za-z0-9.-]+\.ts\.net|[0-9.]+)(?::[0-9]{1,5})?")
WRITES = re.compile(r"/api/(?:playback|lightburn/details|process-review|quality|sheet-review|frame|sweep"
                    r"|raster-proof|stock-review|exposure|artwork|sheet|junctions|motion|preview|example|clear"
                    r"|pair|design/svg|design/dxf|rehearse|recovery|live/action|live/settings|live/jobs"
                    r"|live/jobs/[A-Za-z0-9_-]{1,64}/resend|shop/[A-Za-z0-9_-]{1,40}/[A-Za-z0-9_-]{1,40})")
ACTIONS = ("stop", "pause", "resume", "thickness", "disarm_start")
BODY = 16 * 1024 * 1024
TRIES, TRIES_EACH = 10, 5          # wrong PINs a minute, in all and per computer

AT_THE_LASER = "Do this at the Laserbox. Starting and moving need someone who can see the machine."
LOOKING = (b'<p class="viewer">You can look and press Stop. <a href="/sign-in">Enter the PIN</a> to send jobs and '
           b'change settings.</p>')
CONTROL = (b'<p class="viewer">Connected from another computer. Jobs start with the button on the Laserbox.</p>')
STYLE = (b".viewer{margin:0;padding:.6rem 1rem;background:#1f3a5f;color:#fff;text-align:center;font-weight:600}"
         b".viewer a{color:#fff}#exit{display:none!important}"
         b".pin{font:1.1rem system-ui,sans-serif;max-width:22rem;margin:15vh auto;padding:0 1rem}"
         b".pin input,.pin button{font:inherit;font-size:1.4rem;width:100%;box-sizing:border-box;padding:.7rem;"
         b"margin:.4rem 0}")
SIGN_IN = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Laserbox PIN</title>
<meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/viewer.css"></head>
<body><form class="pin" method="post" action="/sign-in"><h1>Laserbox</h1><label for="pin">PIN</label>
<input id="pin" name="pin" inputmode="numeric" autocomplete="off" autofocus required>
<button>Continue</button><p role="alert">%s</p></form></body></html>"""


def load_pin(path: Path):
    """The PIN, made once. Delete the file and restart to get a new one."""
    if not path.exists():
        write_private(path, f"{secrets.randbelow(10**6):06}")
    pin = path.read_text().strip()
    if not re.fullmatch(r"[0-9]{4,12}", pin):
        raise SystemExit(f"{path} must hold 4 to 12 digits.")
    return pin


class Dashboard:
    """Reads from the real dashboard on this computer."""

    def __init__(self, port=DASHBOARD):
        self.port, self.key, self.key_at = port, None, 0.0
        self.lock = threading.Lock()
        self.frames = {}                 # path -> (time, answer), so many viewers cost one camera read

    def get(self, target):
        return self.ask("GET", target)[:3]

    def ask(self, method, target, body=None, **headers):
        """Return (status, content type, data, proof header or None)."""
        link = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15 if body is None else 40)
        try:
            link.request(method, target, body, {"Sec-Fetch-Site": "same-origin", **headers})
            reply = link.getresponse()
            return (reply.status, reply.getheader("Content-Type", ""), reply.read(32_000_000),
                    reply.getheader("X-Proof"))
        finally:
            link.close()

    def post(self, target, body, kind):
        session = json.loads(self.get("/api/session")[2])["session"]
        return self.ask("POST", target, body, **{"X-Laserbox-Session": session, "Content-Type": kind})

    def camera_key(self):
        if self.key is None or time.monotonic() - self.key_at > 5:
            camera = json.loads(self.get("/api/session")[2])["camera"]
            self.key, self.key_at = urlsplit(camera).path.split("/")[2], time.monotonic()
        return self.key

    def frame(self, name):
        with self.lock:
            at, answer = self.frames.get(name, (-9.0, None))
            if time.monotonic() - at > 1:
                answer = self.get(f"/feed/{self.camera_key()}/{name}")
                if len(self.frames) > 8:
                    self.frames.clear()
                self.frames[name] = time.monotonic(), answer
            return answer


class Viewer(OwnPort, ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, pin, dashboard=None):
        self.pin, self.keys = pin, deque(maxlen=200)     # keys of signed-in browsers, forgotten on restart
        self.wrong = deque(maxlen=1000)                  # (time, client address)
        self.dashboard = dashboard or Dashboard()
        self.places = threading.BoundedSemaphore(VIEWERS)
        super().__init__(address, Handler)

    def verify_request(self, request, client):
        return any(ipaddress.ip_address(client[0]) in net for net in PRIVATE)

    def process_request(self, request, client):
        if not self.places.acquire(blocking=False):
            return self.shutdown_request(request)
        super().process_request(request, client)

    def process_request_thread(self, request, client):
        try:
            super().process_request_thread(request, client)
        finally:
            self.places.release()

    def sign_in(self, pin, client):
        """A new browser key, None for a wrong PIN, or False when there were too many."""
        now = time.monotonic()
        recent = [c for t, c in list(self.wrong) if now - t < 60]
        if len(recent) >= TRIES or recent.count(client) >= TRIES_EACH:
            return False
        if not hmac.compare_digest(pin.encode(), self.pin.encode()):
            self.wrong.append((now, client))
            return None
        self.keys.append(secrets.token_hex(24))
        return self.keys[-1]

    def handle_error(self, request, client):
        pass


class Handler(BaseHTTPRequestHandler):
    server_version, sys_version = "Laserbox", ""

    def setup(self):
        super().setup()
        self.connection.settimeout(20)

    def log_message(self, *args):
        pass

    def reply(self, status, kind, data, proof=None, *, form="'none'", more=()):
        self.send_response(status)
        for name, value in (("Content-Type", kind), ("Content-Length", str(len(data))),
                            ("Cache-Control", "no-store"),
                            # With "no-referrer" a browser sends a form with "Origin: null".
                            ("Referrer-Policy", "same-origin"),
                            ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"),
                            ("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; "
                             f"object-src 'none'; base-uri 'none'; form-action {form}"), *more):
            self.send_header(name, value)
        if proof and "\n" not in proof:
            self.send_header("X-Proof", proof)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def refuse(self, status, text):
        self.close_connection = True
        self.reply(status, "application/json", json.dumps({"error": text}).encode())

    def signed_in(self):
        found = re.search(r"(?:^|; ?)laserbox=([0-9a-f]{48})(?:;|$)", self.headers.get("Cookie", ""))
        return bool(found) and any(hmac.compare_digest(found[1], key) for key in list(self.server.keys))

    def own_page(self):
        """The request comes from a page served here, not from another website."""
        host = self.headers.get("Host", "")
        return (HOST.fullmatch(host) and self.headers.get("Origin") == "http://" + host
                and self.headers.get("Sec-Fetch-Site", "same-origin") == "same-origin")

    def pin_page(self, text="", status=200):
        self.reply(status, "text/html; charset=utf-8", (SIGN_IN % text).encode(), form="'self'")

    def do_POST(self):
        self.close_connection = True
        url, size = urlsplit(self.path), self.headers.get("Content-Length", "0")
        if not self.own_page():
            return self.refuse(403, "Open this page by the computer's name or address.")
        if not re.fullmatch(r"[0-9]{1,9}", size) or int(size) > BODY or "Transfer-Encoding" in self.headers:
            return self.refuse(413, "That file is too large.")
        if self.path == "/sign-in":
            body = self.rfile.read(min(int(size), 200)).decode("ascii", "replace")
            key = self.server.sign_in(parse_qs(body).get("pin", [""])[0].strip(), self.client_address[0])
            if not key:
                return self.pin_page("Too many tries. Wait a minute." if key is False else "That PIN is not right.",
                                     429 if key is False else 403)
            return self.reply(303, "text/plain", b"", more=(("Location", "/"), (
                "Set-Cookie", f"laserbox={key}; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000")))
        if not self.headers.get("X-Laserbox-Session"):
            return self.refuse(403, "Reload the page.")
        if not WRITES.fullmatch(url.path) or not QUERY.fullmatch(url.query):
            return self.refuse(403, "This works only on the computer that runs the driver.")
        body, action = self.rfile.read(int(size)), None
        if url.path == "/api/live/action":
            try:
                action = json.loads(body)["action"]
            except (ValueError, KeyError, TypeError):
                return self.refuse(400, "Choose an action.")
            if action not in ACTIONS:
                return self.refuse(403, AT_THE_LASER)
            # What was checked is what is sent, also when a key is there twice.
            body = json.dumps(json.loads(body)).encode()
        if action != "stop" and not self.signed_in():
            return self.refuse(403, "Enter the PIN first, at the top of the page.")
        try:
            status, kind, data, proof = self.server.dashboard.post(
                self.path, body, self.headers.get("Content-Type", "application/octet-stream"))
            if kind.startswith("application/json"):
                data = self.clean(url.path, data)
        except (OSError, http.client.HTTPException, ValueError, KeyError, IndexError):
            return self.refuse(503, "NOT CONFIRMED. The dashboard did not answer."
                               + (" Stop it at the machine." if action in ("stop", "pause") else ""))
        self.reply(status, kind, data, proof)

    def do_PUT(self):
        self.refuse(403, "This works only on the computer that runs the driver.")

    do_DELETE = do_PATCH = do_OPTIONS = do_PUT

    def do_GET(self):
        url = urlsplit(self.path)
        path, query = url.path, url.query
        # A foreign website must not read this through a name that points here.
        if not HOST.fullmatch(self.headers.get("Host", "")):
            return self.refuse(403, "Open this page by the computer's name or address.")
        if path == "/viewer.css":
            return self.reply(200, "text/css", STYLE)
        if path == "/sign-in":
            return self.pin_page()
        camera = CAMERA.fullmatch(path)
        if not (camera or READS.fullmatch(path)) or not QUERY.fullmatch(query):
            return self.refuse(404, "Not available from another computer.")
        if path == "/api/live/state":
            query = ""                   # "attending" would keep a start permission alive
        try:
            if camera:
                return self.reply(*self.server.dashboard.frame(camera[1]))
            status, kind, data, proof = self.server.dashboard.ask("GET", path + ("?" + query if query else ""))
            if kind.startswith("application/json"):
                data = self.clean(path, data)
        except (OSError, http.client.HTTPException, ValueError, KeyError, IndexError):
            text = "The dashboard is not running. Start it with laserbox run on the computer at the Laserbox, then reload."
            return (self.reply(503, "text/plain; charset=utf-8", text.encode()) if path == "/"
                    else self.refuse(503, text))
        if path == "/":
            data = data.replace(b"</head>", b'<link rel="stylesheet" href="/viewer.css">\n</head>', 1)
            data = data.replace(b"<body>", b"<body>\n" + (CONTROL if self.signed_in() else LOOKING), 1)
        self.reply(status, kind, data, proof)

    do_HEAD = do_GET

    def clean(self, path, data):
        if path == "/api/status":
            found = json.loads(data)
            found.pop("observation", None)
            data = json.dumps(found).encode()
        if path == "/api/session":
            found = json.loads(data)
            found.pop("backup", None)            # local files are only for the desktop
            found["session"] = "network"         # never the real one
            data = json.dumps(found).encode()
        data = data.replace(self.server.dashboard.camera_key().encode(), b"view")
        return data.replace(b"http://127.0.0.1:%d" % self.server.dashboard.port, b"")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--dashboard", type=int, default=DASHBOARD, help=argparse.SUPPRESS)
    parser.add_argument("--pin-file", type=Path, required=True)
    args = parser.parse_args(argv)
    with Viewer(("0.0.0.0", args.port), load_pin(args.pin_file), Dashboard(args.dashboard)) as server:
        print(f"Network dashboard on port {args.port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
