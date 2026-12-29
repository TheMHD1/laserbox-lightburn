# Developing

You need Python 3.11 or later. No laser and no LightBurn.

```
git clone https://github.com/TheMHD1/laserbox-lightburn
cd laserbox-lightburn
python3 -m venv .venv
.venv/bin/pip install -e . pytest pytest-xdist
.venv/bin/python -m pytest -q -n auto
```

On Windows the programs are in `.venv\Scripts`.

**Never develop with a real laser connected.** Use the simulated one. Set `LASERBOX_HOME` to an empty folder, so that your real settings stay out of it.

## Where things are

See [Windows packaging](../windows/README.md) for the desktop build and verification process.

| Path | What |
|---|---|
| `laserbox/live.py` | the driver: LightBurn's connection, Stop, Pause, copier guard |
| `laserbox/live_job.py` | converts a job |
| `laserbox/live_sensors.py` | lid, water, fans, faults |
| `laserbox/live_start.py`, `live_motion.py` | start from the computer, moving the head |
| `laserbox/live_api.py`, `live_control.py` | what the dashboard can ask the driver |
| `laserbox/profiles.py` | known models |
| `laserbox/discover.py`, `binding.py`, `connect/link.py` | finding the machine and remembering it |
| `laserbox/connect/` | the dashboard. Its pages are in `connect/web/` |
| `laserbox/viewer.py` | the network page |
| `laserbox/shop/` | the Shop tools |
| `laserbox/cli.py`, `service.py`, `lightburn_profile.py`, `doctor.py` | the command `laserbox` |
| `laserbox/fake.py` | the simulated laser |
| `laserbox/tools/` | small programs for test cards, camera files and materials |

## Rules

- Standard library only, plus Pillow for pictures.
- Represent missing readings explicitly. Refuse a job when the machine state is unknown. An unknown lid reading warns during normal upload and blocks attended computer start.
- Say "stopped" or "started" only when the machine shows it. Its "ok" means only "received".
- One sentence for the owner in each message: what is wrong, and what to do next.
- Tests use loopback only. Each test file should take less than 20 seconds.

## The simulated laser

```
laserbox demo
python3 -m laserbox.fake --port-base 18000
```

The first one starts a simulated laser with driver and dashboard. The second one starts the laser alone. It has a camera, events, uploads and states, and can play faults: a lost connection, an ignored Stop, an open lid, a water or fan fault, sleep, another serial number, an unknown model. Tests use it from [`laserbox/fake.py`](../laserbox/fake.py).

## The driver interface

The dashboard talks to the driver at `http://127.0.0.1:20006`. Every request except `GET /health` needs the key from `private/live-token` in the header `X-Laserbox-Live-Token`. The key never goes to a browser.

| Request | What |
|---|---|
| `GET /health` | name and version |
| `GET /state` | machine, job, sensors, thickness, faults, what works now |
| `GET /events?since=N` | messages after number N |
| `POST /action` | `{"action": …}` with one of `pause`, `stop`, `thickness`, `allow_move`, `end_move`, `measure`, `home`, `jog`, `arm_start`, `disarm_start`, `start` |
| `GET /jobs` | history, newest first |
| `GET /jobs/ID/outline`, `GET /jobs/ID/photo?which=before` or `after` | lines of a job, photo of the bed |
| `POST /jobs?name=NAME` | sends a G-code program from LightBurn. It is checked, uploaded, and waits for the button |
| `POST /jobs/ID/resend` | sends an old job again, with the thickness set now |

Things to know:

- `resume` is always refused. Only the button resumes a job.
- `start` works only after `arm_start`, with a closed lid and a waiting job. The page must keep asking `GET /state?attending=1` every second, or the permission ends.
- Each reading has `value`, `age_s` and `stale`. A stale value is history, not the present.
- An error is `{"error": "one sentence", "code": "busy"}` with a fitting HTTP status.

All fields are in [LIVE_API.md](LIVE_API.md).

## Add a Shop page

A tool is plain Python without web code. Two small files connect it. Nothing in the existing pages changes.

**1. The route**, in `laserbox/shop/web_hello.py`:

```python
def area(app, params):
    return {"text": f"{params['w'] * params['h'] / 100:g} square cm"}

ROUTES = {"hello/area": area}
```

- `app.device.grid` is the camera grid, `app.bed_photo(thickness_mm)` the flat picture of the bed, and `app.support` the support folder.
- A `ValueError` becomes a message for the owner.
- Return `("image/png", data)` for a picture.

**2. The page**, in `laserbox/connect/web/shop-hello.js`:

```js
"use strict";
shop.register({id:"hello", title:"Hello", build(box){
  const answer=el("p","");
  box.append(answer);
  shop.call("hello/area",{w:200,h:100}).then(r=>answer.textContent=r.text);
}});
```

Both files are found by their names. `bed.js` has `bedView`, a photo of the bed that you can draw on. The page [`shop-align.js`](../laserbox/connect/web/shop-align.js) shows how to use it.

**A Shop page must never send anything to the laser by itself.** Make a drawing for LightBurn, or post G-code to `/api/live/jobs` after a click. There it is checked, and it waits for the button.

## Tools

Run them with `python3 -m laserbox.tools.NAME --help`:

- `make_test_grid`: test cards for power and speed, focus, and two-way engraving
- `make_alignment_job`: burned marks for the camera, as files instead of the Shop page
- `make_lightburn_camera`: calibration files for LightBurn's camera
- `lightburn_camera_feed`: test pictures for LightBurn's camera wizard
- `make_air_test`: a laser-off job that switches the air pump
- `make_material_library`: writes the material presets again

They write files. None of them talks to the laser.

## Offline measurements and planning

Use `python -m laserbox.tools.NAME --help` from a source checkout. The Windows bundle includes the same tools under `runtime\python.exe -I -m laserbox.tools.NAME`.

- `validate_points` and `score_points` check the shape of the grid and compare corresponding camera points.
- `plan_job` builds a profile-bound offline plan from G-code.
- `motion_curve` models motion from rest to rest. `motion_tuning_optimizer` ranks candidate curves against recorded trial measurements. The latter accepts hypothetical PID coefficients for analysis. It does not read or change controller gains.
- The dashboard can export a bounded session log with an aggregate review and lifecycle audit. The report captures software observations and gaps, with no independent measurement of beam or head position.
