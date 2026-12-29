"""Offline contract tests for the LightBurn client.

The server is an in-process mock bound to an ephemeral loopback port; no real
LightBurn instance or external network is contacted.
"""

import hashlib
import hmac
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from laserbox.lightburn_rest import LightBurnClient, LightBurnWorkflow, SecretStore, minute_token


class _MockLightBurn(BaseHTTPRequestHandler):
    requests = []
    secret = "test-pairing-secret"

    def log_message(self, *_args):
        pass

    def _body(self):
        size = int(self.headers.get("Content-Length", "0"))
        return self.rfile.read(size)

    def _send(self, code, value):
        body = json.dumps(value).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = self._body()
        self.__class__.requests.append((self.path, dict(self.headers), body))
        if self.path == "/api/connect":
            payload = json.loads(body)
            self._send(200, {"status": "ok", "secret": self.secret, "capabilities": payload["capabilities"]})
            return
        if self.path in ("/api/file/upload", "/api/file/open"):
            self._send(202, {"status": "accepted", "filename": self.headers.get("X-Filename")})
            return
        self._send(404, {"error": "not found"})

    def do_GET(self):
        self.__class__.requests.append((self.path, dict(self.headers), b""))
        if self.path == "/api/status":
            self._send(200, {"connected": False, "device_name": "Mock Laserbox"})
        elif self.path == "/api/project":
            self._send(200, {"filename": "mock.svg", "units": "mm"})
        elif self.path == "/api/events/poll":
            self._send(200, {"job": {"state": "idle"}})
        elif self.path == "/api/events":
            body = b":connected\n\nevent: job\ndata: {\"state\": \"idle\"}\n\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self._send(404, {"error": "not found"})


class LightBurnRestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _MockLightBurn.requests = []
        cls.server = HTTPServer(("127.0.0.1", 0), _MockLightBurn)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join(timeout=2)
        cls.server.server_close()

    def test_minute_token_contract(self):
        expected = hmac.new(b"secret", b"28333333", hashlib.sha256).hexdigest()
        self.assertEqual(minute_token("secret", 1_700_000_000), expected)

    def test_pair_persist_status_project_upload_and_poll(self):
        client = LightBurnClient(self.base_url, clock=lambda: 1_700_000_000)
        with tempfile.TemporaryDirectory() as temp:
            store = SecretStore(Path(temp) / "credentials.json")
            self.assertEqual(client.save_pairing(store), _MockLightBurn.secret)
            self.assertEqual(store.load()["secret"], _MockLightBurn.secret)
            self.assertEqual(client.status()["device_name"], "Mock Laserbox")
            self.assertEqual(client.project()["filename"], "mock.svg")
            design = Path(temp) / "cut.svg"
            design.write_text("<svg/>", encoding="utf-8")
            result = client.upload_file(design, position_x=12, position_y=4, group_shapes=True)
            self.assertEqual(result["filename"], "cut.svg")
            upload = next(item for item in _MockLightBurn.requests if item[0] == "/api/file/upload")
            self.assertEqual(upload[1]["X-Position-X"], "12")
            self.assertEqual(upload[1]["X-Position-Y"], "4")
            self.assertEqual(upload[1]["X-Group-Shapes"], "true")
            self.assertTrue(upload[1]["Authorization"].startswith("Bearer "))
            self.assertEqual(client.poll_events()["job"]["state"], "idle")

    def test_sse_and_workflow_observe(self):
        client = LightBurnClient(self.base_url, secret=_MockLightBurn.secret)
        events = list(client.iter_events())
        self.assertEqual(events[0]["event"], "job")
        self.assertEqual(events[0]["data"]["state"], "idle")
        snapshot = LightBurnWorkflow(client).observe()
        self.assertEqual(snapshot["status"]["device_name"], "Mock Laserbox")


if __name__ == "__main__":
    unittest.main()
