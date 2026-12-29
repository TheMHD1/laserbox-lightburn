# How a computer talks to the Laserbox

The meaning of **Tested**, **Simulator** and **Read** is in the [overview](README.md).

## Connections

- **USB** is a small network, not a serial port. The machine is `201.234.3.1` and gives the computer `201.234.3.2`. These addresses are the same on every machine. **Tested** on a Mac.
- **Ethernet** takes an address from the router. **Tested.** The machine also keeps a fixed address, `169.254.2.1`, on this port. **Read.**
- **Wi-Fi** completed a full LightBurn job on the original Education unit, as confirmed by the operator. The Wi-Fi address did not respond while wired Ethernet was connected during the earlier check. **Tested.**

| Port | What it does |
|---|---|
| 8080 | HTTP: status, settings, job upload, pause, stop |
| 8081 | WebSocket: live events |
| 8329 | HTTP: bed camera and thickness measurement |

**None of them asks for a password.** Whoever reaches the machine controls it. See [SAFETY](../../SAFETY.md#the-machine-has-no-password).

The machine answers port 8080 one request at a time. A slow request holds up the next one, a Stop included. **Read.** Keep requests short, and do not read logs during a job.

## Useful requests on port 8080

| Request | Answer | Mark |
|---|---|---|
| `GET /system?action=version_v2` | serial number, variant and versions, as JSON | Tested |
| `GET /cnc/status` | `STATUS`, `CPU_TEMP`, `WATER_TEMP`, `Purifier` | Tested |
| `GET /getmachinetype` | type code, for example `MLP` | Tested |
| `GET /cnc/data?query=progress` | progress as a fraction from 0 to 1 | Tested |
| `POST /cnc/data?action=upload&zip=true&id=…` | takes a job | Tested |
| `POST /cnc/data?action=pause` and `action=stop` | takes the request | Tested |
| `POST /cnc/data?action=start` | starts a waiting job. **No lid check**, see below | Tested with the laser off |
| `POST /cnc/cmd?cmd=…` | passes one line to the motion board | Tested for the air pump only |
| `GET /peripherystatus?action=laserhead` | `normal` or `homing` | Tested |
| `GET /peripherystatus?action=laserworktime` | job hours. It counts job time, not beam time | Tested |
| `GET /system?action=log` | newest service log with fan, purifier, air and water readings | Tested |

Three traps:

- **"ok" means received, not done.** Stop, pause, start and single commands all answer `ok` at once. Only a later state shows what happened. **Simulator.**
- **`Purifier` in the status is a fixed word.** It always says `normal`. **Read.**
- **Reading `systemworktime` writes a file on the machine each time.** Leave it alone. **Read.**

In the version answer the field `machine_type` is the serial number, and `sub_version` is the variant. The log holds network details. Do not post either of them.

## Uploading a job

1. Write the job as text, see [job-format.md](job-format.md).
2. Put it in a ZIP as `gcodes.txt`.
3. Send the ZIP as the body, with an exact length, as `application/octet-stream`.
4. The machine answers `{"result":"ok"}`, prepares the job and lights the button.

**Tested.** The upload does not start anything. The complete file is on the machine before the button is pressed, so the job does not need the computer any more.

A job has no number that comes back later. A program must remember which job is its own, and must not upload unless the machine is idle.

## Start from the computer

The start request does not check the lid. The lid check for the button is in the button board, and the request goes around it. **Read** and **Simulator.** More traps:

- A start sent while a job is being prepared is kept and starts the job as soon as it is ready. **Simulator.**
- A start sent to a paused job resumes it. **Simulator.**
- Start, stop and pause share one slot in the machine, and the last one wins. Never send a start after a stop. **Simulator.**

That is why the driver checks the lid itself, is off by default, asks for a code and never resumes a job.

## Events on port 8081

Each binary message has a header of 10 bytes: three 16-bit numbers and one 32-bit length, low byte first.

| Offset | Content |
|---|---|
| 0 | zero, 16 bits |
| 2 | length of the text, 32 bits |
| 6 | main code, 16 bits |
| 8 | sub code, 16 bits |

Codes 10 and 20 are a heartbeat, one a second. Codes 1 and 2 carry text. **Tested.** Header and text can arrive in separate pieces.

**A listener that sends nothing is invisible.** Any byte sent after the handshake registers a program: the machine beeps, wakes up, and its light turns blue. **Read.** Our driver only listens.

| Text | Meaning | Mark |
|---|---|---|
| `Wx01`, `Wx02` | lid opened, lid closed | Tested |
| `Wx04`, `Wx05`, `Wx06` | started or resumed, paused, stopped | Read |
| `Wx07` | going to sleep | Read |
| `Wx13` | cleaning reminder, not a fault | Read |
| `Qx01 0`, `1`, `2` | water below 4 °C, above 45 °C, sensor broken | Read |
| `Qx02 0`, `Qx03 0`, `Qx08 0` | air pump, water level or flow, water pump | Read |
| `Qx05 0`, `Qx05 2` | purifier airflow low, purifier not connected | Read |
| `Qx06 0` | the light and button board is silent | Read |
| `Qx09 0`, `Qx09 1` | both exhaust fans, one exhaust fan | Read |
| `Qx14 1`, `2`, `3` | limit of X, Y, Z | Read |
| `Qx16`, `Qx17` | computer too warm, camera error | Read |

The machine reports problems only. It never says "all right again", so silence is not proof of health. **Read.** The lid is unknown until it has moved once. **Tested.**

## States

| State | Meaning |
|---|---|
| `P_IDLE`, `P_SLEEP` | nothing to do, asleep |
| `P_FOCUS`, `P_PICTURE_BEGIN` | measuring, taking a picture. Read only |
| `P_ONLINE_READY_WORK` | a job waits for the button |
| `P_WORKING` | running. Also shown while a job is prepared or a thickness is measured |
| `P_HUNG` | paused |
| `P_FINISH` | ended, for any reason |
| `P_OFFLINE_BEGIN`, `P_OFFLINE_READY_WORK`, `P_AUTOWORKING` | copier mode |
| `P_ERROR`, `P_RESET` | fault, reset |

Several of them mislead. See [machine-behaviour.md](machine-behaviour.md).

## Log lines worth reading

The service log holds one line for each message of the boards. **Tested.**

| Text | Meaning | Every |
|---|---|---|
| `S=…,W=…,A=…` | purifier speed, power (probably watts), blocked flag | 1 s, while it runs |
| `F1:1 1 F2:1 1` | each exhaust fan: its signal, then "switched on" | 6 s |
| `A:2.52 1` | air pump current (unit unknown), then "pump on" | 1 s |
| `W:1 1` | water pump: its signal, then "switched on" | 6 s |
| `S:1` | water level or flow, 1 is good | 6 s |
| `T:22.31` | water temperature | 5 s |

One read can be 1 MB. Read it only while the machine is idle.
