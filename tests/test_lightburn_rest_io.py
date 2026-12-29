import json
import unittest

from laserbox.lightburn_rest import LightBurnClient


class Response:
    status = 200

    def __init__(self, body=b"{}", lines=()):
        self.body = body
        self.lines = list(lines)
        self.closed = False

    def getcode(self):
        return self.status

    def read(self):
        return self.body

    def __iter__(self):
        return iter(self.lines)

    def close(self):
        self.closed = True


class Opener:
    def __init__(self):
        self.responses = []
        self.last = None

    def open(self, _request, timeout):
        self.last = self.responses.pop(0)
        return self.last


class LightBurnRestIOTests(unittest.TestCase):
    def test_json_response_is_closed(self):
        opener = Opener()
        response = Response(json.dumps({"ok": True}).encode())
        opener.responses.append(response)
        self.assertEqual(LightBurnClient("http://lightburn", "secret", opener=opener).status(), {"ok": True})
        self.assertTrue(response.closed)

    def test_event_stream_is_closed(self):
        opener = Opener()
        response = Response(lines=[b"event: job\n", b"data: {\"state\": \"idle\"}\n", b"\n"])
        opener.responses.append(response)
        events = list(LightBurnClient("http://lightburn", "secret", opener=opener).iter_events())
        self.assertEqual(events[0]["data"]["state"], "idle")
        self.assertTrue(response.closed)

    def test_nonfinite_upload_position_is_rejected_before_request(self):
        opener = Opener()
        client = LightBurnClient("http://lightburn", "secret", opener=opener)
        with self.assertRaises(ValueError):
            client.upload_file(b"<svg/>", position_x=float("nan"), position_y=1)
        self.assertEqual(opener.responses, [])


if __name__ == "__main__":
    unittest.main()
