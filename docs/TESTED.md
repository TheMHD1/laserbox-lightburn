# Laserbox driver test results

**Tested on USB and network.** A full job completed over **Wi-Fi** on the original Makeblock Laserbox Education. The operator also confirmed USB and wired Ethernet operation.

[Driver features](FEATURES.md) · [Workshop report](WORKSHOP.md) · [Software checks](https://github.com/TheMHD1/laserbox-lightburn/actions/workflows/tests.yml)

## Hardware and software

| Component | Workshop configuration |
|---|---|
| Machine | Makeblock Laserbox Education, 40 W CO₂, MLP / `V_low_ST407` |
| Laserbox service | `40.15.022.01.ht1` |
| Motion board | `40.15.002.03.113` |
| Computer | M2 Mac mini, LightBurn Pro 2.2.00 |
| Material for the recorded cutting and engraving checks | 3 mm acrylic |

## Connections

| Connection | Hardware result |
|---|---|
| USB | The driver paired with the stock controller. The workshop log includes beam-off start and cancellation checks. |
| Ethernet | With USB disconnected, a frame and a separate beam-off job both finished. |
| Wi-Fi | The operator confirmed a complete job from LightBurn over Wi-Fi. |

The wireless report covers job completion. It does not establish emergency-stop timing or recovery after a Wi-Fi outage.

## Cutting, engraving and camera

| Check | Observation |
|---|---|
| Frame | The beam-off frame ran after confirmation at the machine. |
| Start | A 60 mm wide cut completed at 60% and 16.9 mm/s. |
| Dimensions | A square cut at 30% and 15 mm/s had a closed outline and measured 20 mm with a ruler against a 20 mm target. |
| Filled text | Engraving completed at 16% and 150 mm/s, and again at 200 mm/s. |
| Time estimate | The first filled-text engraving took 57 seconds against a 52-second estimate. |
| Camera overlay | LightBurn displayed the bed upright at the expected scale. |
| Camera alignment | Of 30 marked crosses, 29 could be measured. After correction, 26 were within 0.28 mm of their targets and three were 0.8–2.4 mm off. |

The settings above document observations on one sheet. They are not material recommendations. A low-power check left no visible mark. That does not establish that the beam was off.

## Controls, air and status

| Check | Observation |
|---|---|
| Pause during a cut | Marking stopped. Two earlier line jobs reported paused within 0.4 seconds. |
| Stop while paused or during beam-off motion | The machine reported idle after about 2–2.5 seconds. |
| Stop before confirmation | The waiting job was cancelled. |
| Lid events | The dashboard received opening and closing events. |
| Air disabled for a job | The air pump stayed off, the exhaust fans stayed on and the machine reported no fault. |
| Air by layer | With the beam off, the pump switched on, off and on at the expected layer boundaries. |
| Attended computer start | A beam-off job started over USB and over the network. Stop during the countdown prevented startup. |
| Copier guard | In the simulated button-press check, the driver cancelled copier mode in about a second. |

**Limits.** These observations cover one Education machine. Stop during an active cut, independent beam shutdown and physical interlock performance remain unverified. Use the manufacturer’s emergency procedure at the machine. [Safety](../SAFETY.md)

## Windows package and software verification

The [alpha 2 source checks](https://github.com/TheMHD1/laserbox-lightburn/actions/runs/52607375697) passed on Windows, macOS and Linux with Python 3.11 and 3.13. The Windows packaging check built the installer and portable application on Windows, opened the launcher, checked profile exports and removed the installed copy while preserving user data.

The Windows runner submitted both [sample jobs](../examples/README.md) to the local simulator, checked power and air settings and cancelled them. A separate loopback test exercised the published driver through its GRBL connection, including pause, local resume, normal completion and cancellation. It recorded zero simulated marks for the air test and seven strokes for the powered pattern.

The physical workshop and Wi-Fi results come from the machine operator. The Windows package checks used simulation. [Check compatibility with other models](OTHER_MODELS.md).
