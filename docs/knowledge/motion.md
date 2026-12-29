# Motion: what makes a job fast or slow

The meaning of **Tested**, **Simulator** and **Read** is in the [overview](README.md). All numbers here are from the **Simulator** unless marked.

## Limits of the motion board

| | Highest speed | Acceleration |
|---|---:|---:|
| X alone on the line | 350 mm/s | 2800 mm/s² |
| Y, or X and Y on the line | 200 mm/s | 800 mm/s² |
| Z, the focus | 4 mm/s | |

- **An axis counts as soon as it is written**, even when it does not move. `G1 X-50 Y-10` is slower than `G1 X-50`, although Y stays the same.
- A group of moves starts and ends at 5 mm/s.
- One motor step is 0.01125 mm.
- The original app offers up to 330 mm/s and travels at 133 mm/s, or 250 mm/s in fast engraving. **Read.**

We engraved at 150 and 200 mm/s. **Tested.** Faster than that was never tried.

## Corners and curves

- Above about 6 degrees, the head brakes almost to a stop at the corner.
- Below about 6 degrees, there is no limit at all. Fine curves run at full speed.

A circle of 5 mm radius at 50 mm/s took 0.68 seconds with steps of 5 degrees and 2.37 seconds with steps of 7.5 degrees. The driver splits arcs into steps of at most 5 degrees. Drawings imported as coarse straight lines stay slow, because we do not change their shape.

## Run-up beside engraving rows

A row needs room to reach its speed before the beam comes on. The driver lengthens the laser-off ends when LightBurn's overscan is too short.

| Speed, mm/s | 50 | 100 | 150 | 200 | 250 |
|---|---:|---:|---:|---:|---:|
| Run-up for rows along X, mm | 1.4 | 2.8 | 5.0 | 8.1 | 12.2 |
| Run-up for rows along Y, mm | 2.5 | 7.2 | 15.0 | 26.0 | not possible |

Close to the bed's edge there is no room. The driver then warns, or refuses the job above 250 mm/s.

## Where the time goes

- **The focus move:** 18 mm at 4 mm/s are 4.5 seconds at the start of every job on 3 mm material.
- **White gaps:** LightBurn crosses them at the speed of the row.
- **Row changes and overscan.**
- **After the end:** return and homing, about 9 seconds after a frame. **Tested.**

What the driver does by itself: rows with X only, no needless travel between rows, one settings block for equal neighbours. Rows in one direction only gained 14 % in a sample. Most other jobs gain 0 to 3 %.

`$FAST=1` adds three options: fast travel across wide white gaps, shorter overscan, and faster travel between cuts. In samples this saved between nothing and half of the time, most with slow rows and wide gaps. **Tried on the machine: a long job slipped about 1.4 mm in X after a fast 283 mm move.** Leave it off. See [Tested](../TESTED.md#fast1-shifted-a-job).

The time estimate was within a second of two real jobs, 33 and 57 seconds long. **Tested.**

## Large photos

A photo with about a million lines converted in 5 seconds on our computer. If the machine cannot receive lines fast enough, rows can stop midway and show dots. The driver warns above 3,000 lines a second. Photo engraving was never tried.

## Settings we leave alone

The board accepts other accelerations. The machine stores them, so they probably survive a restart. **Read.** The possible gain was 3 to 5 % on small squares. It is not worth the risk of lost steps.
