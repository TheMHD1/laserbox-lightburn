# What LightBurn expects

Learned with LightBurn 2.2.00 on a Mac. The meaning of **Tested**, **Simulator** and **Read** is in the [overview](README.md).

## A GRBL laser on the network

The driver is a small TCP server that speaks GRBL 1.1. In LightBurn the device has the type GRBL, connection "Ethernet/TCP", address `127.0.0.1` and port `20005`. **Tested.**

- **Greeting:** `Grbl 1.1h ['$' for help]` as soon as LightBurn connects.
- **Every empty line needs an `ok`.** LightBurn sends one twice a second and stays "Busy" without the answer. **Tested.**
- **`?` gets a status line** at once, without an `ok`.
- **`$$`, `$I`, `$G` and `$#`** are asked when it connects. Answer them all, also with plain standard values. `$30=1000` makes S1000 full power.
- **A Frame has no program end.** There is no `M2` at the end, only silence. Accept it after a pause. **Tested.**
- **Stop** is the byte Ctrl-X (0x18). **Pause** is `!`, **resume** is `~`. They arrive between the lines, so look for them before you split the text into lines.
- **Text in `[MSG:…]`** appears in the Console window.

LightBurn thinks a job is done when all lines have their `ok`. The driver therefore holds back the last answers until the machine has really ended. Otherwise LightBurn would show "ready" while the laser still waits for the button.

## Device settings that matter

| Setting | Value | Why |
|---|---|---|
| Size | 490 x 290 mm | the machine's bed |
| Origin | top left | as in the original app |
| Start From | Absolute Coords | the machine has no movable origin |
| S value max | 1000 | 100 % |
| Fire button, laser on when framing | off | never fire a CO2 laser by hand |
| Frame continuously | off | each frame is an uploaded job |
| Z axis | off | the driver sets the focus from the thickness |

## Air

LightBurn writes `M8` for a layer with Air on and `M9` without. On this machine those words mean something else, so the driver translates them. See [job-format.md](job-format.md#air-assist).

## The camera

LightBurn wants a lens calibration and an alignment before it shows an overlay. Our picture is already flat, so both are trivial. A calibration file (`.lbcm`) can carry them. No public description of the format exists, so this is what we found:

| Item | Finding | Mark |
|---|---|---|
| Lens calibration | an identity lens is accepted. Matrices are written column after column | Tested |
| Alignment | needs the picture size, a matrix from pixels to mm, and the resolution in pixels per **metre**: 4000 for 4 per mm | Tested |
| Direction of Y | counts down for a device with its origin at the top left | Tested |
| Names | the alignment must name the lens calibration it was made with. Import both from the same file | Read |
| Import | works on an existing camera. The last page must be closed with **Finish**. **Cancel** throws the import away | Tested |

LightBurn reads a network camera about once a second. It can move, turn and stretch the picture but not bend it. The bending is done before LightBurn gets the picture.

Files from LightBurn 1 use other names and do not help. The MIT licensed project [octoburn](https://github.com/chrisns/octoburn) was a useful source for the alignment part.

## The REST interface

LightBurn 2.2 has a local [REST interface](https://github.com/LightBurnSoftware/LightBurn-REST). It lists layers and accepts SVG and DXF drawings with a position. It does not return the finished toolpath. The Shop pages use it to put a drawing in the right place. When you give a position, use the drawing's **centre**: the meaning of its corners changed between versions. **Read.**
