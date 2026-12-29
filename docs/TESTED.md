# What was tested

The physical tests below used an earlier Mac build on one machine.

- **Machine:** one Makeblock Laserbox Education, serial number starting with MLP, variant `V_low_ST407`, service 40.15.022.01.ht1, motion board 40.15.002.03.113.
- **Computer:** one Mac with Apple silicon, LightBurn 2.2.00.
- **Material:** 3 mm acrylic.

The public alpha includes new packaging, discovery and command-line code. Offline tests exercise the public version. **This exact build has not run on a physical machine.**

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
| Camera overlay in LightBurn | upright, right scale |
| Camera matched with 30 burned crosses | 26 of 29 within 0.28 mm, three 0.8 to 2.4 mm off |
| First filled-text job | 57 seconds actual, 52 seconds estimated |

One low-power test left no visible mark. That does not establish that the beam was off.

## Never tried on the real machine

- a burning job over the network, or started from the computer
- Stop during a burning cut
- opening the lid during a burning cut
- photo engraving, and engraving above 200 mm/s
- `$FAST=1`
- `$MOVE`, Home, the arrows and measuring the thickness
- material other than 3 mm acrylic, and the built-in material presets
- the machine's Wi-Fi: it did not answer while the network cable was in
- a complete setup on a second computer, or with a second Laserbox
- starting by itself after a restart of the computer
- the variants `V_low_GD407` and `V_high`

## Tested only with a simulated laser

- **Windows and Linux.** No physical cutting results. Refer to individual test runs for platform coverage.
- The Shop tools for tracing, offcuts, loose blanks, and print and cut. They were tried with drawn pictures and a few real bed photos, not with finished pieces.
- Faults such as a lost connection, a water problem or a fan problem.

If you try something on these lists, please [tell us](../CONTRIBUTING.md). Good and bad results both help.
