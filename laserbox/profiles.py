"""Which Laserbox models this driver may work with, and how far each one was tried.

The answer to GET /system?action=version_v2 names the machine family (the first
letters of its serial number), the variant, and the software versions. The maker's
update files list the same software for four variants of the 40.15 family. Only one
real machine was ever used with this driver.
"""
from __future__ import annotations

from dataclasses import dataclass
import json

TESTED_SERVICE = "40.15.022.01.ht1"     # the only machine software this driver ran with
TESTED_MOTION = "40.15.002.03.113"
FAMILY = ("MLP", "MLD", "MLN", "MLR")   # share one software package. MLM is another machine


@dataclass(frozen=True)
class Profile:
    variant: str
    name: str
    status: str                         # "tested", "untested" or "refused"
    width: float = 490.0                # mm of bed that LightBurn may use
    height: float = 290.0
    reason: str = ""                    # one sentence for the owner


PROFILES = {p.variant: p for p in (
    Profile("V_low_ST407", "Laserbox (low power purifier, ST407 motion board)", "tested",
            reason="This model was tested with one real machine."),
    Profile("V_low_GD407", "Laserbox (low power purifier, GD407 motion board)", "untested",
            reason="It runs the same main software and takes the same job files, but its motion board has another "
                   "chip with its own software, and nobody has tried this driver with it."),
    Profile("V_high", "Laserbox (high power purifier)", "untested",
            reason="It lists the same main and motion software and differs in its purifier, but nobody has tried "
                   "this driver with it."),
    Profile("V1", "Laserbox V1", "refused",
            reason="This name does not say which motion board is inside, and two different machine families use it."),
)}


def _parsed(answer):
    if isinstance(answer, (bytes, bytearray, str)):
        try:
            answer = json.loads(answer)
        except (ValueError, RecursionError):
            answer = None
    return answer if isinstance(answer, dict) else {}


def profile_for(version_answer) -> Profile:
    """The profile for a version answer, as bytes or as a dict. Never raises: unknown is refused."""
    answer = _parsed(version_answer)
    serial, variant = answer.get("machine_type"), answer.get("sub_version")
    variant = variant[:40] if isinstance(variant, str) and variant.isprintable() else "unknown"
    if not isinstance(serial, str) or not serial:
        return Profile(variant, "Unknown machine", "refused",
                       reason="The answer does not look like one from an original Laserbox.")
    if serial.startswith("MLM"):
        return Profile(variant, "MLM machine", "refused",
                       reason="MLM is another machine family with other software. This driver does not know it.")
    if not serial.startswith(FAMILY):
        return Profile(variant, "Unknown machine", "refused",
                       reason="It is not one of the original Laserbox machines this driver knows.")
    found = PROFILES.get(variant)
    if found is None:
        return Profile(variant, "Unknown Laserbox", "refused", reason="This driver does not know this variant.")
    if found.status == "tested" and not serial.startswith("MLP"):
        return Profile(variant, found.name, "untested",
                       reason=f"It has the tested electronics, but is a {serial[:3]} machine. Only an MLP was tried.")
    return found


def firmware_note(found):
    """A sentence when the machine's software is not the one that was tried, or None.

    `found` is a version answer or what connect.device.identity() returns.
    """
    found = _parsed(found)
    versions = found.get("versions", found.get("version"))
    versions = versions if isinstance(versions, dict) else {}
    service = versions.get("master_h3_laserservice")
    if not isinstance(service, str) or not service:
        return f"The Laserbox did not say which software it runs. This driver was tried only with {TESTED_SERVICE}."
    if service != TESTED_SERVICE:
        return (f"The Laserbox runs software {service[:40]}. This driver was tried only with {TESTED_SERVICE}. "
                "Start with a frame and stay at the machine.")
    motion = versions.get("motion_st407_app")
    if isinstance(motion, str) and motion and motion != TESTED_MOTION:
        return (f"The motion board runs software {motion[:40]}. This driver was tried only with {TESTED_MOTION}. "
                "Start with a frame and stay at the machine.")
    return None
