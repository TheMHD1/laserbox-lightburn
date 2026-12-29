"""Small loopback-only adapter for the LightBurn 2.2 REST API."""
from __future__ import annotations

from pathlib import Path
import math
import threading
import time
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler

from .device import simulator
from ..lightburn_rest import LightBurnClient, LightBurnError, SecretStore, DEFAULT_BASE_URL

PROFILE = "Laserbox USB • Preview"
CAPS = ("state", "project", "upload")


SPEED_TO_MM_S = {"mm/s": 1, "mm/min": 1/60, "in/s": 25.4, "in/min": 25.4/60}


class NoRedirect(HTTPRedirectHandler):
    """Keep the paired API exchange on the configured local endpoint."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def cut_summary(cuts, project):
    """Keep numeric settings for in-use layers only. Never expose filenames or art."""
    units = project.get("units") or {}
    unit = units.get("speed") if isinstance(units, dict) else None
    factor = SPEED_TO_MM_S.get(unit) if isinstance(unit, str) else None

    def number(params, key):
        n = params.get(key)
        return n if type(n) in (int, float) and -1e9 < n < 1e9 and math.isfinite(n) else None

    layers = []
    for layer in cuts.get("cuts", []):
        if not isinstance(layer, dict) or layer.get("in_use") is not True:
            continue
        params = layer.get("params")
        if not isinstance(params, dict):
            params = {}
        speed = None if params.get("default_speed") else number(params, "speed")
        power = None if params.get("default_power1") else number(params, "max_power")
        layers.append({"slot": number(layer, "layer_index"), "enabled": layer.get("enabled") is True,
                       "mode": str(layer.get("mode", "unknown"))[:32], "peak_pct": power,
                       "speed_mm_s": round(speed*factor, 6) if factor and speed is not None else None,
                       "passes": number(params, "num_passes"), "hidden": layer.get("hidden") is True,
                       "sub_layers": bool(layer.get("sub_layers"))})
    return layers


class Companion:
    def __init__(self, private: Path):
        self.store = SecretStore(private / "lightburn.json")
        self.lock = threading.Lock()
        self.cache = None
        self.cached_at = float("-inf")

    def _client(self):
        if simulator() is not None:
            raise LightBurnError("LightBurn pairing is disabled in the simulator.")
        saved = self.store.load()
        if saved["base_url"] != DEFAULT_BASE_URL:
            raise LightBurnError("Local pairing required")
        return LightBurnClient(DEFAULT_BASE_URL, saved["secret"], timeout=2,
                               opener=build_opener(ProxyHandler({}), NoRedirect()))

    def status(self, force=False):
        with self.lock:
            if not force and self.cache and time.monotonic() - self.cached_at < 3:
                return self.cache.copy()
            result = {"paired": self.store.path.is_file(), "online": False, "selected": False}
            if result["paired"]:
                try:
                    client = self._client()
                    state = client.status()
                    if isinstance(state, dict) and isinstance(state.get("device_name"), str):
                        result.update(online=True, name=state["device_name"][:96],
                                      selected=state["device_name"] == PROFILE, link=state.get("connected") is True)
                    project = client.project()
                    if isinstance(project, dict):
                        result.update(shapes=project.get("shape_count"), modified=project.get("modified"))
                        if result["selected"]:
                            workspace = project.get("workspace") or {}
                            device = project.get("device") or {}
                            if isinstance(workspace, dict) and isinstance(device, dict):
                                laser = device.get("laser")
                                result["profile_matches"] = (
                                    device.get("name") == PROFILE and isinstance(laser, dict)
                                    and laser.get("controller") == "GRBL"
                                    and workspace.get("machine_size") == {"x":500,"y":300}
                                )
                            cuts = client.cuts()
                            if isinstance(cuts, dict):
                                result["layers"] = cut_summary(cuts, project)
                            try:
                                meta = client.overlay_metadata()
                                if isinstance(meta, dict) and all(
                                    type(meta.get(k)) is int and 0 < meta[k] <= 65535
                                    for k in ("width", "height")
                                ):
                                    result["overlay"] = {"width": meta["width"], "height": meta["height"],
                                                         "loaded": True}
                            except LightBurnError as exc:
                                if exc.status == 404:
                                    result["overlay"] = {"loaded": False}
                                elif exc.status == 401:
                                    raise
                except (LightBurnError, OSError, ValueError, KeyError) as exc:
                    result["reauthorize"] = getattr(exc, "status", None) == 401
            self.cache = result
            self.cached_at = time.monotonic()
            return result.copy()

    def pair(self):
        if simulator() is not None:
            raise LightBurnError("LightBurn pairing is disabled in the simulator.")
        # The consent dialog itself can remain open for 30 seconds.
        if self.store.path.exists() and not self.status(force=True).get("reauthorize"):
            raise LightBurnError("A local pairing exists. Start LightBurn and check its connection.")
        client = LightBurnClient(timeout=40, opener=build_opener(ProxyHandler({}), NoRedirect()))
        client.save_pairing(self.store, application_name="Laserbox dashboard", capabilities=CAPS)
        return self.status(force=True)

    def details(self):
        """Observe the local preview profile only. Suppress names and file paths."""
        def number(value):
            return value if type(value) in (int,float) and -1e9 < value < 1e9 and math.isfinite(value) else None
        def size(data,key):
            items=data.get(key) if isinstance(data,dict) else None
            return len(items) if isinstance(items,list) else None
        active=self.status(force=True)
        if not active.get("profile_matches") or not active.get("link"):
            raise ValueError("Choose the Laserbox preview device in LightBurn first.")
        client=self._client()
        layers=client.layers()
        saved=size(client.saved_positions(),"positions")
        materials=size(client.material_library(),"entries")
        state=client.poll_events()
        if not isinstance(state,dict) or not isinstance(layers,dict):
            raise ValueError("LightBurn did not report a complete snapshot.")
        def section(key):
            value=state.get(key)
            return value if isinstance(value,dict) else {}
        link=section("connection")
        if link.get("device_name")!=PROFILE or link.get("connected") is not True:
            raise ValueError("LightBurn changed devices while checking the project.")
        settings=section("settings")
        step_unit=settings.get("distance_units")
        rate_unit=settings.get("units")
        factor={"mm":1,"in":25.4}.get(step_unit) if isinstance(step_unit,str) else None
        scalar=SPEED_TO_MM_S.get(rate_unit) if isinstance(rate_unit,str) else None
        job=section("job").get("state")
        if job not in ("idle","running","paused","stopped","finished","busy","disconnected"):
            job="unknown"
        def scaled(key,scale):
            n=number(settings.get(key))
            return round(n*scale,5) if n is not None and scale else None
        xy=section("position").get("machine")
        cursor=[number(xy.get(k)) for k in ("x","y")] if isinstance(xy,dict) else None
        return {"virtual_position_mm":cursor,
                "stream_state":job,"xy_step_mm":scaled("xy_distance",factor),
                "xy_rate_mm_s":scaled("xy_speed",scalar),
                "speed_pct":number(section("overrides").get("speed_percent")),
                "power_pct":number(section("overrides").get("power_percent")),
                "layer_slots":size(layers,"layers"),"saved_positions":saved,"material_entries":materials}

    def add_design(self, data, extension):
        if extension not in ("svg", "dxf") or not data or len(data) > 8 * 1024 * 1024:
            raise ValueError("Choose an SVG or DXF up to 8 MiB.")
        state = self.status(force=True)
        if not state["online"] or not state["selected"] or state.get("profile_matches") is not True:
            raise ValueError("Select the Laserbox preview in LightBurn first.")
        # The only operation that changes the drawing is an explicit UI import.
        self._client().upload_file(data, filename="Laserbox-design." + extension, replace=False)
        return {"accepted": True}
