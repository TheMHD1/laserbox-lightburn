# What was tested

**Tested on USB and network** with one Laserbox and one Mac.

- **Machine:** one Makeblock Laserbox Education, serial number starting with MLP, variant `V_low_ST407`, service 40.15.022.01.ht1, motion board 40.15.002.03.113.
- **Computer:** one Mac with Apple silicon, LightBurn 2.2.00.
- **Material:** 3 mm acrylic, and 1.6 mm sheets for the long jobs.

These tests used the workshop version on the Mac. The published version uses the same job conversion rules, with new setup, Windows and command-line parts. Those parts are tested with the simulated laser.

## Ran on the real machine

| What | Result |
|---|---|
| LightBurn's Frame, laser off | ran, started with the button |
| LightBurn's Start, a 60 mm wide cut at 60 % and 16.9 mm/s | good |
| 20 mm square at 30 % and 15 mm/s | thin, closed, 20 mm with a ruler |
| Engraved text at 16 % and 150 mm/s, and at 200 mm/s | good |
| Pause during a cut | marking stopped. Two earlier line jobs reported paused within 0.4 seconds |
| Stop while paused, or while moving with the laser off | idle in about 2 to 2.5 seconds |
| Stop before the button was pressed | the job was cancelled |
| Lid opened and closed | reported |
| Whole job without air | pump off, fans on, no fault |
| Air on, off and on again by layer, laser off | changed at the right places |
| Start from the computer, laser off, over USB and network | worked. Stop during the countdown prevented it |
| Copier mode, simulated press | cancelled in about a second |
| Network cable instead of USB, laser off | a frame and a job ran to their end |
| 41-minute engraving and cutting job, over the network, `$FAST=1` | ran to its end, but [the cuts shifted](#fast1-shifted-a-job) and one label was almost blank |
| 6-minute cutting job at 60 % and 12.7 mm/s, over the network | ran to its end, in the right place |
| Camera overlay in LightBurn | upright, right scale |
| Camera matched with 30 burned crosses | 26 of 29 within 0.28 mm, three 0.8 to 2.4 mm off |
| First filled-text job | 57 seconds actual, 52 seconds estimated |

In the network jobs the Mac was on Wi-Fi and the laser on its network cable.

One low-power test left no visible mark. That does not establish that the beam was off.

## `$FAST=1` shifted a job

**Leave `$FAST` off. That is the default.**

In the 41-minute job, the cuts were in place until a fast sideways move of 283 mm. After it, every cut was about 1.4 mm off in X. The head most likely lost steps: `$FAST=1` moves between cuts at up to 250 mm/s instead of 133, and speeds up harder in X. The laser did not report a fault.

**With fast off:** the owner tested again and reports a good result.

**It may be this machine.** A second job with `$FAST=1` made the same move without slipping, so a dirty rail or a loose belt on our Laserbox may be the reason. Fast mode might work on yours. If you try it, use scrap and check that a second pass lands exactly on the first.

**A separate problem in the same job:** one label was almost blank and another only partly engraved, at 17 % power. Both were complete in the job file. We do not know the cause. Check the engraving before you cut.

## Never tried on the real machine

- a burning job started from the computer
- Stop during a burning cut
- opening the lid during a burning cut
- photo engraving, and engraving above 200 mm/s
- `$MOVE`, Home, the arrows and measuring the thickness
- other materials, and the built-in material presets
- the machine's Wi-Fi: it did not answer while the network cable was in
- a complete setup on a second computer, or with a second Laserbox
- starting by itself after a restart of the computer
- the variants `V_low_GD407` and `V_high`

## Tested only with a simulated laser

- **Windows and Linux.** The Windows installer and portable app are installed, opened and removed on a clean Windows computer for every version, and both test jobs are sent to the simulated laser.
- The Shop tools for tracing, offcuts, loose blanks, and print and cut. They were tried with drawn pictures and a few real bed photos, not with finished pieces.
- Faults such as a lost connection, a water problem or a fan problem.

If you try something on these lists, please [tell us](../CONTRIBUTING.md). Good and bad results both help.
