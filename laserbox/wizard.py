"""Set up one machine. No job, motion or firmware requests belong here."""
from __future__ import annotations

from . import binding, discover, lightburn_profile, paths, runner, service
from .connect.device import simulator


def confirm(prompt):
    try:
        return input(prompt + " [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def find(ip=None, scan=False):
    """Report each machine once, without printing the serial or its fingerprint."""
    found = discover.discover(ip=ip, scan=scan)
    distinct = {}
    for item in found:
        distinct.setdefault(item.serial_hash, item)
    for n, item in enumerate(distinct.values(), 1):
        print(f"{n}. {item.variant} ({item.profile.status}) via {item.via.upper()} — {item.package}")
        print(item.profile.reason)
    if not distinct:
        print("No Laserbox found. Check the cable and power or pass --ip with its local address.")
    return list(distinct.values())


def add_device():
    """Only change recognized preferences. Otherwise let the owner import a profile."""
    try:
        print(lightburn_profile.change("install"))
    except lightburn_profile.NeedsImport as exc:
        print(exc)
        print(lightburn_profile.IMPORT_HELP.format(path=lightburn_profile.write_file()))


def network_page(action):
    path = paths.private() / "network-page"
    if action == "off":
        path.unlink(missing_ok=True)
        print("Network page disabled.")
        return
    if action == "status":
        print("Enabled" if runner.network_page_on() else "Disabled")
        return
    if simulator() is not None:
        raise ValueError("The simulator uses only local connections.")
    if action == "on":
        if not binding.load_binding():
            raise ValueError("Run laserbox setup first.")
        paths.write_private(path, "enabled\n")
        print("The optional page is enabled. Use it only on a trusted network. Use laserbox network-page pin locally.")
        return
    if not path.is_file():
        raise ValueError("The optional network page is off.")
    from .viewer import load_pin
    print(load_pin(paths.private() / "viewer-pin"))


def setup(args):
    if runner.running() is not None:
        raise ValueError("Setup needs the previous driver to be closed. Wait for all work to finish first.")
    if simulator() is not None:
        raise ValueError("Use laserbox demo for a simulation. Setup is for a real machine.")
    print("Read SAFETY.md. Setup reads the machine identity and camera grid. It sends no job.")
    matches = find(args.ip, args.scan)
    if not matches:
        return 1
    if len(matches) != 1:
        if args.yes:
            raise ValueError("Several machines answered. Run setup interactively to choose one.")
        index = input("Enter the number of the Laserbox beside you, or press Enter to cancel: ").strip()
        if not index.isdecimal() or not 1 <= int(index) <= len(matches):
            raise ValueError("Setup cancelled.")
        chosen = matches[int(index) - 1]
    else:
        chosen = matches[0]
    if chosen.profile.status == "refused":
        raise ValueError(chosen.profile.reason)
    if not args.yes and not confirm("Use this Laserbox on this computer?"):
        return 1
    saved = binding.bind(chosen, replace=args.replace, allow_untested=args.try_untested_model)
    for text in saved["notes"]:
        print(text)
    print("Machine saved. Confirm material thickness in LightBurn for each session.")
    add_device()
    if args.network_page:
        network_page("on")
    if not args.yes and confirm("Start the driver when you log in?"):
        print(service.on() or "Driver started and enabled at login.")
    else:
        print("Start the driver with laserbox run. To start at login, use laserbox autostart on.")
    print("Check the connection with laserbox doctor. The dashboard is at", runner.dashboard_url())
    return 0
