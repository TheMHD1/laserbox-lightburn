"""A user-started, bounded, in-memory record of the existing readers.

No camera frames, host names, device IDs, filenames, raw event bodies, keys or
commands enter the record. No worker, extra poll or printer write is started.
"""
from __future__ import annotations

import math
import threading
import time

from ..status_ws import STATE_MAP

MAX_TIME = 900
MAX_ROWS = 2048


class Observation:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.RLock()
        self._clear()

    def _clear(self):
        self.started = self.ended = self.beat = self.last_http = None
        self.reason = "empty"
        self.rows = []
        self.alerts = self.heartbeats = self.samples = self.gaps = 0

    def _time(self):
        now = self.clock()
        if self.reason == "running" and now-self.started >= MAX_TIME:
            self.reason = "time_limit"
            self.ended = self.started + MAX_TIME
        return now

    def _record(self, now, source, **data):
        if self.reason != "running":
            return
        self.rows.append({"t": round(now-self.started,3), "source":source, **data})
        if len(self.rows) >= MAX_ROWS:
            self.reason = "row_limit"
            self.ended = now

    def change(self, action):
        with self.lock:
            now = self._time()
            if action == "begin" and self.reason == "empty":
                self.started = now
                self.reason = "running"
            elif action == "mark" and self.reason == "running":
                self._record(now,"user",code="marker")
            elif action == "finish" and self.reason == "running":
                self.reason = "finished"
                self.ended = now
            elif action == "clear" and self.reason != "running":
                self._clear()
            elif action == "export" and self.reason not in ("running","empty"):
                return {"schema":1,"summary":self.summary(),"events":list(self.rows)}
            else:
                raise ValueError("Refresh the timeline. Finish and save a log before clearing it.")
            return self.summary()

    def summary(self):
        with self.lock:
            now=self._time()
            end=now if self.ended is None else self.ended
            return {"state": self.reason, "seconds": round(end-self.started,1) if self.started is not None else 0,
                    "rows":len(self.rows),"heartbeats":self.heartbeats,"warnings":self.alerts,
                    "interruptions":self.gaps,"status_samples":self.samples}

    def heartbeat(self):
        with self.lock:
            now = self._time()
            if self.reason != "running":
                return
            if self.beat is not None and now-self.beat > 4:
                self.gaps += 1
                self._record(now,"websocket",code="heartbeat_gap",gap_s=round(now-self.beat,2))
            self.beat = now
            self.heartbeats += 1

    def disconnect(self):
        with self.lock:
            now = self._time()
            if self.reason == "running":
                self.gaps += 1
                self.beat = None
                self._record(now, "websocket", code="disconnected")

    def event(self, code, warning):
        # Only EventJournal's allowlisted labels can be supplied to this method.
        with self.lock:
            now = self._time()
            if self.reason != "running":
                return
            self.alerts += int(warning)
            self._record(now, "websocket", code=code, warning=bool(warning))

    def status(self, data):
        with self.lock:
            now = self._time()
            if self.reason != "running":
                return
            if self.last_http is not None and now-self.last_http > 5:
                self.gaps += 1
                self._record(now,"status",code="sampling_gap",gap_s=round(now-self.last_http,2))
                if self.reason != "running":
                    return
            self.last_http=now
            self.samples += 1
            if not data.get("online"):
                self.gaps += 1
                self._record(now,"status",code="offline")
                return
            state=data.get("state")
            code=state if isinstance(state,str) and state in STATE_MAP else "unknown"
            if code in ("P_RESET","P_ERROR"):
                self.alerts += 1
            def number(key):
                v=data.get(key)
                return v if type(v) in (float,int) and -1e6 < v < 1e6 and math.isfinite(v) else None
            self._record(now,"status",code=code,water_c=number("water"),
                         cpu_c=number("cpu"),progress_pct=number("progress"))
