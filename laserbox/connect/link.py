"""Where the Laserbox is: on USB, or on the network when USB is not there.

USB is preferred. A machine is used only after it has shown the same serial number and
software as the one that was set up (private/device.json), on USB as well as on the
network. Addresses are kept in private/laser-network.json and are learned from the
machine: {"addresses": ["192.168.1.50", "192.168.1.51"], "prefer": "usb"}.

The Laserbox itself asks for no password on any network. Anyone who reaches it can
start it, with or without this program.
"""
from __future__ import annotations

from collections import namedtuple
import ipaddress
import json
import threading
import time

from ..paths import write_private
from .device import DEVICE, USB_NET, Offline, WrongMachine, difference, identity, local_address, request, usb_address

FILE = "laser-network.json"
FIXED = "169.254.2.1"       # an address the network port of every Laserbox has besides its own
KEEP = 3.0                  # seconds one answer is used
CHECK = 60.0                # an address shows its serial number again after this
VERSION = "/system?action=version_v2"
Link = namedtuple("Link", "device host interface usb")


def usable(text):
    """A private IPv4 address as text, or None."""
    if not isinstance(text, str):
        return None
    try:
        found = ipaddress.IPv4Address(text)
    except (ValueError, TypeError):
        return None
    ok = found.is_private and not (found.is_loopback or found.is_link_local or found.is_unspecified
                                   or found.is_multicast or found.is_reserved)
    return str(found) if ok else None


def own_address(target, local=local_address):
    """This computer's address for reaching a network address. Raises Offline.

    The Laserbox's USB port can offer itself as a way to other networks. It is not one,
    so then the address of the normal network connection is used.
    """
    for goal in (target, "192.0.2.1"):       # the second is reserved for examples. Nothing is sent to it
        found = local(goal)
        if found and not ipaddress.ip_address(found).is_unspecified and ipaddress.ip_address(found) not in USB_NET:
            return found
    raise Offline("This computer has no network connection.")


class Finder:
    def __init__(self, folder, *, local=local_address, clock=time.monotonic):
        self.folder, self.local, self.clock = folder, local, clock
        self.lock = threading.Lock()
        self.answer, self.at = None, float("-inf")
        self.good, self.good_at = None, float("-inf")        # the network address that was checked last
        self.usb_at = None                   # when the machine on USB was checked last

    def settings(self):
        try:
            found = json.loads((self.folder / FILE).read_bytes())
            addresses = [a for a in map(usable, found["addresses"]) if a][:4]
            return addresses, found.get("prefer") == "network"
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return [], False

    def __call__(self):
        """The present Link. Raises Offline."""
        with self.lock:
            if self.clock() - self.at < KEEP:
                if isinstance(self.answer, Offline):
                    raise self.answer
                return self.answer
            try:
                self.answer = self._find()
            except Offline as exc:
                self.answer = exc
            self.at = self.clock()
            if isinstance(self.answer, Offline):
                raise self.answer
            return self.answer

    def _find(self):
        addresses, network_first = self.settings()
        usb = None
        if not network_first:
            try:
                return self._usb()
            except Offline as exc:
                if not addresses:
                    raise
                usb = exc
        reason = usb
        if self.good in addresses and self.clock() - self.good_at < CHECK:
            addresses = [self.good]
        elif self.good in addresses:
            addresses.sort(key=lambda a: a != self.good)
        for address in addresses:
            try:
                return self._network(address)
            except Offline as exc:
                self.good, reason = None, exc
        if network_first:
            try:
                return self._usb()
            except Offline as exc:
                reason = reason or exc
        if isinstance(usb, WrongMachine):
            reason = usb
        raise type(reason)(f"The Laserbox is on neither USB nor the network. {reason}")

    def _usb(self):
        """Once the machine on USB is known, only another machine there or a pulled cable changes
        that. A slow answer must not stand between Stop and the machine."""
        try:
            link = Link(DEVICE, usb_address(self.local), "usb", True)
        except Offline:
            self.usb_at = None
            raise
        if self.usb_at is None or self.clock() - self.usb_at >= CHECK:
            try:
                self._same_machine(link)
            except WrongMachine:
                self.usb_at = None
                raise
            except Offline:
                if self.usb_at is None:
                    raise
            self.usb_at = self.clock()
        return link

    def _network(self, address):
        link = Link(address, own_address(address, self.local), "network", False)
        if self.good != address or self.clock() - self.good_at >= CHECK:
            self._same_machine(link)
            self.good, self.good_at = address, self.clock()
        return link

    def bound(self):
        """identity() of the machine this computer was set up for. Raises Offline."""
        try:
            found = json.loads((self.folder / "device.json").read_bytes())["identity"]
            found["serial_sha256"], found["variant"]
            return found
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise Offline("This computer does not know its Laserbox yet. Run: laserbox setup") from exc

    def _same_machine(self, link):
        bound = self.bound()
        try:
            found = identity(request(link.device, 8080, "GET", VERSION, source=link.host, timeout=2.5))
        except WrongMachine:
            raise
        except Offline as exc:
            where = "on USB" if link.usb else "at " + link.device
            raise Offline(f"No answer from the Laserbox {where}. Check its power and cable. If its network address "
                          "changed, plug in USB or run: laserbox find --scan") from exc
        why = difference(found, bound)
        if why:
            raise WrongMachine(why)

    def learn(self, machine):
        """Ask the machine for its own addresses and keep them. True when they changed."""
        try:
            found = json.loads(machine._call("GET", "/net?action=ifconfig"))
            new = [a for a in (usable(found.get(k)) for k in ("eth0-ip", "wlan0-ip")) if a]
        except (Offline, ValueError, AttributeError):
            return False
        return self.save(new)

    def save(self, addresses):
        old, network_first = self.settings()
        if not addresses or addresses == old:
            return False
        write_private(self.folder / FILE, json.dumps(
            {"addresses": addresses, "prefer": "network" if network_first else "usb"}))
        return True
