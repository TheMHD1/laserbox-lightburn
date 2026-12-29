"""USB or network. Made-up answers only, nothing is contacted."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from laserbox.connect import link
from laserbox.connect.device import DEVICE, Offline

HOST = "201.234.3.2"
from laserbox.live import Machine


class LinkTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.usb, self.now = Path(folder.name), True, 0.0
        self.finder = link.Finder(self.folder, local=self.local, clock=lambda: self.now)
        self.asked = []

        def same(found):
            if found.usb:
                return
            self.asked.append(found.device)
            if found.device not in self.right:
                raise Offline("not this one")
        self.right = {"192.168.1.50"}
        patcher = mock.patch.object(self.finder, "_same_machine", same)
        patcher.start()
        self.addCleanup(patcher.stop)

    def local(self, target):
        return HOST if self.usb and target == DEVICE else "192.168.1.27"

    def save(self, *addresses, prefer="usb"):
        (self.folder / link.FILE).write_text(json.dumps({"addresses": addresses, "prefer": prefer}))

    def test_usb_comes_first_and_the_network_follows_when_it_is_pulled(self):
        self.save("192.168.1.51", "192.168.1.50")
        self.assertEqual(self.finder(), (DEVICE, HOST, "usb", True))
        self.usb, self.now = False, 10
        self.assertEqual(self.finder(), ("192.168.1.50", "192.168.1.27", "network", False))
        self.assertEqual(self.asked, ["192.168.1.51", "192.168.1.50"])
        self.now = 20                                       # no new question for a minute
        self.finder()
        self.assertEqual(len(self.asked), 2)
        self.now, self.right = 100, set()                   # another machine took the address
        with self.assertRaises(Offline):
            self.finder()
        self.usb, self.now = True, 110
        self.assertTrue(self.finder().usb)

    def test_without_an_address_it_stays_usb_only(self):
        self.usb = False
        with self.assertRaises(Offline):
            self.finder()
        for text in ("{", '{"addresses": ["8.8.8.8", "127.0.0.1", "x", 5]}'):
            (self.folder / link.FILE).write_text(text)
            self.assertEqual(self.finder.settings(), ([], False))

    def test_the_network_can_be_preferred_with_usb_plugged_in(self):
        self.save("192.168.1.50", prefer="network")
        self.assertEqual(self.finder(), ("192.168.1.50", "192.168.1.27", "network", False))
        self.right, self.now = set(), 100
        self.assertTrue(self.finder().usb)

    def test_addresses_are_learned_from_the_machine(self):
        class Told:
            def _call(self, *_):
                return b'{"eth0-ip":"192.168.1.50","eth0:0-ip":"169.254.2.1","wlan0-ip":"192.168.1.51","usb0-ip":"201.234.3.1"}'
        self.assertTrue(self.finder.learn(Told()))
        self.assertFalse(self.finder.learn(Told()))
        self.assertEqual(self.finder.settings(), (["192.168.1.50", "192.168.1.51"], False))
        if os.name != "nt":
            self.assertEqual((self.folder / link.FILE).stat().st_mode & 0o777, 0o600)

    def test_the_driver_asks_the_finder_every_time(self):
        self.save("192.168.1.50")
        machine = Machine(find=self.finder)
        self.assertEqual((machine.host, machine.source), (DEVICE, HOST))
        self.usb, self.now = False, 10
        self.assertEqual((machine.host, machine.source), ("192.168.1.50", "192.168.1.27"))


if __name__ == "__main__":
    unittest.main()
