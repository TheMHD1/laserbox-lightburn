# Local Laserbox driver API

This reference describes the JSON interface between the dashboard and the Laserbox driver. LightBurn uses the separate [GRBL device connection](knowledge/lightburn.md). For a short summary see [Development](DEVELOPING.md#the-driver-interface).

The driver serves this JSON interface on `127.0.0.1:20006`. The dashboard on 20004 is its only intended client. [`laserbox/live_api.py`](../laserbox/live_api.py) implements the HTTP side. The driver supplies a `controller` object and never handles HTTP itself.

```
LightBurn ── 20005 ──> live driver ──> Laserbox (USB, Ethernet or Wi-Fi)
browser ── 20004 ──> dashboard ── 20006, token ──> live driver
```

The browser never talks to 20006 and never sees the token.

## Safety rules

- Uploading, **send again** and dropping a file never start a job. The job waits for the button on the Laserbox.
- `start` exists only behind the driver's own opt-in gate, `attended_start`. It is off by default. The gate decides. This interface checks again and refuses when anything is missing or unknown.
- `resume` always answers `409 button_required`. Only the button on the machine resumes a job.
- Attended computer start requires fresh lid and fault readings. A software check cannot establish the state of a hardware interlock.
- `stop` takes no other lock and does not read the state first. `accepted` means the request was taken. The job has stopped only when the state says so.

## Requests

- Bound to `127.0.0.1` only. `Host` must be `127.0.0.1:20006`.
- An `Origin` header, if present, must be `http://127.0.0.1:20006`. `Sec-Fetch-Site`, if present, must be `same-origin` or `none`. No CORS headers are ever sent.
- Every request except `GET /health` needs `X-Laserbox-Live-Token`. The token is 64 hex digits in `private/live-token` (mode 0600), created once per installation.
- `POST` needs `Content-Length`. `Transfer-Encoding` is refused.

## Unknown values and age

- A field is never left out. **Unknown is `null`**, never 0, an empty string or a guess.
- `*_unix` is wall clock seconds. `age_s` is the number of seconds since the value was last confirmed.
- A **reading** is `{"value": …, "age_s": …, "stale": …}`. `value` is text, a number, a boolean or `null`. Set `stale: true` when the driver holds an old value it can no longer vouch for, for example the lid after a break in the event stream. If the controller leaves `stale` out, it is `true` when `age_s` is `null`.
- `live_api.py` projects everything the controller returns onto these fields. Wrong types, NaN and out-of-range values become `null`. Extra fields are dropped.

## GET /health

`{"app": "Laserbox Live", "api": 1, "version": "1.0.0"}`. `version` is the version of the running driver.

## GET /state

```json
{
  "api": 1,
  "instance": "9f2c11d0a4b7e358",
  "version": "1.0.0",
  "now_unix": 1800000000.0,
  "machine": {"online": true, "state": "P_ONLINE_READY_WORK", "message": null, "age_s": 0.4},
  "lightburn_connected": true,
  "job": { "…": "JOB, or null when there is no active job" },
  "last_job": { "…": "JOB, or null" },
  "thickness": {"mm": 3.0, "source": "set", "age_s": 125.0, "last_mm": 3.0},
  "sensors": {
    "lid": {"value": "closed", "age_s": 0.6, "stale": false},
    "water_c": {"value": 21.4, "age_s": 0.4, "stale": false}
  },
  "exhaust": {"state": "no_problem", "text": "No fan or airflow problem reported by the Laserbox."},
  "cooling": {"state": "running", "text": "Water pump on, level or flow signal good, 21.4 C. Read 4 s ago."},
  "head": {"x": 0.0, "y": 0.0, "moving": false, "allowed": false},
  "faults": [{"code": "P_ERROR", "text": "The Laserbox reports a fault.", "age_s": 2.0}],
  "attended_start": {"available": false, "armed": false, "expires_in_s": null,
                     "countdown_s": null, "blocked_reason": null},
  "can": ["pause", "stop", "thickness", "jobs", "outline", "photo", "submit", "resend"]
}
```

- `instance` changes each time the driver starts. Event numbers restart with it.
- `state()` must return at once from cached values. It must not wait for the machine or for a lock held during a machine request.
- `thickness.source`: `set` (Console or dashboard), `material`, `measured` or `null`.
- `thickness.last_mm`: the thickness used last, also from before a restart. It is only a reminder. `mm` stays `null` and jobs are refused until the user confirms a thickness.
- `exhaust`: `live_sensors.exhaust()`. `state` is `failed`, `not_connected`, `low`, `unknown`, `idle`, `checking` or `no_problem`, `text` has up to 300 characters. Anything missing or malformed becomes `unknown`. The machine reports only problems, so `no_problem` never means that smoke leaves the room. Do not show it in green or as "OK".
- `cooling`: `live_sensors.cooling()`, with the same shape and rules. `state` is `failed`, `problem`, `running`, `off` or `unknown`.
- `head`: the last commanded position in bed mm, never measured. `x` and `y` are `null` when unknown. `moving` is `null` when the driver does not say. `allowed` is the permission given by `allow_move` or by `$MOVE` in LightBurn.
- `sensors`: up to 40 names matching `[a-z0-9_]{1,32}`. `lid` and `drawer` are `"open"` or `"closed"`. Names ending in `_c` are temperatures in °C. Use `water_c` and `cpu_c`. Other names are shown as given.
- `can`: optional features that work now. The server adds `jobs`, `outline`, `photo`, `submit` and `resend` when the controller has those methods. The controller lists `thickness`, `measure`, `home`, `jog`. `pause` and `stop` are always present.

### JOB

| Field | Value |
|---|---|
| `id` | `[A-Za-z0-9_-]{1,64}`, never reused. |
| `name` | up to 120 characters, or `null` |
| `source` | `lightburn`, `dashboard`, `resend` |
| `phase` | `sending`, `preparing`, `waiting`, `running`, `paused`, or `null` once ended |
| `stopping` | `true` from the stop request until the machine is confirmed idle |
| `progress_pct` | 0 to 100 as reported by the machine |
| `elapsed_s` | seconds since the machine began the job |
| `bounds` | `[x0, y0, x1, y1]` in bed mm from the top left |
| `kind` | `cut`, `engrave`, `outline` (laser off) |
| `air` | what the air assist does, as text, or `null` |
| `thickness_mm`, `peak_power_pct`, `peak_speed_mm_s` | numbers |
| `sent_unix`, `started_unix`, `duration_s` | numbers |
| `outcome` | `ended`, `stopped`, `cancelled`, `fault`, `unknown`, or `null` while active |
| `message` | one sentence for the user |
| `before_unix`, `after_unix` | when each stored bed photo was taken, `null` when there is none |
| `can_resend` | `true` when the original program is still stored |

`waiting` means uploaded, laser idle, waiting for the button.

### attended_start

| Field | Meaning |
|---|---|
| `available` | the feature is on in the driver, and it can be armed |
| `armed` | the time-limited permission is active now |
| `expires_in_s` | seconds left on that permission |
| `countdown_s` | seconds until the machine is told to start, `null` when no countdown runs |
| `blocked_reason` | one sentence saying why start is refused now, or `null` |

A missing or malformed field is reported as not available, not armed.

The dashboard has no lasting connection, so its permission needs a heartbeat. While the Live page is open **and visible** it polls `GET /state?attending=1` every second, which calls `controller.attending()`. A plain `GET /state` never extends the permission. Closing, hiding or leaving the page ends it.

## GET /events?since=N

`{"instance": "…", "events": [EVENT, …], "next": 42, "missed": false}`

EVENT is `{"id": 42, "unix": 1800000000.0, "level": "info", "code": "job_ready", "text": "…"}`. IDs start at 1 and rise. The reply has the events with an ID above `since`, oldest first, at most 200. Pass `next` as the next `since`. `missed` is `true` when older events have been dropped. `level` is `info`, `warning` or `fault`.

Codes: `job_sending`, **`job_ready`**, `job_running`, `job_paused`, **`job_paused_lid`**, **`job_finished`**, `job_stopped`, `job_cancelled`, **`fault`**, **`stop_unconfirmed`**, `contact_lost`, `contact_restored`, `start_armed`, `start_disarmed`, `start_countdown`. Codes in bold cause a notification. Use `null` for anything else.

## POST /action

JSON body, at most 1 KB, with exactly the listed fields.

| Body | Effect |
|---|---|
| `{"action":"pause"}` | Pause the running job. |
| `{"action":"stop"}` | Stop or cancel the job. Also cancels a start countdown. |
| `{"action":"resume"}` | Always `409 button_required`. |
| `{"action":"thickness","mm":3,"source":"set"}` | Set the material thickness, 0 to 20 mm. `source` is `set` or `material` and may be left out. |
| `{"action":"allow_move"}` | Allow `home`, `jog` and `measure` for a short time. The page must first ask whether the lid is closed and the bed clear. It ends like the start permission when the page is left. |
| `{"action":"end_move"}` | Withdraw it and stop a move. |
| `{"action":"measure"}` | Measure the material thickness. |
| `{"action":"home"}` | Home the head, laser off. |
| `{"action":"jog","dx":10,"dy":0}` | Move the head by up to 490 x 290 mm, laser off. |
| `{"action":"arm_start"}` | Ask the driver's gate for time-limited permission. |
| `{"action":"disarm_start"}` | Withdraw it. Also cancels a countdown and leaves the job waiting. |
| `{"action":"start","job":"ID"}` | Ask the gate to begin its countdown for this waiting job. |
| `{"action":"retire"}` | Installer only. Refuse all new jobs from now on, then the installer replaces the driver. `409 busy` when a job is active. Must be atomic with accepting a job. |

`start` reaches the controller only when all of these hold: `attended_start` is available and armed with nothing blocking it, no countdown runs, the machine is online, the current job is `waiting`, is not stopping and has exactly this ID, and `lid` is `"closed"` and not stale. The gate must check all of it again itself.

Success is `{"accepted": true, "message": "Pause sent."}`.

## Jobs

- `GET /jobs` returns `{"jobs": [JOB, …]}`, newest first, at most 50.
- `GET /jobs/{id}/outline` returns `{"id", "bounds", "segments": [[x0,y0,x1,y1], …], "fires", "truncated"}` in bed mm, at most 20,000 segments. Only burning moves, or all moves for a laser-off outline.
- `GET /jobs/{id}/photo?which=before|after` returns the **raw** 2592 x 1944 camera JPEG, at most 12 MiB. The dashboard has the camera grid and corrects it to the 490 x 290 mm bed view.
- `POST /jobs?name=NAME` with a LightBurn G-code program as the body, at most 16 MiB of UTF-8, returns `{"accepted": true, "job": "ID", "message": "…"}`.
- `POST /jobs/{id}/resend` with an empty body returns the same.

Both `POST` calls run every check a LightBurn job gets, convert the **original** program at the thickness set **now**, upload, and wait for the button.

Storage: at most 50 jobs and 200 MB, oldest removed first, in `private/jobs/` with modes 0700 and 0600. The `before` photo is taken just before the upload, `after` once the machine is idle again. A failed photo does not stop a job. Photos stay on this computer.

A job sent from the dashboard has no LightBurn window that cancels it on closing. It is cancelled when it has waited 10 minutes for the button.

## Settings and temperature trend

`live_api.py` implements these without the controller.

- `GET /settings` and `POST /settings` (any subset): `{"notifications": true, "service_every_h": null, "service_done_h": null, "service_label": ""}`. Stored in `private/live-settings.json`. There is no built-in service interval.
- `GET /trend` returns `{"water": [[unix, c], …], "every_s": 60}`: one fresh, non-stale `water_c` sample a minute for up to 24 hours, kept in memory.

## Material presets

The dashboard reads `laserbox/data/Laserbox-materials.json`. It never sends power or speed to the machine: LightBurn's layers do that. Choosing a material sets the thickness and shows the rest.

```json
{"version": 1, "note": "Shown under the table", "presets": [
  {"id": "stock-0-cut", "material": "Basswood", "thickness_mm": 3, "operation": "cut",
   "power_percent": 95, "speed_mm_s": 20, "passes": 1, "source": "where the numbers come from"}
]}
```

`operation` is `cut`, `score` or `engrave`. Rows with missing or implausible numbers are left out, not guessed. `python3 -m laserbox.tools.make_material_library` writes the file.

## Errors

`{"error": "One sentence for the user.", "code": "busy"}`

| Status | `code` |
|---|---|
| 400 | `bad_request` |
| 403 | `forbidden` (host, origin or token) |
| 404 | `not_found` |
| 409 | `refused`, `busy`, `button_required`, `not_waiting`, `not_armed`, `blocked` |
| 413 | `too_large` |
| 500 | `internal`, without details. The driver log has them. |
| 501 | `unsupported` |
| 503 | `offline` |

## Controller

Duck-typed. Methods may be called from several threads at once.

```python
class Controller:
    def state(self) -> dict: ...                       # GET /state without api, instance, version, now_unix
    def events(self, since: int) -> dict: ...          # {"events": [...], "missed": bool}
    def action(self, name: str, params: dict) -> str: ...   # sentence for the user
    # optional
    def attending(self) -> None: ...                   # heartbeat, see attended_start
    # optional, 501 when missing
    def jobs(self) -> list[dict]: ...
    def outline(self, job_id: str) -> dict | None: ...
    def photo(self, job_id: str, which: str) -> bytes | None: ...
    def submit(self, name: str, text: str) -> str: ...  # job ID
    def resend(self, job_id: str) -> str: ...           # job ID
```

Raise `live_api.Refused(message, code="busy")`, or any `ValueError` such as `JobError`, to refuse. Raise `device.Offline` when the machine does not answer. Raise `live_api.Unsupported()` for an action that does not exist. Return `None` for an unknown job.
