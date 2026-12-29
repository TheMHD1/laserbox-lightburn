"""Dashboard routes for tube care, and the one watcher that feeds it. The checks are in tubecare.py.

watch(app) reads the live driver's state every 10 seconds for as long as the dashboard runs. It only
reads: the request does not count as attending, so it never keeps a start permission alive.
"""
from __future__ import annotations

import threading
import time

from .tubecare import TubeCare, TubeCareError
from .web_align import laser_state, shop_folder

EVERY = 10.0
_watchers, _lock = {}, threading.Lock()


class Watcher:
    """The only caller of observe_state, so the water history has one source."""

    def __init__(self, app, folder):
        self.app, self.care = app, TubeCare(folder)
        self.lock = threading.Lock()
        self.report, self.driver, self.error, self.at = None, False, "", float("-inf")

    def look(self):
        with self.lock:
            state = laser_state(self.app)
            self.driver = state is not None
            try:
                self.report, self.error = self.care.observe_state(state), ""
            except ValueError as exc:
                self.report, self.error = None, str(exc)
            except Exception:                 # keep watching, and never leave an old report standing
                self.report, self.error = None, "The checks stopped with a fault. Restart it with: laserbox run"
            self.at = time.monotonic()

    def run(self):
        while not self.app.stopping.is_set():
            self.look()
            self.app.stopping.wait(EVERY)

    def answer(self, fresh=False):
        if fresh or time.monotonic()-self.at > 1.5*EVERY:
            self.look()
        with self.lock:
            return {"ready": True, "report": self.report, "driver": self.driver, "error": self.error}


def watch(app):
    """Start watching once per dashboard. Returns None without an installed workspace."""
    if app.support is None:
        return None
    folder = shop_folder(app)
    with _lock:
        found = _watchers.get(str(folder))
        if found is None or found.app is not app:
            found = _watchers[str(folder)] = Watcher(app, folder)
            threading.Thread(target=found.run, name="Tube care", daemon=True).start()
    return found


def _watcher(app):
    found = watch(app)
    if found is None:
        shop_folder(app)                      # says why
    return found


def report(app, params):
    found = watch(app)
    return {"ready": False} if found is None else found.answer()


def settings(app, params):
    """What the owner has set, and the fields to draw."""
    return _watcher(app).care.settings()


def _change(work):
    """Apply one change and answer with a report that already includes it."""
    def route(app, params):
        found = _watcher(app)
        work(found, params)
        return {**found.answer(fresh=True), "settings": found.care.settings()}
    return route


def _done(found, params):
    hours = ((found.answer(fresh=True)["report"]) or {}).get("job_hours")
    if hours is None:
        raise TubeCareError("The machine's job hours are not known now. Connect the Laserbox and try again.")
    found.care.service_done(params.get("id"), hours)


ROUTES = {
    "tubecare/report": report, "tubecare/settings": settings,
    "tubecare/save": _change(lambda w, p: w.care.save_settings(p.get("changes"))),
    "tubecare/room": _change(lambda w, p: w.care.set_room(p.get("temp_c"), p.get("humidity_pct"))),
    "tubecare/service": _change(lambda w, p: w.care.set_service(p.get("label"), p.get("every_h"), p.get("id"))),
    "tubecare/done": _change(_done),
    "tubecare/remove": _change(lambda w, p: w.care.remove_service(p.get("id"))),
}
