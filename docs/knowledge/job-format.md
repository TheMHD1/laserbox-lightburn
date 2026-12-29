# What a job looks like

The meaning of **Tested**, **Simulator** and **Read** is in the [overview](README.md). The code is [`laserbox/live_job.py`](../../laserbox/live_job.py).

A job is plain G-code text in a dialect of the machine. The whole file is uploaded as a ZIP with one member, `gcodes.txt`. Raw LightBurn output must not be sent: signs, focus height and header are different.

## Axes, power, focus

| Item | Rule | Mark |
|---|---|---|
| Bed | 490 x 290 mm, origin at the top left, X to the right, Y down | Tested |
| Signs | X and Y are **negative** in the file. Bed X10 Y20 is `X-10 Y-20` | Tested |
| Power | `S1000` is 100 % | Tested |
| Speed | `F` in mm per minute | Tested |
| Focus | `G0 Z-(21 - thickness)`. For 3 mm material that is `Z-18.00` | Tested with 3 mm |
| Line length | the board ignores a line of 128 characters or more | Simulator |

A positive X or Y becomes about zero instead of an error. **Simulator.** Check the bounds yourself.

**The focus height is a mechanical movement.** With a wrong thickness the focus is bad, and the head could touch the material. That is why the driver wants the thickness confirmed after each restart.

## Frame of a job

1. The focus move, then `standard`.
2. Settings: `M34 S0`, `M4 S0`, a starting feed, `M19 S1` (fans and air on), `M18 S0` (infrared light off).
3. The moves, in blocks. Each block repeats its laser mode, `M34` value and travel speed.
4. The end: beam off, a short wait, `M34 S0`, and `M6 P1`. That last line tells the machine that the job is over and sends the head home.

**Tested**, with jobs that ended in `P_FINISH`.

Do not send these: `M5` (it does not hold, see below), `M19 S0` (it stops the exhaust fans too), `M7`, `M8` and `M9` (they mean something else here), `M35` (it is stored and has no upper limit). **Simulator** and **Read.**

## Turning the beam off

This is the most important part for anyone who writes a converter. All of it is from the **Simulator**.

- After a powered move, the output **stays on** during a wait (`G4`) or an `M34`. The head stands still and burns a dot.
- `M4 S0` does not help. It changes later moves only.
- `M5` clears the output, but moves that are already queued switch it on again.
- **What works:** `G0` with the coordinates where the head already is. It moves nothing, sets the output to zero and ends the group. A `G0` without coordinates does nothing.

Our rule: such a `G0` before every wait, every `M34` and every change of speed. Every cutting move states its own power.

## Speed groups

The board joins moves that turn less than about 6 degrees into one group and runs the whole group at the speed of its **first** move. A slow cut that follows a fast laser-off move in the same line then runs far too fast, and `M4` raises its power up to the maximum. **Simulator.** The `G0` described above ends the group.

## Cutting and rows

| | Cuts and lines | Engraving rows |
|---|---|---|
| Axes on each line | X and Y | X only |
| `M34` | `S0` | `S1` above 83 mm/s (`F5000`), otherwise `S0` |
| Travel | `G0 F8000` | `G0 F15000` when `M34` is `S1`, otherwise `F8000` |
| Laser mode | as LightBurn asks | `M3` when each row has full speed while it burns, otherwise as LightBurn asks |

This follows the original app. **Read.** Cuts and rows made this way came out well. **Tested** up to 200 mm/s.

- `M3` keeps the power constant. `M4` lowers it when the head is slow, such as in corners.
- In `M4` even a very small power gives about 8 % output. Use exactly `S0` for off. **Simulator.**
- Writing Y on a row that does not change Y makes it much slower. See [motion.md](motion.md).
- `M34` switches one output pin. Nobody here knows what it is for. We copy what the original app does.

## Air assist

`M15 S0` and `M15 S1` switch the air pump alone. **Tested.** They act when the line is **read**, while up to 699 earlier moves can still wait in the queue. **Simulator.** So:

- **Air off** needs a barrier. The driver turns the beam off and repeats the present `M34` line 700 times. That fills the queue, and `M15 S0` is read only after the cut has ended. Without this, air would stop during the cut before it, which is a fire risk.
- **Air on** needs no barrier, only a second for the pump to start.
- **At the start of a job** the machine itself sends `M19 S1`, which switches air on again. A job without air therefore waits 1.5 seconds with the beam off before its barrier. **Tested:** without this the pump kept running.

Air per layer changed at the right places in a laser-off job. **Tested.**
