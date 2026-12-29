# What was tested

**Tested on USB and network.** The owner reports testing both connection methods.

## Recorded workshop measurements

These measurements come from the initial workshop log.

- **Machine:** one Makeblock Laserbox Education, serial number starting with MLP, variant `V_low_ST407`, service 40.15.022.01.ht1, motion board 40.15.002.03.113.
- **Computer:** one Mac with Apple silicon, LightBurn 2.2.00.
- **Material:** 3 mm acrylic.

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

## Scope and verification

These observations apply to one original Laserbox Education. They do not certify every material, model, safety interlock or emergency stop. Operator supervision and the manufacturer’s safety procedures remain essential.

GitHub tests the software on Windows, macOS and Linux. The Windows package check installs and removes the application in a disposable Windows environment. It loads the sample jobs into a local simulator, verifies the requested power and air modes, then cancels the queued jobs. These are separate from the physical workshop observations.

See the [sample job guide](../examples/README.md), [test results on GitHub](https://github.com/TheMHD1/laserbox-lightburn/actions/workflows/tests.yml) and [other models](OTHER_MODELS.md).
