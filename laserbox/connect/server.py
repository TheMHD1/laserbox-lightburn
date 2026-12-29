"""One local Connect workspace and preview dashboard."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sys
import threading
from urllib.parse import parse_qs, urlsplit

from . import backup
from .artwork import artwork_svg
from .controls import play_action
from .cameras import CameraFeeds
from .companion import Companion
from .device import Device, Offline, OwnPort, Transport, simulator
from .link import Finder
from .events import EventJournal, observe
from .observation import Observation
from .sheet import assess
from .receiver import Receiver, PreviewStore
from ..camera import CameraError
from ..lightburn_rest import LightBurnError
from ..live_api import PORT as LIVE_PORT, LiveClient, LiveDown
from ..paths import write_private
from ..preview import MAX_BYTES

WEB = Path(__file__).with_name("web")
RELEASE = Path(__file__).resolve().parents[2]
MATERIALS = RELEASE / "laserbox/data/Laserbox-materials.json"
# The only live driver requests a browser can cause. Installer requests are not among them.
LIVE_ACTIONS = ("pause", "stop", "resume", "thickness", "allow_move", "end_move", "measure", "home", "jog",
                "arm_start", "disarm_start", "start")
LIVE_READ = re.compile(r"/(events|jobs|settings|trend|jobs/[A-Za-z0-9_-]{1,64}/outline)")
LIVE_JOB = re.compile(r"/jobs/([A-Za-z0-9_-]{1,64})/(photo|resend)")


def shop_scripts():
    """Shop pages are the files web/shop-NAME.js. Adding one needs no other change here."""
    return sorted(p.name for p in WEB.glob("shop-*.js") if re.fullmatch(r"shop-[a-z0-9-]{1,40}\.js", p.name))


def shop_routes():
    """laserbox/shop/web.py lists ROUTES = {"quote/price": function(app, params)}.

    A function gets the parsed JSON object and returns a JSON-friendly dict, or
    (media type, bytes) for a picture. ValueError becomes a 400 with its text.
    """
    try:
        from ..shop.web import ROUTES
    except ModuleNotFoundError as exc:
        if exc.name not in ("laserbox.shop", "laserbox.shop.web"):
            raise
        return {}
    return ROUTES


def materials(path=None):
    """Presets grouped by material and thickness. Rows without plausible numbers are left out."""
    def number(value, low, high):
        return type(value) in (int, float) and low < value <= high
    path = path or MATERIALS
    found = {}
    try:
        if path.stat().st_size > 2 * 1024 * 1024:
            raise ValueError("oversized")
        data = json.loads(path.read_bytes())
        for row in data["presets"]:
            name, thickness = row.get("material"), row.get("thickness_mm")
            if (isinstance(name, str) and name and type(thickness) in (int, float) and 0 <= thickness <= 20
                    and row.get("operation") in ("cut", "score", "engrave")
                    and number(row.get("power_percent"), 0, 100) and number(row.get("speed_mm_s"), 0, 330)
                    and type(row.get("passes")) is int and 0 < row["passes"] <= 20):
                item = found.setdefault((name, thickness), {
                    "id": f"{name[:80]}|{thickness:g}", "name": name[:80], "thickness_mm": thickness, "settings": []})
                item["settings"].append({"operation": row["operation"], "power_pct": row["power_percent"],
                                         "speed_mm_s": row["speed_mm_s"], "passes": row["passes"]})
        return {"materials": list(found.values())[:500], "note": str(data.get("note") or "")[:300]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return {"materials": [], "note": ""}


FILES = {"/target.pdf": ("target.pdf", "application/pdf"), "/": ("index.html", "text/html; charset=utf-8"),
         "/offcuts.js": ("offcuts.js","text/javascript"),
         "/lab.js": ("lab.js","text/javascript"),
         "/review.js": ("review.js","text/javascript"),
         "/fiducial.js": ("fiducial.js","text/javascript"), "/app.js": ("app.js", "text/javascript"),
         "/live.js": ("live.js", "text/javascript"),
         "/bed.js": ("bed.js", "text/javascript"), "/shop.js": ("shop.js", "text/javascript"), "/live.css": ("live.css", "text/css"),
         "/app.css": ("app.css", "text/css"), "/icon.svg": ("icon.svg", "image/svg+xml")}


class Workspace(OwnPort, ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, device, lb, preview, camera_key, port=20004, *, support=None, live=None):
        self.device, self.lb, self.preview = device, lb, preview
        self.support = support
        self.live = live
        self.analysis_lock = threading.Lock()
        self.backup_lock = threading.Lock()
        self.instance = secrets.token_hex(8)
        self.camera_path = "/feed/" + camera_key
        self.session = secrets.token_hex(20)
        self.stopping = threading.Event()
        self.observation = Observation()
        self.journal = EventJournal(player=preview.player, observation=self.observation)
        self.preview.journal = self.journal
        self.cameras = CameraFeeds(device, support, journal=self.journal, thickness=self.thickness_now)
        super().__init__(("127.0.0.1", port), Handler)
        self.host = "127.0.0.1:" + str(self.server_port)
        self.url = "http://" + self.host

    def thickness_now(self):
        """Millimetres set in the live driver, or None when unset or unreachable."""
        try:
            status, found = self.live.json("GET", "/state", timeout=1) if self.live else (503, {})
            return found["thickness"]["mm"] if status == 200 else None
        except (LiveDown, KeyError, TypeError):
            return None

    def bed_photo(self, thickness_mm):
        """A corrected 1960 x 1160 JPEG of the bed now, 4 px per mm from the top left. For shop tools."""
        return self.cameras.frame(round(10 * thickness_mm), False, True)

    def server_close(self):
        self.stopping.set()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Keep private camera URLs and document names out of logs.

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def allowed(self):
        return (self.headers.get("Host") == self.server.host and
                self.headers.get("Origin", self.server.url) == self.server.url and
                self.headers.get("Sec-Fetch-Site", "none") in ("same-origin", "none"))

    def headers_for(self, code, kind, size=None, *, proof=None):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'")
        if size is not None:
            self.send_header("Content-Length", str(size))
        if proof is not None:
            self.send_header("X-Proof", json.dumps(proof,allow_nan=False,ensure_ascii=True,separators=(",",":")))
        self.end_headers()

    def reply(self, data, status=200, kind="application/json"):
        if kind == "application/json":
            data = json.dumps(data, allow_nan=False, separators=(",", ":")).encode()
        self.headers_for(status, kind, len(data))
        self.wfile.write(data)

    def do_GET(self):
        try:
            self._get()
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            pass
        except Offline as exc:
            self.reply({"error": str(exc)}, 503)

    def live_call(self, method, path, body=None, *, timeout=4.0):
        """Relay one allowed request. The token never leaves this process."""
        if self.server.live is None:
            raise LiveDown("The live driver is not part of this workspace.")
        return self.server.live.json(method, path, body, timeout=timeout)

    def live_get(self, path, url):
        app, query = self.server, "?" + url.query if url.query else ""
        if path == "/backup" and not query:
            return self.reply(backup.summary(app))
        if path == "/materials":
            return self.reply(materials())
        if path == "/state":
            if url.query not in ("", "attending=1"):
                return self.reply({"error": "Unexpected live query"}, 400)
            try:
                status, found = self.live_call("GET", path + query)
                if status != 200:
                    raise LiveDown(str(found.get("error") or "The live driver refused the request."))
            except LiveDown as exc:
                return self.reply({"running": False, "message": str(exc)})
            return self.reply({"running": True, **found})
        photo = LIVE_JOB.fullmatch(path)
        try:
            if LIVE_READ.fullmatch(path) and (not query or re.fullmatch(r"\?since=[0-9]{1,15}", query)
                                              and path == "/events"):
                status, found = self.live_call("GET", path + query)
                return self.reply(found, status)
            if photo and photo[2] == "photo" and app.live:
                wanted = re.fullmatch(r"which=(before|after)&height=([0-9]{1,3})", url.query)
                if not wanted or int(wanted[2]) > 210:
                    return self.reply({"error": "Choose a photo and a height"}, 400)
                status, kind, data = app.live.call("GET", f"{path}?which={wanted[1]}", timeout=8)
                if status != 200 or kind != "image/jpeg":
                    return self.reply({"error": "That photo is not stored."}, 404)
                with app.cameras.render_lock:
                    data = app.cameras.plane(int(wanted[2])).jpeg(data, editor=True)
                return self.reply(data, kind="image/jpeg")
        except LiveDown as exc:
            return self.reply({"error": str(exc)}, 503)
        except CameraError as exc:
            return self.reply({"error": str(exc)}, 409)
        return self.reply({"error": "Unknown local path"}, 404)

    def live_post(self, path, url, data):
        app = self.server
        again = LIVE_JOB.fullmatch(path)
        if path == "/backup":
            if data or url.query:
                raise ValueError("A backup takes no parameters.")
            if not app.backup_lock.acquire(blocking=False):
                return self.reply({"error": "A backup is already running."}, 409)
            try:
                saved = backup.save(app)
            except (OSError, Offline) as exc:
                raise ValueError("The backup could not be completed. Check the connection and local storage.") from exc
            finally:
                app.backup_lock.release()
            return self.reply(saved)
        if path == "/action":
            body = json.loads(data)
            if not isinstance(body, dict) or body.get("action") not in LIVE_ACTIONS:
                raise ValueError("Unknown live action.")
        elif not (path in ("/settings", "/jobs") or again and again[2] == "resend"):
            return self.reply({"error": "Unknown local route"}, 404)
        # Longer than the driver's own 5 s machine timeout, and an upload checks the machine first.
        slow = path == "/jobs" or bool(again)
        try:
            query = "?" + url.query if path == "/jobs" and url.query else ""
            status, found = self.live_call("POST", path + query, data, timeout=30 if slow else 12)
        except LiveDown as exc:
            return self.reply({"error": "NOT CONFIRMED. " + str(exc) + " If the laser is working, open the lid.",
                               "code": "unconfirmed"}, 503)
        return self.reply(found, status)

    def _get(self):
        if not self.allowed():
            return self.reply({"error": "Local requests only"}, 403)
        app = self.server
        url = urlsplit(self.path)
        path = url.path
        if path in ("/device-live.lbdev", "/device-preview.lbdev"):
            from ..lightburn_profile import file_text, device, preview_device
            template = preview_device if path == "/device-preview.lbdev" else device
            return self.reply(file_text(template).encode(), kind="application/octet-stream")
        if path in FILES:
            file, kind = FILES[path]
            return self.reply((WEB / file).read_bytes(), kind=kind)
        if path[1:] in shop_scripts():
            return self.reply((WEB / path[1:]).read_bytes(), kind="text/javascript")
        if path == "/health":
            return self.reply({"app": "Laserbox Connect"})
        if path == "/api/shop":
            return self.reply({"scripts": shop_scripts()})
        if path.startswith("/api/live/"):
            return self.live_get(path[9:], url)
        if path == "/api/session":
            return self.reply({"session": app.session, "instance": app.instance,
                               "simulated": simulator() is not None, "has_grid": app.device.grid is not None,
                               "backup": backup.summary(app),
                               "camera": app.url + app.camera_path + "/snapshot.jpg"})
        if path == "/api/status":
            sample = app.device.status()
            app.observation.status(sample)
            return self.reply({"instance": app.instance, "device": sample, "preview": app.preview.snapshot(),
                               "observation": app.observation.summary(),
                               "playback":app.preview.player.snapshot(),
                               "stream": app.journal.snapshot(), "camera": app.cameras.snapshot()})
        if path == "/api/playback":
            return self.reply(app.preview.player.snapshot())
        if path == "/api/lightburn":
            return self.reply(app.lb.status())
        if path in ("/api/grid", "/api/point") and app.device.grid is None:
            return self.reply({"error": app.device.no_camera()}, 409)
        if path == "/api/grid":
            return self.reply({"points": app.device.grid.points, "size": app.device.grid.image_size, "id": app.device.grid.grid_id})
        if path == "/api/point":
            try:
                q = parse_qs(url.query, max_num_fields=2)
                x, y = (float(q[k][0]) for k in ("x", "y"))
                return self.reply({"grid": app.device.grid.pixel_to_grid(x, y)})
            except (ValueError, KeyError, CameraError):
                return self.reply({"grid": None})
        if path in ("/api/preview", "/preview.svg"):
            try:
                params = parse_qs(url.query, max_num_fields=1)
                revision = int(params["revision"][0]) if "revision" in params else None
                result = app.preview.result(revision)
                if path == "/preview.svg":
                    if revision is None:
                        raise ValueError("Choose a specific preview first.")
                    return self.reply(artwork_svg(result), kind="image/svg+xml")
                return self.reply(result or {})
            except ValueError as exc:
                return self.reply({"error": str(exc)}, 400)
        if path.startswith(app.camera_path + "/"):
            try:
                height, stream, balanced, editor = app.cameras.parse(path[len(app.camera_path)+1:])
            except ValueError as exc:
                return self.reply({"error": str(exc)}, 404)
            browser = self.headers.get("Sec-Fetch-Site") == "same-origin"
            if stream:
                return self.mjpeg(height, browser, balanced, editor)
            height = app.cameras.height(height)
            self.reply(app.cameras.matched(height, balanced, editor), kind="image/jpeg")
            app.cameras.delivered(height, False, browser,balanced=balanced,editor=editor)
            return
        return self.reply({"error": "Unknown local path"}, 404)

    def mjpeg(self, wanted, browser, balanced, editor):
        app = self.server
        height = app.cameras.height(wanted)
        jpg = app.cameras.matched(height, balanced, editor)
        self.headers_for(200, "multipart/x-mixed-replace; boundary=laserbox")
        while not app.stopping.is_set():
            self.wfile.write(b"--laserbox\r\nContent-Type: image/jpeg\r\nContent-Length: " +
                             str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
            self.wfile.flush()
            app.cameras.delivered(height, True, browser,balanced=balanced,editor=editor)
            if app.stopping.wait(.55):
                return
            try:
                height = app.cameras.height(wanted)
                jpg = app.cameras.matched(height, balanced, editor)
            except Offline:
                return

    def do_POST(self):
        app = self.server
        if not self.allowed() or self.headers.get("X-Laserbox-Session", "") != app.session:
            return self.reply({"error": "Reload the dashboard and try again."}, 403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 <= length <= MAX_BYTES or self.headers.get("Transfer-Encoding"):
                return self.reply({"error": "Unsupported transfer or file above 16 MiB"}, 413)
            data = self.rfile.read(length)
            if len(data) != length:
                return self.reply({"error": "Incomplete input"}, 400)
            if self.path.startswith("/api/live/"):
                url = urlsplit(self.path)
                return self.live_post(url.path[9:], url, data)
            if self.path == "/api/observation":
                if len(data) > 100:
                    raise ValueError("Unexpected log action.")
                action = json.loads(data)
                if action not in ("begin", "mark", "finish", "export", "clear"):
                    raise ValueError("Unknown log action.")
                result = app.observation.change(action)
                if action == "export":
                    from .lifecycle_audit import audit_lifecycle
                    from .run_review import review_log
                    return self.reply({"log": result, "report": review_log(result), "audit": audit_lifecycle(result)})
                return self.reply(result)
            if self.path.startswith("/api/shop/"):
                work = shop_routes().get(self.path[10:])
                if work is None:
                    return self.reply({"error": "Unknown local route"}, 404)
                params = json.loads(data)
                if not isinstance(params, dict):
                    raise ValueError("Unexpected shop input.")
                try:
                    result = work(app, params)
                except Offline as exc:
                    return self.reply({"error": str(exc)}, 503)
                return self.reply(result) if isinstance(result, dict) else self.reply(result[1], kind=result[0])
            if self.path == "/api/playback":
                if len(data)>512:
                    raise ValueError("Unexpected virtual playback input.")
                return self.reply(play_action(app.preview,json.loads(data)))
            if self.path == "/api/lightburn/details":
                if data:
                    raise ValueError("Unexpected inspection input.")
                return self.reply(app.lb.details())
            if self.path == "/api/process-review":
                from .process_review import review_process
                if len(data)>256:
                    raise ValueError("Unexpected transfer review request.")
                params=json.loads(data)
                if (not isinstance(params,dict) or set(params)!={"revision","center"}
                        or type(params["revision"]) is not int):
                    raise ValueError("Choose a preview and editor centre.")
                item=app.preview.result(params["revision"])
                if not item:
                    raise ValueError("That preview has expired.")
                report=review_process(item,params["center"],app.lb.status(force=True))
                if (item is not app.preview.result(params["revision"]) or
                        item.get("stream_outcome")!=report["stream_outcome"]):
                    raise ValueError("The stream changed. Check the current preview again.")
                return self.reply(report)
            if self.path == "/api/quality":
                from .quality import analyze_measurements
                if len(data)>65536:
                    raise ValueError("Use a measurement table under 64 KiB.")
                return self.reply(analyze_measurements(json.loads(data)))
            if self.path in ("/api/sheet-review", "/api/sheet") and app.device.grid is None:
                raise ValueError(app.device.no_camera())
            if self.path == "/api/sheet-review":
                from .sheet_review import review_sheets
                if len(data)>131072:
                    raise ValueError("Use up to 24 saved sheet readings.")
                return self.reply(review_sheets(app.device.grid,json.loads(data)))
            if self.path in ("/api/frame", "/api/sweep", "/api/raster-proof", "/api/stock-review", "/api/exposure"):
                if len(data) > (100 if self.path == "/api/exposure" else 1024):
                    raise ValueError("Unexpected preview request.")
                params = json.loads(data)
                keys = {"/api/frame": {"revision", "kind"}, "/api/sweep": {"revision", "acceleration", "jerk"},
                        "/api/raster-proof": {"revision"}, "/api/stock-review": {"revision", "observed", "center"},
                        "/api/exposure": {"revision"}}
                if (not isinstance(params, dict) or set(params) != keys[self.path]
                        or type(params["revision"]) is not int):
                    raise ValueError("Choose a stored preview and check the inputs.")
                revision = params["revision"]
                item = app.preview.result(revision)
                if not item:
                    raise ValueError("This preview has expired.")
                if not app.analysis_lock.acquire(blocking=False):
                    return self.reply({"error": "Another local check is running."}, 409)
                proof = None
                try:
                    if self.path == "/api/frame":
                        from .virtual_frame import outline
                        result = outline(item, params["kind"])
                    elif self.path == "/api/stock-review":
                        from .stock_review import review_stock
                        result = review_stock(item, params["observed"], params["center"])
                    elif self.path == "/api/sweep":
                        from laserbox.motion_lab.job_sweep import sweep
                        result = sweep(item, params["acceleration"], params["jerk"])
                    elif self.path == "/api/exposure":
                        from .exposure import review_exposure
                        result = dict(review_exposure(item), revision=revision)
                    else:
                        from io import BytesIO
                        from .raster_proof import rasterize
                        picture, meta = rasterize(item)
                        with BytesIO() as encoded:
                            picture.save(encoded, format="PNG")
                            result = encoded.getvalue()
                        proof = dict(meta, revision=revision)
                finally:
                    app.analysis_lock.release()
                # A client may send its next check as soon as it reads the last
                # response byte. No network writes belong inside the compute lock.
                if app.preview.result(revision) is not item:
                    raise ValueError("This preview has expired.")
                if proof is not None:
                    self.headers_for(200, "image/png", len(result), proof=proof)
                    return self.wfile.write(result)
                return self.reply(result)
            if self.path == "/api/sheet":
                if len(data)>4096:
                    return self.reply({"error":"Invalid target measurements"},400)
                return self.reply(assess(app.device.grid, json.loads(data)))
            if self.path == "/api/junctions":
                from laserbox.motion_lab.junctions import compare_junctions
                if len(data) > 1024:
                    raise ValueError("Unexpected simulation input")
                p = json.loads(data)
                if (not isinstance(p,dict) or set(p) != {"lengths_mm","caps_mm_s","acceleration","jerk"}
                        or not isinstance(p["lengths_mm"],list) or len(p["lengths_mm"]) != 2):
                    raise ValueError("Expected two collinear segments")
                return self.reply(compare_junctions(**p))
            if self.path == "/api/motion":
                from laserbox.motion_lab.axis_compare import compare_x_forms
                from laserbox.motion_lab.desktop import desktop_parameters
                from laserbox.motion_lab.straight import compare_straight
                if len(data)>1024:
                    return self.reply({"error": "Unexpected simulation input"}, 400)
                params = json.loads(data)
                if not isinstance(params, dict) or set(params) != {"length","start","speed","acceleration","jerk"}:
                    return self.reply({"error": "Expected five simulation parameters."}, 400)
                try:
                    result = compare_straight(**params)
                    result["axes"] = compare_x_forms(params["length"], params["speed"])
                    result["desktop"] = {op: desktop_parameters(params["speed"], op)
                                         for op in ("vector", "raster")}
                    return self.reply(result)
                except (ArithmeticError, ValueError):
                    return self.reply({"error": "Use the trial ranges and set entry speed below top speed."}, 400)
            if self.path in ("/api/preview", "/api/example"):
                source = "G-code file" if self.path == "/api/preview" else "Example"
                return self.reply(app.preview.preview(data, source))
            if self.path == "/api/clear":
                app.preview.clear()
                return self.reply({"cleared": True})
            if self.path == "/api/pair":
                return self.reply(app.lb.pair())
            if self.path in ("/api/design/svg", "/api/design/dxf"):
                return self.reply(app.lb.add_design(data, self.path.rsplit("/", 1)[-1]))
            if self.path == "/api/quit":
                self.reply({"stopping": True})
                app.stopping.set()
                return
            self.reply({"error": "Unknown local route"}, 404)
        except LightBurnError as exc:
            msg = "Check LightBurn and approve its pairing dialog." if self.path == "/api/pair" else "LightBurn did not accept the request."
            self.reply({"error": msg}, 409)
        except (ValueError, UnicodeError, RecursionError) as exc:
            self.reply({"error": str(exc)[:150]}, 400)


def start(private: Path, port=20004, receiver_port=20003, live_port=LIVE_PORT):
    os.umask(0o077)
    device = Device.load(private, transport=Transport(Finder(private)))
    keyfile = private / "camera-key"
    if not keyfile.exists():
        write_private(keyfile, secrets.token_hex(24))
    key = keyfile.read_text().strip()
    if len(key) != 48 or any(c not in "0123456789abcdef" for c in key):
        raise RuntimeError("Invalid local camera key")
    store = PreviewStore()
    with Receiver(store, device, receiver_port, timed=True,report_cursor=True) as receiver, Workspace(
            device, Companion(private), store, key, port, support=private.parent,
            live=LiveClient(private, live_port)) as dashboard:
        watcher = threading.Thread(target=observe, args=(device, dashboard.journal, dashboard.stopping), daemon=True)
        watcher.start()
        try:
            from ..shop.web_tubecare import watch
            watch(dashboard)                 # tube care needs readings also while nobody looks
        except Exception as exc:             # a fault in one Shop tool must not stop the dashboard
            print(f"Tube care is not watching: {type(exc).__name__}: {exc}", file=sys.stderr)
        for server in (dashboard, receiver):
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .2}, daemon=True).start()
        try:
            dashboard.stopping.wait()
        except KeyboardInterrupt:
            pass
        finally:
            dashboard.stopping.set()
            receiver.shutdown()
            dashboard.shutdown()
            watcher.join(3)
