# Inside the machine

The meaning of **Tested**, **Simulator** and **Read** is in the [overview](README.md). This page describes what we understood. It has no files, listings or instructions for changing anything.

## Parts

| Part | Task |
|---|---|
| Main computer, Allwinner H3 with Linux | network, camera, job files, all decisions |
| Motion board, STM32 or GD32 | motors, laser output, air pump |
| Light and button board | button, lid signal, coloured ring |
| Purifier and fan board | exhaust fans, purifier motor, water signals |

The main computer sends the job to the motion board over an internal USB line and refills its queue of up to 700 moves. The motion board also passes messages on for the other two boards. **Read.**

## Families and variants

- **The 40.15 family** is the original enclosed Laserbox, 40 W. The type codes `MLD`, `MLP`, `MLN` and `MLR` used the same package. **Read.**
- **Variants** differ in the motion board and other parts: `V1`, `V_high`, `V_low_GD407`, `V_low_ST407`. The package holds different files for them. **Read.**
- **The 40.18 family**, type code `MLM`, is a different machine: other bed, other boards, other commands, a blade. Its software does not belong on a 40.15 machine, and this driver refuses it. **Read.**
- Newer xTool machines have nothing to do with this family. LightBurn supports several of them directly.

Versions on our machine, all from the last package of the family, 40.15.022.01-ht1. **Tested** by asking the machine:

| Part | Version |
|---|---|
| Linux image | 40.15.019.00.ht4 |
| Service | 40.15.022.01.ht1 |
| Motion board, ST407 | 40.15.002.03.113 |
| Light and button board | 40.15.010.08 |
| Purifier board | 40.01.004.10 |

## Defects, and what the driver does about them

| Defect | Mark | The driver |
|---|---|---|
| The beam stays on while the head waits after a powered move | Simulator | ends every powered group with a move to the same point |
| A change of speed in a straight line can run too fast and at full power | Simulator | separates every change of speed |
| `M5` does not hold while moves are queued | Simulator | never sends it. Each move has its own power |
| Stop, pause and start overwrite each other, the last one wins | Simulator | repeats Stop, never sends a start or resume after it |
| A stop right after an upload is forgotten | Simulator | repeats Stop until two idle readings |
| If the line to the motion board stalls, a stop or pause can get lost while the machine reports success | Simulator | says "not confirmed" when it does not see the result. Use the lid or the power switch |
| Every ending is reported as finished | Simulator | listens for the stop and fault events |
| Lines are lost while the head homes | Simulator | waits before it sends the next job |
| A failed homing looks like a good one | Simulator | does not claim to know the position |
| The start request does not check the lid | Simulator | checks it just before, off by default |
| The setting that should disable copier mode has no effect | Tested | cancels a copy job as soon as it sees one |

We saw the last one on the machine. The lost stop was never seen on a real machine.

## Why we do not flash

Every defect above that touches a normal job can be avoided from outside. Against that small gain stand real risks:

- **There is no tested way back.** The machine has a second system, but it is an update tool, not a spare. If the first system fails, the machine may restart again and again. **Read.**
- **The controller boards cannot be fully restored from the package.** It does not contain their start programs. **Read.**
- **Some steps of the original update do not check their result.** **Read.**
- **Your settings are unique.** Camera grid, laser calibration and machine type exist only in your machine.

## If you think about recovery

- **Make a backup of the settings first.** The dashboard has **Back up machine settings**. It only reads. Keep the folder private.
- **Never start the machine from an SD card with the vendor's image.** It rewrites the internal storage, and a power cut at the wrong moment loses your calibration. **Read.**
- **Do not interrupt an update**, and do not switch the machine off and on again and again after a failed one.
- **Do not open the electronics yourself.** The laser supply can hold a deadly charge after it was unplugged. This is work for a person qualified for high voltage laser equipment.
- A complete copy of the internal storage and of each board, made by such a person, would be the first real safety net. We have none.

Please do not post firmware files, ways into the system or modified images here. See [CONTRIBUTING](../../CONTRIBUTING.md).
