# What we learned about the original Laserbox

Notes for people who want to build on this project or keep these machines alive. They are written in our own words. No vendor files, code or listings are here, and please do not add any.

Every fact carries one of three marks:

- **Tested**: seen on the one real machine, an MLP Education with variant `V_low_ST407`, service 40.15.022.01.ht1 and motion board 40.15.002.03.113.
- **Simulator**: seen when the packaged controller program ran offline in a simulator. No motors, no beam, no real timing.
- **Read**: learned by reading the software. Never tried.

"Simulator" and "Read" facts can be wrong for your machine, even if it is the same model. The installed program was never compared byte by byte with the packaged one.

- [protocol.md](protocol.md): how a computer talks to the machine
- [job-format.md](job-format.md): what a job file looks like
- [machine-behaviour.md](machine-behaviour.md): states, button, lid, copier mode, air, water, sleep
- [motion.md](motion.md): speeds, accelerations, what makes a job faster
- [camera.md](camera.md): the bed camera and its grid
- [lightburn.md](lightburn.md): what LightBurn 2.2 expects from a GRBL laser on the network
- [firmware.md](firmware.md): parts of the system, versions, defects, and why we do not flash

If you test one of the "Read" facts on a real machine, please [tell us](../../CONTRIBUTING.md).
