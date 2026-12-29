"""Pure snapshot fixtures. These tests open no connections."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from laserbox.connect.console import CONSOLE_REQUESTS, console_reply
from laserbox.connect.events import EventJournal
from laserbox.connect.receiver import Session
from laserbox.status_ws import STATE_MAP


def sample():
    return {
        "online": True, "state": "P_IDLE", "cpu": 28, "water": 13.06, "head": "normal",
        "hours": {"tube": 817.9},
        "checks": {"drawer": "disable", "filter": "disable", "purifier": "enable"},
        "run_on_seconds": 20, "package": "40.15.022.01.ht1",
        "versions": {"master_h3_img": "40.15.019.00.ht4", "motion_st407_app": "40.15.002.03.113",
                     "rgb_gd330_app": "40.15.010.08", "device_st103_app": "40.01.004.10"},
        "message": "private", "grid": "private", "interface": "private", "serial_sha256": "private",
        "camera": "https://private/", "progress": 100,
    }


class ConsoleTests(unittest.TestCase):
    def reply(self, status, journal=None, command=b"$LB"):
        raw = console_reply(command, status, journal)
        self.assertLessEqual(len(raw), 1024)
        lines = raw.split(b"\r\n")
        self.assertEqual(lines[-2:], [b"ok", b""])
        self.assertGreater(len(lines), 2)
        for line in lines[:-2]:
            self.assertLessEqual(len(line) + 2, 96)
            self.assertRegex(line, rb"\A\[MSG:[ -Z^-~]+\]\Z")
        text = raw.decode("ascii")
        for excluded in ("private", "http", "MPos", "WPos", "ALARM", "G1X", "error:", "100%"):
            self.assertNotIn(excluded, text)
        return text

    def test_only_exact_isolated_requests(self):
        self.assertEqual(set(CONSOLE_REQUESTS), {b"$LB", b"$LBHELP", b"$LBSTATUS"})
        for value in (b"", b"$lb", b" $LB", b"$LB ", b"$LB?", b"$LBSTATUS=1", b"$LB\r\n",
                      b"$LB\0", b"$LBHELP;G1X0", b"$LBCAMERA", b"$H", b"$J=", b"?", b"$LB\xff",
                      b"$LB" * 10000, "$LB", None, bytearray(b"$LB")):
            with self.subTest(value=repr(value)[:30]):
                self.assertIsNone(console_reply(value, sample(), None))

    def test_receiver_only_reads_status_for_isolated_status_requests(self):
        device = SimpleNamespace(status=Mock(return_value=sample()))
        session = SimpleNamespace(block=bytearray(), terminal_acks=0, pending=False, rejected=False,
                                  after_abort=False, server=SimpleNamespace(timed=True, device=device),
                                  store=SimpleNamespace(journal=None), reset=Mock())
        self.assertEqual(Session.accept(session, b"$lbhelp"), console_reply(b"$LBHELP", {}, None))
        self.assertEqual(Session.accept(session, b"$LB="), b"error:3\r\n")
        device.status.assert_not_called()
        for command in (b"$lb", b"$LBSTATUS"):
            self.assertEqual(Session.accept(session, command), console_reply(b"$LB", sample(), None))
        self.assertEqual(device.status.call_count, 2)
        session.block.extend(b"G21\n")
        self.assertEqual(Session.accept(session, b"$LB"), b"error:3\r\n")
        self.assertTrue(session.rejected)
        self.assertEqual(device.status.call_count, 2)

    def test_online_snapshot_and_alias(self):
        data = sample()
        events = {"fresh": True, "lid": {"last_event": "closed", "age": 3.25, "continuous": True},
                  "message": "private", "events": [{"code": "private"}]}
        before = deepcopy((data, events))
        text = self.reply(data, events)
        self.assertEqual(text, self.reply(data, events, b"$LBSTATUS"))
        self.assertEqual(before, (data, events))
        for term in ("read-only", "USB state P_IDLE", "Water 13.06 C", "CPU 28.00 C",
                     "Homing label normal", "Tube 817.9 h",
                     "drawer disable", "purifier enable", "filter disable", "run-on setting 20 s",
                     "Event stream fresh", "Last lid event closed", "age 3.25 s",
                     data["package"], *data["versions"].values()):
            self.assertIn(term, text)
        for seconds in (4, 121, 20.5, "20"):
            self.assertIn("run-on setting unknown", self.reply(dict(data, run_on_seconds=seconds)))
        del data["run_on_seconds"]
        self.assertNotIn("run-on", self.reply(data))

    def test_state_and_homing_label_are_reported(self):
        for state in STATE_MAP:
            text = self.reply(dict(sample(), state=state, head="homing"))
            self.assertIn("USB state " + state, text)
            self.assertIn("Homing label homing.", text)
        self.assertIn("USB state unknown", self.reply(dict(sample(), state="P_PRIVATE")))

    def test_help_is_independent_and_offline_hides_stale_usb_readings(self):
        help_text = self.reply(sample(), command=b"$LBHELP")
        self.assertEqual(help_text, self.reply(None, {}, b"$LBHELP"))
        for command in CONSOLE_REQUESTS:
            self.assertIn(command.decode(), help_text)
        for status in (None, [], {}, dict(sample(), online=False), dict(sample(), online=1)):
            text = self.reply(status)
            self.assertIn("USB status unavailable", text)
            self.assertIn("Event stream unknown", text)
            self.assertNotIn("P_IDLE", text)
            self.assertNotIn("normal", text)
            self.assertNotIn("817.9", text)

    def test_lid_history_and_stream_gaps(self):
        now = 1.
        journal = EventJournal(clock=lambda: now)
        journal.record(bytes(10) + b"Wx02")
        now = 10.
        text = self.reply(sample(), journal.snapshot())
        self.assertIn("Event stream stale, continuity not confirmed", text)
        self.assertIn("Last lid event closed, age 9.00 s", text)
        journal.record(bytes(10) + b"P_IDLE")
        text = self.reply(sample(), journal.snapshot())
        self.assertIn("Event stream fresh, continuity not confirmed", text)
        journal.record(bytes(10) + b"Wx01")
        journal.disconnect("private")
        self.assertIn("Last lid event open, age 0.00 s", self.reply({}, journal.snapshot()))

    def test_untrusted_snapshots_cannot_inject_protocol_lines_or_identity(self):
        bad_values = (None, True, [], {}, b"private", "private" * 20000, "\ud800",
                      "40.15.019.00.ht4]\r\nok\r\n[MSG:private", "P_IDLE]\nALARM:1\nG1X5",
                      "normal\x00private", "40.15.019.00.ht4\n", "40.１５.019.00.ht4",
                      float("nan"), float("inf"), -float("inf"), 10**5000)
        for i, bad in enumerate(bad_values):
            with self.subTest(case=i):
                data = sample()
                for key in ("state", "head", "package", "water", "cpu", "run_on_seconds"):
                    data[key] = bad
                for key in ("hours", "checks", "versions"):
                    data[key] = dict.fromkeys(data[key], bad)
                events = {"fresh": bad, "lid": {"last_event": bad, "age": bad, "continuous": bad}}
                text = self.reply(data, events)
                for term in ("USB state unknown", "Water unknown", "Tube unknown", "drawer unknown",
                             "ST407 unknown", "service unknown", "Last lid event unknown"):
                    self.assertIn(term, text)
                self.reply(dict(data, checks=bad, versions=bad, hours=bad), {"lid": bad})
                self.assertIn("age unknown", self.reply(data, {"lid": {"last_event": "open", "age": bad}}))

    def test_maximum_formatted_lengths(self):
        version = "40.15.001.02.ht99"
        data = dict(sample(), state="P_ONLINE_READY_WORK", cpu=-273.15, water=999, package=version,
                    hours={"tube": 10**9}, run_on_seconds=10**9,
                    versions=dict.fromkeys(sample()["versions"], version))
        self.reply(data, {"fresh": False, "lid": {"last_event": "closed", "age": 10**9}})


if __name__ == "__main__":
    unittest.main()
