"""Local commands for the Windows launcher. No motion, laser or job actions."""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import shutil
import sys
import threading
import time

from . import __version__, binding, discover, lightburn_profile, paths, runner, service
from .connect.device import Offline, simulator
from .connect.link import usable
from .live_api import LiveClient, LiveDown


def _profile_files():
    target = paths.private_folder(paths.support() / "lightburn")
    lightburn_profile.write_file(target)
    lightburn_profile.write_file(target, preview=True)
    shutil.copyfile(Path(__file__).with_name("data") / "Laserbox-materials.clb",
                    target / "Laserbox-materials.clb")
    return target


def _find(address):
    if simulator() is not None:
        raise ValueError("Pairing is unavailable during simulation.")
    if runner.running() is not None:
        raise ValueError("Finish all jobs and close the local bridge before pairing.")
    if address:
        if not usable(address):
            raise ValueError("Enter the printer's private IPv4 address or leave it blank for USB.")
        found = [discover.ask(address)]
    else:
        found = discover.discover()
    machines = {}
    for candidate in found:
        machines.setdefault(candidate.serial_hash, candidate)
    if not machines:
        raise ValueError("No Laserbox replied. Check power and the USB cable or enter its network address.")
    if len(machines) > 1:
        raise ValueError("More than one machine replied. Enter the address of your machine or connect only one.")
    machine, = machines.values()
    if machine.profile.status != "tested":
        raise ValueError(machine.profile.reason + " See the other models guide before proceeding.")
    return machine


def _ready(ports, *, demo=False):
    connection = http.client.HTTPConnection("127.0.0.1", ports["dashboard"], timeout=1)
    try:
        connection.request("GET", "/api/session")
        response = connection.getresponse()
        data = json.loads(response.read(8192))
        return (response.status == 200 and data.get("simulated") is demo
                and isinstance(data.get("session"), str))
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def overview():
    saved = binding.load_binding()
    running = runner.running()
    answer = {"version": __version__, "bound": bool(saved), "active": running is not None,
              "ready": False, "model": saved["identity"]["variant"] if saved else "",
              "message": "The bridge is closed." if saved else "Pair your Laserbox to get started."}
    if running is None:
        return answer
    ports = runner.ports()
    answer["message"] = "Waiting for the local driver and dashboard."
    try:
        code, state = LiveClient(paths.private(), ports["api"]).json("GET", "/state", timeout=1)
        if code != 200:
            return answer
        m = state.get("machine") or {}
        answer["ready"] = _ready(ports)
        answer["message"] = ("Laserbox connected." if m.get("online") else "Bridge running. Waiting for the Laserbox.")
        if state.get("job"):
            answer["message"] = "A job is active. Use the dashboard to check its status."
    except (LiveDown, OSError, ValueError):
        pass
    return answer


def _wait(*, demo=False):
    ports = runner.ports()
    end = time.monotonic() + 20
    while time.monotonic() < end:
        if _ready(ports, demo=demo):
            return {"url": runner.dashboard_url()}
        time.sleep(.2)
    raise ValueError("The dashboard did not open. Check Diagnostics for the reason.")


def _demo():
    """Keep the demo alive only while its launcher's input pipe is open."""
    from .cli import simulation
    with simulation():
        def ready(supervisor):
            def close_on_eof():
                try:
                    sys.stdin.buffer.readline(8)
                finally:
                    supervisor.stopping.set()
            threading.Thread(target=close_on_eof, daemon=True).start()
        original = sys.stdout, sys.stderr
        try:
            return runner.run(background=True, ready=ready)
        finally:
            log = sys.stdout
            sys.stdout, sys.stderr = original
            if isinstance(log, runner.RotatingLog):
                log.stream.close()  # Windows cannot remove an open demo log.


def handle(action, data):
    if action == "state":
        return overview()
    if action == "demo-ready":
        # The demo always has a separate, temporary home and dedicated loopback ports.
        before = os.environ.get("LASERBOX_PORTS")
        try:
            os.environ["LASERBOX_PORTS"] = "21003"
            return _wait(demo=True)
        finally:
            if before is None:
                os.environ.pop("LASERBOX_PORTS", None)
            else:
                os.environ["LASERBOX_PORTS"] = before
    if action == "support":
        return {"folder": str(paths.private_folder(paths.support()))}
    if action == "diagnostics":
        from . import doctor
        folder = paths.private_folder(paths.support() / "reports")
        path = folder / time.strftime("check-%Y%m%d-%H%M%S.txt")
        paths.write_private(path, doctor.report_text(doctor.run_checks()))
        return {"path": str(path)}
    if action == "files":
        return {"folder": str(_profile_files())}
    if action == "camera":
        from .tools import make_lightburn_camera
        from contextlib import redirect_stdout
        import io
        folder = paths.support() / "lightburn" / "camera"
        with redirect_stdout(io.StringIO()):
            code = make_lightburn_camera.main(["--height", "3", "--out", str(folder)])
        if code:
            raise ValueError("The local camera profiles could not be written.")
        return {"folder": str(folder)}
    if action in ("find", "pair"):
        machine = _find(str(data.get("ip") or "").strip())
        if action == "find":
            return {"variant": machine.variant, "link": machine.via, "identity": machine.serial_hash}
        # Re-read the machine and compare before changing a binding. Never use a new
        # machine that replaced an earlier answer at the same network address.
        if machine.serial_hash != data.get("identity"):
            raise ValueError("The machine changed. Select Pair again.")
        saved = binding.bind(machine)
        return {"folder": str(_profile_files()), "message": " ".join(saved["notes"])}
    if action == "ready":
        return _wait()
    if action == "close":
        # This retires an idle driver only. A busy or unreachable driver is refused.
        service.stop_for_change()
        return {"message": "Local bridge closed."}
    if action == "install-check":
        if runner.running() is not None:
            raise ValueError("Close the bridge after the current job ends, then try again.")
        return {"message": "The bridge is closed."}
    if action == "unregister":
        if runner.running() is not None:
            raise ValueError("Close the bridge before removing the program.")
        if os.name == "nt":
            import winreg
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, service.RUN_KEY, 0,
                                    winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as key:
                    command = winreg.QueryValueEx(key, service.RUN_NAME)[0]
                    # Never remove a startup entry for another installation.
                    import subprocess
                    if command == subprocess.list2cmdline(service.command(sys.executable)):
                        winreg.DeleteValue(key, service.RUN_NAME)
            except FileNotFoundError:
                pass
        return {"message": "Ready to remove the application."}
    raise ValueError("Unknown launcher command.")


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if args == ["demo"]:
        return _demo()
    try:
        if len(args) != 1:
            raise ValueError("One launcher command is required.")
        data = json.loads(sys.stdin.buffer.readline(4096)) if args[0] in ("pair", "find") else {}
        result = handle(args[0], data)
        print(json.dumps(result))
        return 0
    except (OSError, ValueError, RuntimeError, Offline) as exc:
        print(json.dumps({"error": str(exc)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
