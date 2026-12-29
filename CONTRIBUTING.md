# Contributing

Thank you for helping. The most useful thing is a report from a machine or computer that nobody has tried yet, good or bad.

## Report a problem or a result

1. Run `laserbox doctor --report report.txt`. The report leaves out serial numbers, addresses, names and PINs.
2. Read it before you post it.
3. Open an issue and choose **Problem** or **Another model worked / did not work**.

**Do not post** your serial number, PIN, the folder `private`, the camera link, or photos with people or addresses in them.

If you find a way for strangers to misuse the machine or this software, do not write it in an issue. Use **Security → Report a vulnerability** on GitHub if it is offered. Otherwise open an issue that says only that you found something.

## Send a change

- Keep it small, with one purpose, and in plain English.
- Add a test. How to run them is in [DEVELOPING](docs/DEVELOPING.md). No laser is needed.
- Python 3.11 or later, standard library only. Pillow is the one exception, for pictures.
- Say what you tested on a real machine and what you did not.

## What we do not accept

- Anything that belongs to Makeblock, xTool or LightBurn: firmware, programs, decompiled code, manuals, icons. Facts in your own words are welcome.
- Modified firmware, or ways into the machine's system.
- Changes that weaken safety: the lid check, the button as the normal start, the copier guard, the limits for unknown models, or starting and moving from the network page.
- Private data of any machine or person.

Your contribution is published under the [MIT licence](LICENSE).
