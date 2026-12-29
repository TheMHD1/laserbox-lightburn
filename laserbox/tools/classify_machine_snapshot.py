#!/usr/bin/env python3
"""Classify a saved Laserbox read-only snapshot without contacting hardware.

The classifier is deliberately fail-closed. It uses machine type,
``machine_desc.conf``, and captured firmware version responses together. A
result never authorizes a firmware write.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any


VARIANTS: dict[str, dict[str, Any]] = {
    "original_high": {
        "package_family": "original-40.15",
        "expected_roles": ["motion_stm32", "rgb"],
    },
    "original_low": {
        "package_family": "original-40.15",
        "expected_roles": ["motion_stm32", "motion_gd32", "rgb", "y1"],
    },
    "mlm_mini": {
        "package_family": "mlm-40.18",
        "expected_roles": ["motion_stm32", "motion_gd32"],
    },
}


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip("\x00 \t\r\n")
    except OSError:
        return ""


def _read_version_text(snapshot: Path) -> str:
    paths = (
        snapshot / "responses" / "version_v2.bin",
        snapshot / "responses" / "version.bin",
        snapshot / "config" / "version.txt",
    )
    return "\n".join(value for value in (_read_text(path) for path in paths) if value)


def _parse_description(text: str) -> tuple[Any, str | None]:
    if not text:
        return {}, "missing machine_desc.conf"
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        return text, f"machine_desc.conf is not valid JSON: {exc.msg}"
    if not isinstance(value, dict):
        return value, "machine_desc.conf is not a JSON object"
    return value, None


def classify_snapshot(snapshot: Path) -> dict[str, Any]:
    """Return a fail-closed classification for a saved snapshot directory."""
    if not snapshot.is_dir():
        raise FileNotFoundError(snapshot)
    config = snapshot / "config"
    machine_type = _read_text(config / "machinetype.txt")
    machine_desc_text = _read_text(config / "machine_desc.conf")
    machine_desc, description_error = _parse_description(machine_desc_text)
    version_text = _read_version_text(snapshot)
    machine_upper = machine_type.upper()
    desc_lower = machine_desc_text.lower()
    signals: list[tuple[str, str]] = []
    errors: list[str] = []

    if "MLM" in machine_upper or "MACHINE_MINI" in machine_upper:
        signals.append(("mlm_mini", "machine type identifies MLM/MACHINE_MINI"))
    elif re.search(r"ML[PNR]|MACHINE_FIRST|LASERBOX", machine_upper):
        signals.append(("original_family", "machine type identifies original Laserbox family"))
    else:
        errors.append("machine type is missing or unrecognized")

    if "high power air purifier" in desc_lower:
        signals.append(("original_high", "hardware description identifies high-power purifier"))
    elif re.search(r"low power air purifier|low_power|sub_version.?low", desc_lower):
        signals.append(("original_low", "hardware description identifies low-power purifier"))
    elif "MLM" not in machine_upper and "MACHINE_MINI" not in machine_upper:
        if machine_desc_text:
            errors.append("hardware description does not identify HIGH or LOW purifier variant")
        else:
            errors.append("hardware description is missing")

    version_family: str | None = None
    if "40.18" in version_text:
        version_family = "mlm_mini"
        signals.append((version_family, "captured version response contains 40.18"))
    elif "40.15" in version_text:
        version_family = "original_family"
        signals.append((version_family, "captured version response contains 40.15"))
    else:
        errors.append("captured version response is missing or has no known 40.15/40.18 family")

    named = {name for name, _ in signals if name in VARIANTS or name == "original_family"}
    variant_signals = {name for name in named if name in VARIANTS}
    family_signals = {name for name in named if name == "original_family"}
    conflicts: list[str] = []
    if "mlm_mini" in variant_signals and ("original_high" in variant_signals or "original_low" in variant_signals):
        conflicts.append("MLM and original hardware signals conflict")
    if version_family == "mlm_mini" and ("original_high" in variant_signals or "original_low" in variant_signals):
        conflicts.append("40.18 version conflicts with original hardware description")
    if version_family == "original_family" and "mlm_mini" in variant_signals:
        conflicts.append("40.15 version conflicts with MLM machine type")
    if "mlm_mini" in variant_signals and family_signals:
        conflicts.append("machine type contains both MLM and original-family markers")

    sub_version = None
    motion_role = None
    live_text = _read_text(snapshot / "responses" / "version_v2.bin")
    reported_id = _read_text(snapshot / "responses" / "machine_type.bin")
    if reported_id and reported_id != machine_type:
        conflicts.append("live machine ID differs from stored machine ID")
    if {"original_high", "original_low"} <= variant_signals:
        conflicts.append("conflicting purifier types")
    if "40.15" in version_text and "40.18" in version_text:
        conflicts.append("mixed firmware families")
    if live_text.startswith("{"):
        try:
            live = json.loads(live_text)
        except ValueError:
            errors.append("invalid live version JSON")
        else:
            sub_version = live.get("sub_version")
            if live.get("machine_type") != machine_type:
                conflicts.append("version_v2 machine ID differs from stored machine ID")
            if "original_family" in family_signals:
                branches = {
                    "V_low_ST407": ("original_low", "motion_st407_app", "motion_stm32"),
                    "V_low_GD407": ("original_low", "motion_gd407_app", "motion_gd32"),
                    "V_high": ("original_high", "motion_st407_app", "motion_stm32"),
                }
                branch = branches.get(sub_version) if isinstance(sub_version, str) else None
                if not branch:
                    errors.append("unknown live sub_version")
                else:
                    variant, key, role = branch
                    versions = live.get("version")
                    if variant not in variant_signals:
                        conflicts.append("live sub_version disagrees with hardware description")
                    if (not isinstance(versions, dict) or
                            {k for k in versions if k.startswith("motion_")} != {key} or
                            not str(versions.get(key)).startswith("40.15.")):
                        conflicts.append("motion application disagrees with live sub_version")
                    else:
                        motion_role = role

    if conflicts:
        classification = "ambiguous"
        confidence = "conflict"
        package_family = None
        expected_roles: list[str] = []
    elif "mlm_mini" in variant_signals and version_family == "mlm_mini" and not errors:
        classification = "mlm_mini"
        confidence = "high"
        package_family = VARIANTS[classification]["package_family"]
        expected_roles = VARIANTS[classification]["expected_roles"]
    elif "original_high" in variant_signals and version_family == "original_family" and not errors:
        classification = "original_high"
        confidence = "high"
        package_family = VARIANTS[classification]["package_family"]
        expected_roles = VARIANTS[classification]["expected_roles"]
    elif "original_low" in variant_signals and version_family == "original_family" and not errors:
        classification = "original_low"
        confidence = "high"
        package_family = VARIANTS[classification]["package_family"]
        expected_roles = VARIANTS[classification]["expected_roles"]
    else:
        classification = "unknown"
        confidence = "incomplete"
        package_family = None
        expected_roles = []

    if confidence == "high" and motion_role:
        expected_roles = [r for r in expected_roles if not r.startswith("motion_") or r == motion_role]

    return {
        "sub_version": sub_version,
        "motion_role": motion_role if confidence == "high" else None,
        "schema": 1,
        "snapshot": str(snapshot),
        "classification": classification,
        "confidence": confidence,
        "package_family": package_family,
        "expected_roles": expected_roles,
        "signals": [{"name": name, "reason": reason} for name, reason in signals],
        "errors": errors,
        "conflicts": conflicts,
        "observed": {
            "machine_type": machine_type,
            "machine_desc": machine_desc,
            "version_text_present": bool(version_text),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = classify_snapshot(args.snapshot)
    rendered = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0 if result["classification"] not in {"unknown", "ambiguous"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
