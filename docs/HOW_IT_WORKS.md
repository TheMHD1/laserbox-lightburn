# How it works

```
LightBurn ──── 20005 ───┐
                        ├── driver ── USB or network ── Laserbox
Dashboard ──── 20006 ───┘                               8080 jobs and status
   │  20004                                             8081 events
   └── network page 20080, with PIN (optional)          8329 camera
```

The laser's own software is not changed. The driver sends what the original Laserbox app would send.

## The parts

- **Driver.** Looks like a GRBL laser to LightBurn. It checks and converts jobs, uploads them, watches the machine, and handles Pause, Stop and the copier guard.
- **Dashboard.** A web page on your own computer. It talks to the driver and shows the machine, the camera and the Shop tools.
- **Network page.** Passes a fixed list of requests from other computers to the dashboard. It is off until you switch it on.

`laserbox run` starts all of them. If the dashboard crashes, it is started again. The driver does not depend on it.

## The life of a job

1. LightBurn sends GRBL lines. The driver collects them until the job is complete. Nothing goes to the machine yet.
2. The driver checks it: known commands, inside the 490 x 290 mm bed, thickness confirmed, lid not open, water and machine all right. If something is wrong, the job is refused with a sentence that says why.
3. It converts the job: coordinates, focus height, power, air, and the original header and footer. For an untested model it also checks that the laser stays off.
4. It uploads the job as a ZIP. The state becomes `P_ONLINE_READY_WORK`, and the button lights up.
5. You press the button. The machine works from its own copy of the job.
6. The driver watches until the machine has ended, waits until the head is home, and tells LightBurn that it is ready again.

**After the upload the job no longer needs the computer.** If LightBurn or the connection fails, a running job goes on, and Stop on the computer cannot reach it. The lid, the button and the power switch are at the machine for that reason.

## Finding the machine

USB is used when the cable is in, otherwise the network. The driver works with one machine only, the one from `laserbox setup`. It recognises it by its serial number and does not accept another one at the same address. Over USB it learns the network addresses by itself.

## Ports

| Port | Used for | Who can reach it |
|---|---|---|
| 20005 | LightBurn to driver | this computer |
| 20006 | dashboard to driver, with a key | this computer |
| 20004 | dashboard | this computer |
| 20003 | preview for LightBurn. It only draws | this computer |
| 20080 | network page with PIN | private networks, only if switched on |

## Files

Everything is in one folder of your user account:

- Mac: `~/Library/Application Support/Laserbox LightBurn`
- Windows: `%LOCALAPPDATA%\Laserbox LightBurn`
- Linux: `~/.local/share/laserbox-lightburn`

| Inside | What |
|---|---|
| `private/` | which laser is yours, its camera grid, network addresses, PIN, keys, job history with photos. **Never share it** |
| `logs/` | what the driver and dashboard did |
| `shop/` | camera match, offcuts, quotes |
| `backups/` | copies of the machine's settings |

Set the environment variable `LASERBOX_HOME` to use another folder.

## What keeps it safe

- Jobs start with the button on the machine. Starting from the computer is off by default, ends by itself, needs a closed lid that was seen to close, and is not possible from the network page.
- Whatever is unknown counts as "no": lid, thickness, model, state.
- Stop is repeated until the machine is idle, and "stopped" is said only when the machine shows it.
- A copy job of the machine itself is cancelled.

These are checks in software. They do not replace you. See [SAFETY](../SAFETY.md).
