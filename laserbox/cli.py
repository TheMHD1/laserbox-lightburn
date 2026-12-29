"""Local LightBurn bridge for the original Makeblock Laserbox."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import sys
import tempfile

from . import __version__, paths


def parser():
    root = argparse.ArgumentParser(prog="laserbox", description=__doc__, allow_abbrev=False)
    root.add_argument("--version", action="version", version=__version__)
    commands = root.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def add(name, help_text):
        return commands.add_parser(name, help=help_text, allow_abbrev=False)

    add("version", "Print the program version")
    add("demo", "Start an isolated simulated laser and dashboard on this computer")
    find = add("find", "Read identity information from a Laserbox")
    setup = add("setup", "Pair one machine and prepare its LightBurn device")
    for command in (find, setup):
        command.add_argument("--ip", help="Local IP address of your connected Laserbox")
        command.add_argument("--scan", action="store_true", help="Also look for Laserboxes on your own private LAN")
    setup.add_argument("--replace", action="store_true", help="Change the saved machine")
    setup.add_argument("--try-untested-model", action="store_true", help="Allow an untested family member in frame-only mode")
    setup.add_argument("--network-page", action="store_true", help="Enable the optional page for a trusted LAN")
    setup.add_argument("--yes", action="store_true", help="Accept a single machine without enabling autostart")
    run = add("run", "Run the driver and the local dashboard")
    run.add_argument("--background", action="store_true", help=argparse.SUPPRESS)
    add("status", "Show the running driver's state")
    add("doctor", "Check local settings and connectivity. Use doctor --help for report options")
    lb = add("lightburn", "Manage the LightBurn device and calibration files")
    lb.add_argument("action", choices=("install", "file", "preview", "remove", "camera"))
    lb.add_argument("--height", type=float, default=3.0, help="Camera reference height in mm")
    lb.add_argument("--out", type=Path, help="Destination for exported files")
    add("autostart", "Manage startup at login").add_argument("action", choices=("on","off","status"))
    add("network-page", "Manage the optional LAN page").add_argument("action", choices=("on","off","pin","status"))
    add("unlock", "Review a completed beam-off frame on an untested model")
    install = add("install", "Install from this source tree")
    install.add_argument("--no-setup", action="store_true")
    update = add("update", "Update from a local checkout or an unpacked download")
    update.add_argument("folder", type=Path, nargs="?")
    remove = add("uninstall", "Remove the installed driver and keep machine settings")
    for sub in (install, update, remove):
        sub.add_argument("--machine-is-idle", action="store_true", help="Only if you have personally verified idle at the machine")
    return root


@contextmanager
def simulation():
    """Never use the owner's real files, login settings or standard device ports."""
    from . import binding, discover
    from .fake import Fake
    with tempfile.TemporaryDirectory(prefix="laserbox-demo-") as directory, Fake() as fake:
        env = dict(fake.environment, LASERBOX_HOME=directory, LASERBOX_PORTS="21003")
        before = {name: os.environ.get(name) for name in env}
        try:
            os.environ.update(env)
            machine, = discover.discover()
            binding.bind(machine)
            yield fake
        finally:
            for name, old in before.items():
                if old is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = old


def _run(args):
    from . import binding, install, lightburn_profile, runner, service, wizard
    from .live_api import LiveClient
    name = args.command
    if name in ("install", "update", "uninstall") and Path(sys.executable).with_name("laserbox-bundle.txt").is_file():
        raise ValueError("Use the Windows installer to update, or Installed apps to remove the program. "
                         "For a portable copy, close the idle bridge before replacing or deleting its folder.")
    if name == "version":
        print(__version__)
    elif name == "find":
        return int(not wizard.find(args.ip, args.scan))
    elif name == "setup":
        return wizard.setup(args)
    elif name == "demo":
        with simulation():
            print("SIMULATION ONLY. No physical laser is connected. Press Ctrl+C to end.", flush=True)
            return runner.run()
    elif name == "run":
        return runner.run(background=args.background)
    elif name == "status":
        if runner.running() is None:
            print("Driver is not running.")
            return 1
        code, state = LiveClient(paths.private(), runner.ports()["api"]).json("GET", "/state")
        if code != 200:
            raise ValueError("Could not read driver state. Run laserbox doctor.")
        print("Machine:", (state.get("machine") or {}).get("state") or "unknown")
        print("LightBurn:", "connected" if state.get("lightburn_connected") else "disconnected")
        print("Job:", (state.get("job") or {}).get("phase") or "none reported")
        print("Dashboard:", runner.dashboard_url())
    elif name == "lightburn":
        if args.action == "install":
            wizard.add_device()
        elif args.action == "remove":
            print(lightburn_profile.change("remove"))
        elif args.action == "camera":
            from .tools import make_lightburn_camera
            folder = args.out or paths.support() / "lightburn" / "camera"
            return make_lightburn_camera.main(["--height", str(args.height), "--out", str(folder)])
        else:
            print(lightburn_profile.write_file(args.out, preview=args.action=="preview"))
    elif name == "autostart":
        if args.action == "status":
            print("Enabled" if service.enabled() else "Disabled")
        elif args.action == "on":
            if not binding.load_binding() or os.getenv("LASERBOX_SIMULATOR"):
                raise ValueError("Set up a real Laserbox before enabling startup.")
            print(service.on() or "Enabled at login.")
        else:
            service.stop_for_change()
            service.off()
            print("Disabled at login.")
    elif name == "network-page":
        wizard.network_page(args.action)
    elif name == "unlock":
        saved = binding.load_binding()
        if not saved or saved.get("trust") != "frame-only" or not saved.get("frame_unix"):
            raise ValueError("No untested machine with a completed frame is waiting for review.")
        if binding.profile_of(saved["identity"]).status != "untested":
            raise ValueError("This model is not eligible for review.")
        print("The model has not been tested. Read docs/OTHER_MODELS.md first.")
        if input("If you observed a correct, beam-off frame, type FRAME VERIFIED: ").strip() != "FRAME VERIFIED":
            raise ValueError("Cancelled. The restriction stays in place.")
        binding.unlock()
        print("Confirmation saved for this model and software.")
    elif name == "install":
        return install.install(setup=None if args.no_setup else (), machine_is_idle=args.machine_is_idle)
    elif name == "update":
        return install.update(args.folder, machine_is_idle=args.machine_is_idle)
    elif name == "uninstall":
        if not wizard.confirm("Remove this installed copy and keep local settings and job history?"):
            return 1
        install.uninstall(machine_is_idle=args.machine_is_idle)
    return 0


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if sys.version_info < (3, 11):
        print("Laserbox needs Python 3.11 or later.", file=sys.stderr)
        return 1
    try:
        if args[:1] == ["doctor"]:
            from .doctor import main as doctor
            return doctor(args[1:])
        if args == ["_check"]:
            from .install import self_check
            self_check()
            return 0
        if args[:1] == ["_part"]:
            from .runner import TITLES, part
            if len(args) not in (2, 3) or args[1] not in TITLES or args[2:] not in ([], ["--show"]):
                raise ValueError("Invalid driver process.")
            return part(args[1], show="--show" in args)
        return _run(parser().parse_args(args))
    except (EOFError, KeyboardInterrupt):
        print("Cancelled.", file=sys.stderr)
        return 130
    except (OSError, RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        from .live_api import LiveDown
        if not isinstance(exc, LiveDown):
            raise
        print(str(exc), file=sys.stderr)
        return 1
