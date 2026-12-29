"""The network dashboard: looking and Stop for all, control with the PIN, no start."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
from pathlib import Path
import tempfile
import threading
import os
import unittest

from laserbox.viewer import Dashboard, Viewer, load_pin

KEY, SESSION = "c0ffee" * 8, "5ec4e7" * 7


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *args): pass

    def do_GET(self):
        self.server.seen.append(self.path)
        url = f"http://127.0.0.1:{self.server.server_port}/feed/{KEY}/snapshot.jpg"
        kind, data = "application/json", json.dumps({"session": SESSION, "camera": url, "path": self.path})
        if self.path == "/":
            kind, data = "text/html; charset=utf-8", "<html><head></head><body>hello</body></html>"
        elif self.path.startswith("/feed/" + KEY):
            kind, data = "image/jpeg", "jpeg"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(data.encode())

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.seen.append(("POST", self.path, body, self.headers["X-Laserbox-Session"] == SESSION))
        data = json.dumps({"ok": True, "key": KEY}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("X-Proof", "{}")
        self.end_headers()
        self.wfile.write(data)


class ViewerTest(unittest.TestCase):
    def setUp(self):
        self.fake = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        self.fake.seen = []
        self.viewer = Viewer(("127.0.0.1", 0), "482913", Dashboard(self.fake.server_port))
        for server in (self.fake, self.viewer):
            threading.Thread(target=server.serve_forever, args=(.01,), daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)

    HOST = "studio-computer.local:20080"

    def ask(self, path, method="GET", host=HOST, body=None, **headers):
        link = http.client.HTTPConnection("127.0.0.1", self.viewer.server_port, timeout=5)
        link.putrequest(method, path, skip_host=True)
        link.putheader("Host", host)
        for name, value in headers.items():
            link.putheader(name.replace("_", "-"), value)
        link.putheader("Content-Length", str(len(body or b"")))
        link.endheaders(body)
        reply = link.getresponse()
        data = reply.read()
        link.close()
        self.cookie = reply.getheader("Set-Cookie")
        return reply.status, data

    def post(self, path, body=b"{}", **headers):
        given = {"Origin": "http://" + self.HOST, "X_Laserbox_Session": "network", **headers}
        return self.ask(path, "POST", body=body, **{k: v for k, v in given.items() if v})

    def sign_in(self, pin=b"482913"):
        status, _ = self.post("/sign-in", b"pin=" + pin)
        self.assertEqual(status, 303)
        for part in ("HttpOnly", "SameSite=Strict"):
            self.assertIn(part, self.cookie)
        return self.cookie.split(";")[0]

    def posts(self): return [x for x in self.fake.seen if x[0] == "POST"]

    def test_page_has_the_banner(self):
        status, data = self.ask("/")
        self.assertEqual(status, 200)
        self.assertIn(b"Enter the PIN", data)
        self.assertIn(b"Jobs start with the button", self.ask("/", Cookie=self.sign_in())[1])
        self.assertEqual(self.ask("/viewer.css")[0], 200)

    def test_without_the_pin_only_stop_works(self):
        for path, body in (("/api/live/action", b'{"action":"pause"}'), ("/api/live/jobs?name=x", b"G0"),
                           ("/api/live/action", b'{"action":"thickness","mm":3}'), ("/api/shop/quote/price", b"{}")):
            self.assertEqual(self.post(path, body)[0], 403)
            self.assertEqual(self.post(path, body, Cookie="laserbox=" + "0" * 48)[0], 403)
        self.assertEqual(self.posts(), [])
        self.assertEqual(self.post("/api/live/action", b'{"action":"stop"}')[0], 200)
        self.assertEqual(self.posts(), [("POST", "/api/live/action", b'{"action": "stop"}', True)])

    def test_control_with_the_pin(self):
        key = self.sign_in()
        for path, body in (("/api/live/action", b'{"action": "pause"}'), ("/api/live/jobs?name=x", b"G0"),
                           ("/api/live/jobs/ABCD/resend", b""), ("/api/design/svg", b"<svg/>")):
            status, data = self.post(path, body, Cookie=key)
            self.assertEqual(status, 200)
            self.assertNotIn(KEY.encode(), data)
            self.assertEqual(self.posts()[-1], ("POST", path, body, True))

    def test_start_moves_quit_and_backup_are_never_passed_on(self):
        key = self.sign_in()
        for name in ("start", "arm_start", "allow_move", "home", "jog", "measure", "retire", "x"):
            self.assertEqual(self.post("/api/live/action", b'{"action":"%s"}' % name.encode(), Cookie=key)[0], 403)
        self.assertEqual(self.post("/api/live/action", b'{"action":"start","action":"stop"}', Cookie=key)[0], 200)
        self.assertEqual(self.posts().pop()[2], b'{"action": "stop"}')
        self.fake.seen.clear()
        for path in ("/api/quit", "/api/live/backup", "/api/profile", "/"):
            self.assertEqual(self.post(path, Cookie=key)[0], 403)
        for method in ("PUT", "DELETE", "PATCH", "OPTIONS"):
            self.assertEqual(self.ask("/api/live/action", method, Cookie=key)[0], 403)
        self.assertEqual(self.posts(), [])

    def test_browsers_name_the_page_a_form_came_from(self):
        """Chrome sends "Origin: null" for a form on a page with no-referrer."""
        link = http.client.HTTPConnection("127.0.0.1", self.viewer.server_port, timeout=5)
        link.request("GET", "/sign-in")
        self.assertEqual(link.getresponse().getheader("Referrer-Policy"), "same-origin")
        link.close()

    def test_other_websites_cannot_send(self):
        key = self.sign_in()
        stop = b'{"action":"stop"}'
        for change in ({"Origin": "http://evil.example.com"}, {"Origin": None}, {"Origin": "null"}, {"X_Laserbox_Session": None},
                       {"Sec_Fetch_Site": "cross-site"}):
            self.assertEqual(self.post("/api/live/action", stop, Cookie=key, **change)[0], 403, change)
        self.assertEqual(self.posts(), [])

    def test_guessing_is_slowed_down(self):
        found = [self.post("/sign-in", b"pin=%06d" % n)[0] for n in range(7)]
        self.assertEqual(found, [403] * 5 + [429] * 2)
        self.assertEqual(self.post("/sign-in", b"pin=482913")[0], 429)

    def test_pin_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "pin"
            pin = load_pin(path)
            self.assertRegex(pin, r"^[0-9]{6}$")
            self.assertEqual(load_pin(path), pin)
            if os.name != "nt":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            path.write_text("12")
            with self.assertRaises(SystemExit):
                load_pin(path)

    def test_keys_never_leave(self):
        for path in ("/api/session", "/api/status", "/api/live/jobs"):
            status, data = self.ask(path)
            self.assertEqual(status, 200)
            self.assertNotIn(KEY.encode(), data)
            self.assertNotIn(b"127.0.0.1", data)
        found = json.loads(self.ask("/api/session")[1])
        self.assertEqual((found["session"], found["camera"]), ("network", "/feed/view/snapshot.jpg"))

    def test_camera_is_shared(self):
        for _ in range(4):
            self.assertEqual(self.ask("/feed/view/flat30/snapshot.jpg"), (200, b"jpeg"))
        self.assertEqual(self.fake.seen.count(f"/feed/{KEY}/flat30/snapshot.jpg"), 1)

    def test_viewers_do_not_keep_a_start_permission(self):
        self.ask("/api/live/state?attending=1")
        self.assertIn("/api/live/state", self.fake.seen)
        self.assertFalse([p for p in self.fake.seen if "attending" in p])

    def test_only_listed_reads(self):
        for path in ("/api/live/backup", "/health", "/api/live/action", f"/feed/{KEY}/snapshot.jpg", "/feed/view/stream.mjpg",
                     "/feed/view/../../api/live/backup", "/../private/live-token", "/api/status%2f..", "//example.com/",
                     "/api/point?x=1%0d%0aHost:x"):
            with self.subTest(path):
                self.assertEqual(self.ask(path)[0], 404)
        self.assertEqual(self.fake.seen, [])

    def test_names_and_addresses(self):
        for host in ("evil.example.com", "", "a.b.local.example"):
            self.assertEqual(self.ask("/", host=host)[0], 403)
        for host in ("192.168.1.27:20080", "100.64.0.56:20080", "studio.demo.ts.net", "studio-computer:20080"):
            self.assertEqual(self.ask("/", host=host)[0], 200)
        self.assertTrue(self.viewer.verify_request(None, ("100.64.1.2", 1)))
        self.assertFalse(self.viewer.verify_request(None, ("8.8.8.8", 1)))

    def test_dashboard_closed(self):
        self.viewer.dashboard.port = 9
        status, data = self.ask("/")
        self.assertEqual(status, 503)
        self.assertIn(b"laserbox run", data)


if __name__ == "__main__":
    unittest.main()
