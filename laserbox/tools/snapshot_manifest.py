#!/usr/bin/env python3
"""Build canonical manifests and a restore plan for snapshots."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .classify_machine_snapshot import classify_snapshot


CALIBRATION_FILES = (
    "points.json",
    "laser_calibration.txt",
    "global_calib.json",
    "cam_calibration.zip",
    "otherSetting.json",
)


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def file_record(path: Path, *, expected: dict[str, Any] | None = None) -> dict[str, Any]:
    record: dict[str, Any] = {"path": str(path), "present": path.is_file()}
    if path.is_file():
        record["size"] = path.stat().st_size
        record["sha256"] = digest(path)
    if expected:
        if "size" in expected:
            record["expected_size"] = expected["size"]
        if "sha256" in expected:
            record["expected_sha256"] = expected["sha256"]
        record["matches_snapshot"] = (
            path.is_file()
            and record.get("size") == expected.get("size")
            and record.get("sha256") == expected.get("sha256")
        )
    return record


def _extract_mac(text: str) -> str | None:
    match = re.search(r"(?i)(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}", text)
    return match.group(0).lower().replace("-", ":") if match else None


def build_manifest(snapshot: Path) -> dict[str, Any]:
    snapshot_json = snapshot / "snapshot.json"
    if not snapshot_json.is_file():
        raise FileNotFoundError(snapshot_json)
    source = json.loads(snapshot_json.read_text(encoding="utf-8"))
    if not isinstance(source, dict) or source.get("read_only") is not True:
        raise ValueError("snapshot.json must declare read_only=true")

    responses = snapshot / "responses"
    config = snapshot / "config"
    files: dict[str, Any] = {}
    errors: list[str] = []
    for name, metadata in sorted((source.get("endpoints") or {}).items()):
        if not name or name in {".", ".."} or Path(name).name != name:
            raise ValueError("invalid snapshot entry name")
        expected = metadata if isinstance(metadata, dict) and "error" not in metadata else None
        path = responses / f"{name}.bin"
        if path.is_symlink() or path.parent.is_symlink():
            raise ValueError("snapshot entries must be regular files")
        if not expected and path.exists():
            errors.append(f"{name} present despite missing/error metadata")
        record = file_record(path, expected=expected)
        files[f"responses/{name}.bin"] = record
        if expected and not record.get("matches_snapshot"):
            errors.append(f"responses/{name}.bin does not match snapshot metadata")
    for name, metadata in sorted((source.get("files") or {}).items()):
        if not name or name in {".", ".."} or Path(name).name != name:
            raise ValueError("invalid snapshot entry name")
        expected = metadata if isinstance(metadata, dict) and metadata.get("present") else None
        path = config / name
        if path.is_symlink() or path.parent.is_symlink():
            raise ValueError("snapshot entries must be regular files")
        if not expected and path.exists():
            errors.append(f"{name} present despite missing/error metadata")
        record = file_record(path, expected=expected)
        files[f"config/{name}"] = record
        if expected and not record.get("matches_snapshot"):
            errors.append(f"config/{name} does not match snapshot metadata")

    mac_text = ""
    mac_path = responses / "mac.bin"
    if mac_path.is_file():
        mac_text = mac_path.read_text(encoding="utf-8", errors="replace")
    calibration = {name: files.get(f"config/{name}", {"path": str(config / name), "present": False}) for name in CALIBRATION_FILES}
    version_records: dict[str, Any] = {}
    for name in ("version_v2", "version"):
        record = files.get(f"responses/{name}.bin", {"path": str(responses / f"{name}.bin"), "present": False})
        path = responses / f"{name}.bin"
        version_records[name] = dict(record)
        if path.is_file():
            version_records[name]["text"] = _read(path)
    manifest = {
        "schema": 1,
        "read_only": True,
        "source_snapshot": str(snapshot),
        "captured_utc": source.get("captured_utc"),
        "base_url": source.get("base_url"),
        "identity": {
            "mac": _extract_mac(mac_text),
            "machine_type": _read(config / "machinetype.txt"),
            "hardware_type": _read(config / "hardwareType.txt"),
            "classification": classify_snapshot(snapshot),
        },
        "versions": {
            name: version_records[name]
            for name in version_records
        },
        "calibration": calibration,
        "files": files,
        "errors": errors,
        "integrity": {"valid": not errors, "error_count": len(errors)},
    }
    canonical = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    manifest["canonical_sha256"] = hashlib.sha256(canonical).hexdigest()
    return manifest


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip("\x00 \r\n\t")
    except OSError:
        return ""


def restore_plan(manifest: dict[str, Any]) -> dict[str, Any]:
    actions = []
    for name, record in sorted(manifest.get("calibration", {}).items()):
        actions.append(
            {
                "path": f"/config/{name}",
                "source_present": bool(record.get("present")),
                "source_sha256": record.get("sha256"),
                "source_size": record.get("size"),
                "operation": "restore_after_review",
                "status": "planned",
            }
        )
    return {
        "schema": 1,
        "read_only": True,
        "mode": "restore-plan",
        "source_snapshot": manifest.get("source_snapshot"),
        "identity": manifest.get("identity"),
        "actions": actions,
        "reason": "Restore plan generated from the snapshot manifest.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--restore-plan", type=Path)
    args = parser.parse_args()
    manifest = build_manifest(args.snapshot)
    args.manifest.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if args.restore_plan:
        args.restore_plan.write_text(json.dumps(restore_plan(manifest), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(manifest, indent=2, sort_keys=True))
    return 0 if manifest["integrity"]["valid"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
