"""Small, dependency-free client for the LightBurn REST API.

This module implements the public LightBurn API (API 1.0/1.1). A pairing
secret grants capabilities, and authenticated requests use the minute HMAC
token described by the API contract::

    hex(HMAC-SHA256(secret, str(floor(unix_time / 60))))

The API returns file-import results asynchronously.  ``upload_file`` therefore
returns the ``202`` acknowledgement; callers can observe ``file_imported`` via
``iter_events`` or use ``LightBurnWorkflow.import_design`` and then poll state.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import tempfile
import time
from typing import Any, Callable, Dict, Iterator, Mapping, Optional, Sequence, Union
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


CAPABILITIES = frozenset(("state", "project", "upload", "project_write"))
DEFAULT_BASE_URL = "http://127.0.0.1:19520"
DEFAULT_SECRET_PATH = "~/.config/laserbox-lightburn/lightburn.json"


class LightBurnError(RuntimeError):
    """An API, transport, or local validation failure."""

    def __init__(self, message: str, *, status: Optional[int] = None, body: bytes = b"") -> None:
        super().__init__(message)
        self.status = status
        self.body = body


def minute_token(secret: Union[str, bytes], unix_time: Optional[float] = None) -> str:
    """Return the Bearer token for ``secret`` and the current API minute.

    The secret is the opaque string returned by ``POST /api/connect`` and is
    encoded as UTF-8.  ``unix_time`` is injectable for deterministic tests.
    """

    if isinstance(secret, str):
        key = secret.encode("utf-8")
    elif isinstance(secret, bytes):
        key = secret
    else:
        raise TypeError("secret must be str or bytes")
    if not key:
        raise ValueError("secret must not be empty")
    minute = int((time.time() if unix_time is None else unix_time) // 60)
    return hmac.new(key, str(minute).encode("ascii"), hashlib.sha256).hexdigest()


class SecretStore:
    """Persist one LightBurn pairing secret with owner-only permissions.

    The file contains metadata as well as the opaque secret so a CLI invocation
    can reconstruct a client without placing credentials in command history.
    Existing files are never printed and are rejected if they are not regular
    files.  On POSIX, a newly-created or replaced file is chmod 0600.
    """

    def __init__(self, path: Union[str, os.PathLike[str]] = DEFAULT_SECRET_PATH) -> None:
        self.path = Path(path).expanduser()

    def load(self) -> Dict[str, Any]:
        try:
            if not self.path.is_file():
                raise LightBurnError(f"secret file does not exist: {self.path}")
            with self.path.open("r", encoding="utf-8") as handle:
                value = json.load(handle)
        except (OSError, ValueError) as exc:
            raise LightBurnError(f"could not read secret file {self.path}: {exc}") from exc
        if not isinstance(value, dict) or not isinstance(value.get("secret"), str) or not value["secret"]:
            raise LightBurnError(f"invalid LightBurn secret file: {self.path}")
        return value

    def save(
        self,
        secret: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        application_name: str = "Laserbox bridge",
        capabilities: Sequence[str] = ("state", "project", "upload"),
    ) -> None:
        if not isinstance(secret, str) or not secret:
            raise ValueError("secret must be a non-empty string")
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        payload = {
            "base_url": base_url,
            "application_name": application_name,
            "capabilities": list(capabilities),
            "secret": secret,
        }
        # Write and replace in the same directory, avoiding a partially-written
        # credential file if a process exits while saving.
        fd, temporary = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=str(self.path.parent), text=True)
        try:
            if os.name != "nt":
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        except Exception:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise


class LightBurnClient:
    """A standard-library LightBurn API client.

    ``opener`` is an optional urllib-compatible object exposing ``open``.  It
    exists for offline mock tests and for callers that need a custom proxy; no
    network request is made during construction.
    """

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        secret: Optional[str] = None,
        *,
        timeout: float = 10.0,
        opener: Any = None,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        if not isinstance(base_url, str) or not base_url.startswith(("http://", "https://")):
            raise ValueError("base_url must be an http:// or https:// URL")
        self.base_url = base_url.rstrip("/")
        self.secret = secret
        self.timeout = timeout
        self._opener = opener or _UrlOpenAdapter()
        # Resolve the default at construction time so tests and embedders can
        # inject/patch the clock without relying on a stale bound default.
        self._clock = clock or time.time

    @classmethod
    def from_store(cls, store: SecretStore, *, opener: Any = None, timeout: float = 10.0) -> "LightBurnClient":
        config = store.load()
        return cls(config.get("base_url", DEFAULT_BASE_URL), config["secret"], opener=opener, timeout=timeout)

    def _url(self, path: str) -> str:
        if not path.startswith("/"):
            path = "/" + path
        return self.base_url + path

    def token(self, unix_time: Optional[float] = None) -> str:
        """Return the current Bearer token for this client's pairing secret."""

        if not self.secret:
            raise LightBurnError("pair with LightBurn before making authenticated requests")
        return minute_token(self.secret, self._clock() if unix_time is None else unix_time)

    def _headers(self, headers: Optional[Mapping[str, str]], *, auth: bool) -> Dict[str, str]:
        result = {"Accept": "application/json", "User-Agent": "laserbox-lightburn-laserbox/1"}
        if auth:
            result["Authorization"] = "Bearer " + self.token()
        if headers:
            result.update(headers)
        return result

    def _open(
        self,
        method: str,
        path: str,
        *,
        body: Optional[bytes] = None,
        headers: Optional[Mapping[str, str]] = None,
        auth: bool = True,
    ) -> Any:
        request = Request(self._url(path), data=body, headers=self._headers(headers, auth=auth), method=method)
        try:
            return self._opener.open(request, timeout=self.timeout)
        except HTTPError as exc:
            body_data = exc.read() if hasattr(exc, "read") else b""
            detail = _error_detail(body_data)
            raise LightBurnError(f"LightBurn API {exc.code}: {detail}", status=exc.code, body=body_data) from exc
        except (URLError, OSError, TimeoutError) as exc:
            raise LightBurnError(f"could not reach LightBurn at {self.base_url}: {exc}") from exc

    @staticmethod
    def _read_response(response: Any) -> tuple[int, bytes]:
        try:
            raw_status = getattr(response, "status", None)
            if raw_status is None:
                raw_status = response.getcode()
            status = int(raw_status)
        except (AttributeError, TypeError, ValueError):
            status = 200
        body = response.read()
        return status, body

    @staticmethod
    def _close_response(response: Any) -> None:
        close = getattr(response, "close", None)
        if callable(close):
            close()

    def _request_json(self, method: str, path: str, **kwargs: Any) -> Any:
        response = self._open(method, path, **kwargs)
        try:
            status, body = self._read_response(response)
            if not 200 <= status < 300:
                raise LightBurnError(f"LightBurn API returned HTTP {status}: {_error_detail(body)}", status=status, body=body)
            if not body:
                return None
            try:
                return json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise LightBurnError(f"LightBurn returned invalid JSON: {exc}", status=status, body=body) from exc
        finally:
            self._close_response(response)

    def pair(
        self,
        application_name: str = "Laserbox bridge",
        capabilities: Sequence[str] = ("state", "project", "upload"),
    ) -> str:
        """Request user-confirmed pairing and set this client's shared secret."""

        if not isinstance(application_name, str) or not application_name.strip():
            raise ValueError("application_name must not be empty")
        caps = list(capabilities)
        if not caps or any(cap not in CAPABILITIES for cap in caps) or len(set(caps)) != len(caps):
            raise ValueError(f"capabilities must be unique values from {sorted(CAPABILITIES)}")
        result = self._request_json(
            "POST",
            "/api/connect",
            body=json.dumps({"application_name": application_name, "capabilities": caps}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            auth=False,
        )
        if not isinstance(result, dict) or not isinstance(result.get("secret"), str) or not result["secret"]:
            raise LightBurnError("LightBurn pairing response did not contain a secret")
        self.secret = result["secret"]
        return self.secret

    def save_pairing(
        self,
        store: SecretStore,
        application_name: str = "Laserbox bridge",
        capabilities: Sequence[str] = ("state", "project", "upload"),
    ) -> str:
        secret = self.pair(application_name, capabilities)
        store.save(secret, base_url=self.base_url, application_name=application_name, capabilities=capabilities)
        return secret

    def status(self) -> Any:
        return self._request_json("GET", "/api/status")

    def project(self) -> Any:
        return self._request_json("GET", "/api/project")

    def cuts(self) -> Any:
        """Read cut settings in the project's current LightBurn display units."""
        return self._request_json("GET", "/api/cuts")

    def layers(self) -> Any:
        return self._request_json("GET", "/api/layers")

    def material_library(self) -> Any:
        return self._request_json("GET", "/api/material-library")

    def saved_positions(self) -> Any:
        return self._request_json("GET", "/api/goto/saved")

    def jog_settings(self) -> Any:
        return self._request_json("GET", "/api/jog/settings")

    def units(self) -> Any:
        return self._request_json("GET", "/api/units")

    def position(self) -> Any:
        return self._request_json("GET", "/api/position")

    def overlay_metadata(self) -> Any:
        """Inspect the existing workspace overlay. Never requests a camera capture."""
        return self._request_json("GET", "/api/overlay/metadata")

    def poll_events(self) -> Any:
        return self._request_json("GET", "/api/events/poll")

    # Short aliases are convenient when this client is embedded in a bridge
    # whose existing API uses ``poll``/``upload`` naming.
    def poll(self) -> Any:
        return self.poll_events()

    def iter_events(self) -> Iterator[Dict[str, Any]]:
        """Yield parsed Server-Sent Events until LightBurn closes the stream."""

        response = self._open("GET", "/api/events", headers={"Accept": "text/event-stream"})
        try:
            raw_status = getattr(response, "status", None)
            if raw_status is None:
                try:
                    raw_status = response.getcode()
                except AttributeError:
                    raw_status = 200
            if int(raw_status) >= 400:
                body = response.read()
                raise LightBurnError(f"LightBurn API returned HTTP {raw_status}: {_error_detail(body)}", status=int(raw_status), body=body)
            event_name: Optional[str] = None
            event_id: Optional[str] = None
            data: list[str] = []

            def emit() -> Optional[Dict[str, Any]]:
                nonlocal event_name, event_id, data
                if not data and event_name is None and event_id is None:
                    return None
                raw = "\n".join(data)
                result: Dict[str, Any] = {"event": event_name or "message", "data": raw}
                if event_id is not None:
                    result["id"] = event_id
                try:
                    result["data"] = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    pass
                event_name, event_id, data = None, None, []
                return result

            for line_bytes in response:
                line = line_bytes.decode("utf-8", errors="replace").rstrip("\r\n") if isinstance(line_bytes, bytes) else str(line_bytes).rstrip("\r\n")
                if not line:
                    event = emit()
                    if event is not None:
                        yield event
                    continue
                if line.startswith(":"):
                    continue
                field, _, value = line.partition(":")
                if value.startswith(" "):
                    value = value[1:]
                if field == "event":
                    event_name = value
                elif field == "id":
                    event_id = value
                elif field == "data":
                    data.append(value)
            event = emit()
            if event is not None:
                yield event
        finally:
            self._close_response(response)

    def upload_file(
        self,
        source: Union[str, os.PathLike[str], bytes, bytearray],
        *,
        filename: Optional[str] = None,
        replace: bool = False,
        position_x: Optional[Union[int, float]] = None,
        position_y: Optional[Union[int, float]] = None,
        coordinates: str = "workspace",
        origin: str = "center",
        group_shapes: bool = False,
    ) -> Any:
        """Upload SVG, DXF, or another LightBurn-supported file.

        The API accepts raw bytes and reports ``202 Accepted`` while import is
        in progress.  ``replace=True`` selects ``/api/file/open``; otherwise
        ``/api/file/upload`` imports into the current project.
        """

        if isinstance(source, (str, os.PathLike)):
            path = Path(source)
            try:
                body = path.read_bytes()
            except OSError as exc:
                raise LightBurnError(f"could not read design file {path}: {exc}") from exc
            filename = filename or path.name
        else:
            body = bytes(source)
            filename = filename or "upload.lbrn2"
        filename = os.path.basename(str(filename)).strip()
        if not filename or filename in (".", ".."):
            filename = "upload.lbrn2"
        if coordinates not in ("workspace", "screen"):
            raise ValueError("coordinates must be 'workspace' or 'screen'")
        if origin not in {
            "top-left", "top-center", "top-right", "middle-left", "center",
            "middle-right", "bottom-left", "bottom-center", "bottom-right",
        }:
            raise ValueError("origin is not a supported LightBurn anchor")
        if position_x is None and position_y is not None or position_x is not None and position_y is None:
            raise ValueError("position_x and position_y must be supplied together")
        if position_x is not None:
            try:
                finite = math.isfinite(float(position_x)) and math.isfinite(float(position_y))
            except (TypeError, ValueError) as exc:
                raise ValueError("position coordinates must be finite numbers") from exc
            if not finite:
                raise ValueError("position coordinates must be finite numbers")
        headers: Dict[str, str] = {
            "Content-Type": "application/octet-stream",
            "X-Filename": filename,
            "X-Group-Shapes": "true" if group_shapes else "false",
            "X-Coordinates": coordinates,
            "X-Origin": origin,
        }
        if position_x is not None:
            headers["X-Position-X"] = str(position_x)
            headers["X-Position-Y"] = str(position_y)
        return self._request_json("POST", "/api/file/open" if replace else "/api/file/upload", body=body, headers=headers)

    def upload_svg(self, source: Union[str, os.PathLike[str], bytes], **kwargs: Any) -> Any:
        return self.upload_file(source, **kwargs)

    def upload_dxf(self, source: Union[str, os.PathLike[str], bytes], **kwargs: Any) -> Any:
        return self.upload_file(source, **kwargs)

    def upload(self, source: Union[str, os.PathLike[str], bytes, bytearray], **kwargs: Any) -> Any:
        return self.upload_file(source, **kwargs)

    def open_file(self, source: Union[str, os.PathLike[str], bytes, bytearray], **kwargs: Any) -> Any:
        kwargs["replace"] = True
        return self.upload_file(source, **kwargs)


class LightBurnWorkflow:
    """Glue for a Laserbox bridge's design-import and observation workflow.

    It never starts, pauses, or stops a machine. ``import_design`` returns
    an asynchronous acknowledgement. Check the resulting project separately.
    """

    def __init__(self, client: LightBurnClient) -> None:
        self.client = client

    def import_design(self, path: Union[str, os.PathLike[str]], *, replace: bool = False, **placement: Any) -> Any:
        return self.client.upload_file(path, replace=replace, **placement)

    def observe(self) -> Dict[str, Any]:
        return {"status": self.client.status(), "project": self.client.project(), "events": self.client.poll_events()}


class _UrlOpenAdapter:
    def open(self, request: Request, timeout: float) -> Any:
        return urlopen(request, timeout=timeout)


def _error_detail(body: bytes) -> str:
    if not body:
        return "no response body"
    try:
        value = json.loads(body.decode("utf-8"))
        if isinstance(value, dict) and isinstance(value.get("error"), str):
            return value["error"]
    except (UnicodeDecodeError, json.JSONDecodeError):
        pass
    return body.decode("utf-8", errors="replace")[:300]


def _load_client(args: argparse.Namespace) -> tuple[LightBurnClient, Optional[SecretStore]]:
    store = SecretStore(args.secret_file)
    if args.command == "pair":
        return LightBurnClient(args.base_url), store
    client = LightBurnClient.from_store(store)
    if args.base_url:
        client.base_url = args.base_url.rstrip("/")
    return client, store


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="LightBurn REST client for Laserbox artwork import and state observation")
    parser.add_argument("--base-url", default=None, help="LightBurn API URL (default: stored URL or 127.0.0.1:19520)")
    parser.add_argument("--secret-file", default=DEFAULT_SECRET_PATH, help="owner-only pairing file")
    sub = parser.add_subparsers(dest="command", required=True)
    pair = sub.add_parser("pair", help="request user-confirmed pairing and persist the secret")
    pair.add_argument("--application-name", default="Laserbox bridge")
    pair.add_argument("--capability", action="append", dest="capabilities", choices=sorted(CAPABILITIES), default=None)
    sub.add_parser("status")
    sub.add_parser("project")
    sub.add_parser("poll")
    upload = sub.add_parser("upload", help="upload SVG/DXF or another supported file")
    upload.add_argument("file")
    upload.add_argument("--open", action="store_true", dest="replace", help="replace current project")
    upload.add_argument("--x", type=float, dest="position_x")
    upload.add_argument("--y", type=float, dest="position_y")
    upload.add_argument("--coordinates", choices=("workspace", "screen"), default="workspace")
    upload.add_argument("--origin", default="center")
    upload.add_argument("--group-shapes", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "pair":
            base_url = args.base_url or DEFAULT_BASE_URL
            client = LightBurnClient(base_url)
            capabilities = args.capabilities or ["state", "project", "upload"]
            client.save_pairing(SecretStore(args.secret_file), args.application_name, capabilities)
            print(json.dumps({"status": "paired", "base_url": client.base_url, "secret_file": str(Path(args.secret_file).expanduser())}))
        else:
            client, _ = _load_client(args)
            if args.command == "status":
                result = client.status()
            elif args.command == "project":
                result = client.project()
            elif args.command == "poll":
                result = client.poll_events()
            else:
                result = client.upload_file(args.file, replace=args.replace, position_x=args.position_x, position_y=args.position_y, coordinates=args.coordinates, origin=args.origin, group_shapes=args.group_shapes)
            print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except (LightBurnError, ValueError) as exc:
        parser.exit(2, f"lightburn: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
