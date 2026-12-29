import hashlib
import json
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from laserbox.connect import events
from laserbox.connect.device import ROUTES, Device, Transport as USBTransport, Offline, usb_address, identity, jpeg_size
from laserbox.connect.events import EventJournal, peripheral_event
from tests.test_live_sensors import Box, frame

VERSION = json.dumps({"machine_type": "MLPfixture", "sub_version": "V_low_ST407",
                      "package_version": "fixture", "version": {"motion_st407_app": "v1"}}).encode()
JPEG = bytes.fromhex("ffd8 ffe0 0004 0000 ffc0 000b 08 0798 0a20 01 011100 ffd9")


class Transport:
    def __init__(self):
        self.log = []
        self.contents = {"version": VERSION, "points": b"grid", "head": b"normal", "tube": b"2944561",
                         "camera": JPEG + bytes(5), "progress": b'{"progress":"0.98"}',
                         "status": b'{"STATUS":"P_IDLE","CPU_TEMP":"28","WATER_TEMP":"13.06","Purifier":"normal"}',
                         "drawer": b'{"result":"disable"}', "filter": b'{"result":"disable"}',
                         "purifier": b'{"result":"enable"}',"run_on": b'{"result":"20"}'}

    def interface(self):
        return "en6"

    def read(self, key, interface):
        assert interface == "en6"
        self.log.append(key)
        value = self.contents[key]
        if isinstance(value, Exception):
            raise value
        return value


class ConnectedDeviceTests(unittest.TestCase):
    def setUp(self):
        self.usb = Transport()
        self.t = 20
        pin = {"identity": identity(VERSION), "points_sha256": hashlib.sha256(b"grid").hexdigest()}
        grid = SimpleNamespace(grid_id="test-id", image_size=(2592, 1944))
        self.device = Device(pin, grid, self.usb, lambda: self.t)

    def test_rejects_non_usb_routes(self):
        for address in (None, "192.168.1.10", "127.0.0.1"):
            with self.assertRaises(Offline):
                usb_address(lambda target: address)

    def test_source_is_bound_and_only_known_routes_are_used(self):
        usb = USBTransport(local=lambda target: "201.234.3.2")
        with patch("laserbox.connect.device.request", return_value=b"{}") as request:
            self.assertEqual(usb.read("status", "usb"), b"{}")
            request.assert_called_once_with("201.234.3.1", 8080, "GET", "/cnc/status",
                                             source="201.234.3.2", timeout=3.5, limit=128 * 1024)
            with self.assertRaises(Offline):
                usb.read("camera", "network")
            with self.assertRaises(KeyError):
                usb.read("/cnc/cmd", "usb")
            self.assertEqual(request.call_count, 1)

    def test_calibration_version_and_serial_pinned(self):
        for key, change in (("version", VERSION.replace(b"MLPfixture", b"MLPother")),
                            ("version", VERSION.replace(b"v1", b"v2")),
                            ("points", b"changed")):
            self.setUp()
            self.usb.contents[key] = change
            self.assertFalse(self.device.status()["online"])
            with self.assertRaises(Offline):
                self.device.image()
            self.assertNotIn("status", self.usb.log)
            self.assertNotIn("camera", self.usb.log)

    def test_frames_and_status_expire_independently(self):
        self.assertEqual(jpeg_size(JPEG), (2592, 1944))
        self.assertEqual(self.device.image(), JPEG)
        self.assertEqual(self.device.status()["checks"]["drawer"], "disable")
        self.assertEqual(self.device.status()["run_on_seconds"],20)
        self.assertEqual(self.device.image(), JPEG)
        self.assertEqual(self.usb.log.count("camera"), 1)
        self.t += .5
        self.usb.contents["camera"] = JPEG[:-3]
        with self.assertRaises(Offline):
            self.device.image()
        self.assertEqual(self.usb.log.count("status"), 1)
        self.t += 2
        self.usb.contents["status"] = Offline("Disconnected")
        self.assertFalse(self.device.status()["online"])
        self.assertIsNone(self.device.frame)
        self.t += 3
        self.usb.contents["status"] = b'{"STATUS":"P_SLEEP"}'
        self.assertEqual(self.device.status()["grbl"], "Sleep")
        with self.assertRaises(Offline):
            self.device.image()
        self.assertEqual(self.usb.log.count("version"), 2)

    def test_conflicts_and_invalid_progress(self):
        for payload in [b'{"STATUS":"P_ERROR","STATUS":"P_IDLE"}', b'{"STATUS":null}', b'not JSON']:
            self.usb.contents["status"] = payload
            self.assertFalse(self.device.status(force=True)["online"])
            self.t += 4
        self.usb.contents["status"] = b'{"STATUS":"P_WORKING","CPU_TEMP":"NaN"}'
        self.assertEqual(self.device.status()["progress"], 98.0)
        self.assertIsNone(self.device.status()["cpu"])
        self.usb.contents["progress"] = b'{"progress":"999"}'
        self.assertIsNone(self.device.status(force=True)["progress"])
        self.usb.contents["status"] = b'{"STATUS":"P_FINISH"}'
        self.assertEqual(self.device.status(force=True)["grbl"], "Hold")

    def test_observed_heartbeat_and_redacted_event(self):
        journal = EventJournal(clock=lambda: self.t)
        journal.record(bytes.fromhex("0000000000000a001400"))
        self.assertTrue(journal.snapshot()["fresh"])
        self.assertEqual(journal.snapshot()["events"], [])
        self.assertEqual(journal.snapshot()["heartbeats"], 1)
        journal.record(bytes(10) + b"Wx11 private")
        self.assertEqual(journal.snapshot()["events"][0]["code"], "Wx11 ownership change")
        self.assertNotIn("private", str(journal.snapshot()))
        self.t += 5
        self.assertFalse(journal.snapshot()["fresh"])
        journal.disconnect("disconnected")
        self.assertIsNone(journal.snapshot()["age"])

    def test_listener_never_sends_a_byte(self):
        """A pong or a close frame would register us with the machine, which beeps."""
        box, stop, journal = Box(), threading.Event(), EventJournal()
        self.addCleanup(box.close)
        device = SimpleNamespace(status=lambda: {"online": True, "interface": "usb"},
                                 transport=SimpleNamespace(way=lambda: ("127.0.0.1", None, "usb")))
        with patch.object(events, "PORT", box.ws_port):
            worker = threading.Thread(target=events._listen, args=(device, journal, stop), daemon=True)
            worker.start()
            end = time.monotonic() + 5
            while journal.snapshot()["lid"]["last_event"] != "open" and time.monotonic() < end:
                if box.clients:
                    box.send(frame(b"", 0x89))           # a ping
                    box.say("Wx01")
                time.sleep(.05)
            stop.set()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(journal.snapshot()["lid"]["last_event"], "open")
        self.assertGreater(journal.snapshot()["heartbeats"], 0)
        time.sleep(.1)
        self.assertEqual((box.accepted, bytes(box.received)), (1, b""))

    def test_reported_checks_and_usage(self):
        s = self.device.status()
        self.assertEqual(s["hours"]["tube"], 817.9)
        self.assertEqual(s["hours"], {"tube": 817.9})
        self.assertNotIn("systemworktime", str(ROUTES))      # each read rewrites a file in the machine
        self.assertEqual(peripheral_event("Qx13 1"), ("Y1 board", True))
        self.assertEqual(peripheral_event("Qx13 0"), ("Y1 board", False))
        self.assertIsNone(peripheral_event("Qx18 0"))
        self.assertIsNone(peripheral_event("Qx09 2 more"))
        journal = EventJournal(clock=lambda: self.t)
        journal.record(bytes(10)+b"Qx09 1")
        self.assertTrue(journal.snapshot()["observations"][0]["warning"])
        self.t += 2
        journal.record(bytes(10)+b"Qx09 2")
        self.assertFalse(journal.snapshot()["observations"][0]["warning"])
        journal.disconnect("Disconnected")
        self.assertFalse(journal.snapshot()["fresh"])
