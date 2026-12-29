"""Deterministic stock Laserbox ZIP-job staging helpers.

The stock application uploads a ZIP containing ``gcodes.txt``.  These helpers
only build and validate the request bytes.  They do not contact a machine or
start a job.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io
import re
from urllib.parse import urlencode
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


class JobBundleError(ValueError):
    """Invalid job content or request metadata."""


MAC_RE = re.compile(r"^[0-9A-Fa-f]{12}$")


def _job_id(value: str) -> str:
    value = str(value).strip()
    if not value or len(value) > 128 or any(char in value for char in "/\\\x00\r\n"):
        raise JobBundleError("job_id must be a non-empty safe identifier")
    return value


def _mac(value: str) -> str:
    value = str(value).strip()
    normalized = value.replace(":", "").replace("-", "")
    if not MAC_RE.fullmatch(normalized):
        raise JobBundleError("pc_mac must contain exactly six hexadecimal octets")
    return normalized.lower()


@dataclass(frozen=True)
class JobBundle:
    """Deterministic ZIP job bytes and its upload metadata."""

    job_id: str
    gcode: bytes
    zip_bytes: bytes
    sha256: str

    @property
    def size(self) -> int:
        return len(self.zip_bytes)

    def upload_path(self, *, pc_mac: str | None = None) -> str:
        params: dict[str, str] = {"action": "upload", "id": self.job_id, "zip": "true"}
        if pc_mac is not None:
            params["mac"] = _mac(pc_mac)
        return "/cnc/data?" + urlencode(sorted(params.items()))


def build_job_bundle(gcode: str | bytes, *, job_id: str) -> JobBundle:
    """Build a reproducible ZIP containing exactly ``gcodes.txt``."""
    safe_id = _job_id(job_id)
    raw = gcode.encode("utf-8") if isinstance(gcode, str) else bytes(gcode)
    if not raw:
        raise JobBundleError("gcode cannot be empty")
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise JobBundleError("gcode must be UTF-8") from exc

    buffer = io.BytesIO()
    info = ZipInfo("gcodes.txt", date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = ZIP_DEFLATED
    info.create_system = 3
    info.external_attr = 0o100644 << 16
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED, compresslevel=9) as archive:
        archive.writestr(info, raw)
    payload = buffer.getvalue()
    return JobBundle(safe_id, raw, payload, hashlib.sha256(payload).hexdigest())


def validate_upload_metadata(job_id: str, *, pc_mac: str | None = None) -> dict[str, str]:
    """Validate and return canonical upload query fields without networking."""
    fields = {"action": "upload", "id": _job_id(job_id), "zip": "true"}
    if pc_mac is not None:
        fields["mac"] = _mac(pc_mac)
    return fields
