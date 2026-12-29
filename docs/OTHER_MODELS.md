# Other models

The driver was tested on one machine. This page is for owners of a different one.

## 1. Find out what you have

Connect the Laserbox by USB or network cable, switch it on and run:

```
laserbox find
```

It only reads the version. You see one of three answers:

- **tested:** the same model and variant as ours. Install normally.
- **untested:** the same family, but nobody has tried it. Go on below.
- **refused:** the driver does not know this machine and will not work with it.

| Machine | Status | Why |
|---|---|---|
| MLP, `V_low_ST407` | tested | the one we used |
| MLD, MLN or MLR, `V_low_ST407` | untested | same electronics, other type of machine |
| `V_low_GD407` | untested | same main software and job files, but another chip on the motion board, with its own software |
| `V_high` | untested | same software, but another purifier |
| `V1` | refused | the name does not say which motion board is inside, and two machine families use it |
| MLM | refused | another machine with other software |
| Anything else | refused | unknown |

The first three letters are the start of the serial number.

**Do not remove the check to get past "refused".** Directions, focus height or commands can differ, and the head could hit something.

## 2. Review before connecting

An untested variant is never a confirmed match. Ask a qualified technician to compare the bed geometry, axis directions, safety circuits, focusing mechanism and controller versions. Use the simulator first. The setup option `--try-untested-model` only permits a supported family member to enter frame-only mode. The restriction is checked again before upload.

## 3. Commissioning limits

A completed frame alone cannot establish correct power control or interlock behavior. A technician must independently establish that output can be isolated and stopped before commissioning an untested machine. Keep the machine in frame-only mode until that work is complete. The software records a completed frame and asks for an explicit confirmation before changing that restriction.

## 4. Tell us

Open an issue with **Another model worked / did not work**. Include the output of `laserbox find` and the file from `laserbox doctor --report report.txt`. Do not post your serial number. Its first three letters are enough.

One good report does not make a model "tested" for everybody, but it helps the next owner.

## Add a model to the program

This is for programmers. The models are in [`laserbox/profiles.py`](../laserbox/profiles.py).

1. Collect the version answer of the machine. Remove the serial number.
2. Compare a job from the original app with the output of [`laserbox/live_job.py`](../laserbox/live_job.py): header, footer, directions, power scale, focus, air. Your own job from your own machine is fine. Do not send us files of the app.
3. Check the states, the copier mode and the bed size. See [the knowledge pages](knowledge/README.md).
4. Add the variant with the status `untested` and one sentence that says why. Add a test.
5. Change it to `tested` only after independent commissioning and documented hardware tests, and list them in [TESTED](TESTED.md).

A machine of another family needs its own job format. That is more than a new profile.
