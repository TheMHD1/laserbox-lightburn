"""Look for a Laserbox. Reads only the version answer and changes nothing anywhere."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import ipaddress
import json
import socket
from typing import NamedTuple

from . import paths
from .connect.device import DEVICE, Offline, local_address, request, simulator, usb_address
from .connect.link import FIXED, VERSION, Finder, own_address, usable
from .profiles import Profile, profile_for

AT_ONCE = 64


class Found(NamedTuple):
    host: str                    # address of the machine
    via: str                     # "usb" or "network"
    variant: str                 # as the machine names it, for example "V_low_ST407"
    package: str                 # its software, or "unknown"
    serial_hash: str             # SHA-256 of the serial number
    profile: Profile             # profile.status: "tested", "untested" or "refused"


def ask(host, via="network", *, timeout=2.5, local=local_address):
    """The Found at this address. Raises Offline when nothing there answers like a Laserbox."""
    source = usb_address(local) if via == "usb" else own_address(host, local)
    raw = request(host, 8080, "GET", VERSION, source=source, timeout=timeout)
    try:
        answer = json.loads(raw)
        serial, variant = answer["machine_type"], answer["sub_version"]
        if not isinstance(serial, str) or not isinstance(variant, str) or not serial:
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise Offline(f"The device at {host} is not a Laserbox.") from exc
    versions = answer.get("version") if isinstance(answer.get("version"), dict) else {}
    package = versions.get("master_h3_laserservice") or answer.get("package_version")
    profile = profile_for(answer)
    return Found(host, via, profile.variant, package[:60] if isinstance(package, str) and package else "unknown",
                 hashlib.sha256(serial.encode()).hexdigest(), profile)


def networks(local=local_address):
    """The private /24 networks this computer is on, without the Laserbox's own USB network."""
    own = {local("192.0.2.1")}               # the way out to the internet. Nothing is sent
    try:
        own |= {item[4][0] for item in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
    except OSError:
        pass
    return sorted({ipaddress.ip_network(a + "/24", strict=False) for a in own if usable(a)}), own


def discover(ip=None, scan=False, progress=None):
    """Every Laserbox that answers, as a list of Found: USB first, then the network.

    Tries USB, the saved addresses, the fixed address of the network port and `ip`. With
    `scan` also every address in the /24 networks this computer is on. One machine can be
    in the list twice, on USB and on the network, with the same serial_hash. `progress`
    is called with one sentence before each step. Raises ValueError for an unusable `ip`.
    """
    say = progress or (lambda text: None)
    found, seen = [], set()

    def look(hosts, timeout):
        def one(host):
            try:
                return ask(host, timeout=timeout)
            except (Offline, OSError):
                return None
        hosts = [h for h in dict.fromkeys(hosts) if not (h in seen or seen.add(h))]
        if hosts:
            with ThreadPoolExecutor(min(AT_ONCE, len(hosts))) as pool:
                found.extend(item for item in pool.map(one, hosts) if item)

    if ip is not None and usable(ip) is None and ip != FIXED:
        raise ValueError("Give an address of your own network, for example 192.168.1.50.")
    say("Looking on USB.")
    try:
        usb_address()
        found.append(ask(DEVICE, "usb"))
    except Offline:
        pass
    if simulator() is not None:
        return found
    say("Looking at the known network addresses.")
    look(([ip] if ip else []) + Finder(paths.private()).settings()[0] + [FIXED], 2.5)
    if scan:
        for network in (nets := networks())[0]:
            say(f"Looking at every address in {network}. This takes a few seconds.")
            look([str(a) for a in network.hosts() if str(a) not in nets[1]], .8)
    return found
