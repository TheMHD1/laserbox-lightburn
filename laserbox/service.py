"""Start Laserbox by itself when the user logs in. Never needs administrator rights.

macOS: a LaunchAgent. Linux: a systemd user service. Windows: the user's own start-up
list in the registry, the one that Task Manager shows under Startup apps. (A Task
Scheduler entry at log-on usually asks for an administrator, so it is not used.)

On every system `laserbox run --background` is started, which keeps the parts running.
It ends with code 0 when it should stay away, for example after `laserbox autostart off`.
"""
from __future__ import annotations

import os
from pathlib import Path
import plistlib
import subprocess
import sys
import time

from . import paths, runner

LABEL = "com.laserbox.lightburn"
UNIT = "laserbox-lightburn.service"
RUN_KEY, RUN_NAME = r"Software\Microsoft\Windows\CurrentVersion\Run", "Laserbox LightBurn"
HEAD_REST = 60.0                     # seconds after a job in which the head may still travel back
LOOK = "Look at the machine. Only if nothing moves and no job is active, add --machine-is-idle."


class ServiceError(RuntimeError):
    """What went wrong and what to do."""


class Busy(ServiceError):
    """A job is active, or nobody can tell."""


# ---------------------------------------------------------------- which program

def installed_python():
    """The Python of the installed version (see install.py), or None."""
    try:
        name = (paths.support() / "current").read_text("utf-8").strip()
    except (OSError, UnicodeError):
        return None
    return python_in(paths.support() / "versions" / name) if name and "/" not in name and "\\" not in name else None


def python_in(folder):
    path = folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    return path if path.exists() else None


def command(python=None):
    """What the system starts at log-in."""
    # A bundled Windows runtime must keep using its own modules, even if an
    # older source installation recorded a different interpreter.
    bundled = os.name == "nt" and Path(sys.executable).with_name("laserbox-bundle.txt").is_file()
    found = runner.program(python or (sys.executable if bundled else installed_python()))
    if os.name == "nt":                          # pythonw has no window
        quiet = Path(found[0]).with_name("pythonw.exe")
        if quiet.is_file():
            found[0] = str(quiet)
    return found + ["run", "--background"]


def _environment():
    home = os.environ.get("LASERBOX_HOME")
    return {"LASERBOX_HOME": str(paths.support())} if home else {}


def _call(*args):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=40)
    except FileNotFoundError:
        return subprocess.CompletedProcess(args, 127, "", f"{args[0]} was not found")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, "", f"{args[0]} did not answer")


# ----------------------------------------------------------------------- macOS

class Mac:
    title = "a LaunchAgent"

    def __init__(self):
        self.path = Path.home() / f"Library/LaunchAgents/{LABEL}.plist"
        self.domain = f"gui/{os.getuid()}" if hasattr(os, "getuid") else "gui/0"

    def loaded(self):
        return _call("/bin/launchctl", "print", f"{self.domain}/{LABEL}").returncode == 0

    def enabled(self):
        return self.path.is_file()

    def text(self, python=None):
        log = str(paths.logs() / "start.log")
        found = {"Label": LABEL, "ProgramArguments": command(python), "RunAtLoad": True, "ThrottleInterval": 10,
                 "KeepAlive": {"SuccessfulExit": False}, "ProcessType": "Interactive",
                 "StandardOutPath": log, "StandardErrorPath": log}
        if env := _environment():
            found["EnvironmentVariables"] = env
        return plistlib.dumps(found)

    def unload(self):
        if not self.loaded():
            return
        _call("/bin/launchctl", "bootout", f"{self.domain}/{LABEL}")
        for _ in range(300):
            if not self.loaded():
                return
            time.sleep(.1)
        raise ServiceError("macOS did not stop the old version. Restart the Mac and try again.")

    def on(self, python=None):
        self.unload()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        paths.private_folder(paths.logs())
        paths.write_private(self.path, self.text(python))
        if _call("/bin/launchctl", "print", self.domain).returncode:
            return "Nobody is logged in on the screen of this Mac. Laserbox starts at the next log-in."
        _call("/bin/launchctl", "enable", f"{self.domain}/{LABEL}")
        for _ in range(10):                      # bootstrap fails for a moment while the old process leaves
            done = _call("/bin/launchctl", "bootstrap", self.domain, str(self.path))
            if done.returncode == 0 or self.loaded():
                return ""
            time.sleep(.5)
        raise ServiceError("macOS did not start Laserbox. " + done.stderr.strip()[-200:])

    def off(self):
        self.unload()
        self.path.unlink(missing_ok=True)

    def start(self):
        if not self.loaded():
            return self.on()
        _call("/bin/launchctl", "kickstart", f"{self.domain}/{LABEL}")


# ----------------------------------------------------------------------- Linux

class Linux:
    title = "a systemd user service"

    def __init__(self):
        self.path = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd/user" / UNIT

    def enabled(self):
        return self.path.is_file()

    def text(self, python=None):
        def quoted(word):
            return '"' + word.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$") + '"'
        env = "".join(f"Environment={quoted(f'{k}={v}').replace('$$', '$')}\n" for k, v in _environment().items())
        return (f"[Unit]\nDescription=Laserbox driver for LightBurn\n\n[Service]\n"
                f"ExecStart={' '.join(map(quoted, command(python)))}\n{env}"
                "Restart=on-failure\nRestartSec=5\nTimeoutStopSec=40\nKillMode=mixed\n\n"
                "[Install]\nWantedBy=default.target\n").encode()

    def check(self):
        if (done := _call("systemctl", "--user", "show-environment")).returncode:
            raise ServiceError("Autostart needs systemd for your user, and it did not answer here "
                               f"({(done.stderr.strip() or 'no reason given')[:120]}). Start Laserbox by hand with: "
                               "laserbox run. Or let your desktop start that command when you log in.")

    def on(self, python=None):
        self.check()
        paths.write_private(self.path, self.text(python))
        for args in (("daemon-reload",), ("enable", UNIT), ("restart", UNIT)):
            done = _call("systemctl", "--user", *args)
            if done.returncode:
                raise ServiceError(f"systemd did not start Laserbox. {done.stderr.strip()[-200:]}")
        return ""

    def off(self):
        if self.enabled():
            _call("systemctl", "--user", "disable", "--now", UNIT)
            self.path.unlink(missing_ok=True)
            _call("systemctl", "--user", "daemon-reload")

    def start(self):
        done = _call("systemctl", "--user", "restart", UNIT)
        if done.returncode:
            raise ServiceError(f"systemd did not start Laserbox. {done.stderr.strip()[-200:]}")


# --------------------------------------------------------------------- Windows

class Windows:
    title = "the start-up list of your Windows account"

    @staticmethod
    def _key(write=False):
        import winreg
        return winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                  winreg.KEY_SET_VALUE if write else winreg.KEY_QUERY_VALUE)

    def enabled(self):
        import winreg
        try:
            with self._key() as key:
                winreg.QueryValueEx(key, RUN_NAME)
            return True
        except OSError:
            return False

    def on(self, python=None):
        import winreg
        try:
            with self._key(write=True) as key:
                winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, subprocess.list2cmdline(command(python)))
        except OSError as exc:
            raise ServiceError(f"Windows did not allow the start-up entry ({exc}). Start Laserbox by hand with: "
                               "laserbox run") from None
        if not runner.stop():
            raise ServiceError("The running Laserbox did not end. Restart the computer.")
        self.start(python)
        return ""

    def off(self):
        import winreg
        try:
            with self._key(write=True) as key:
                winreg.DeleteValue(key, RUN_NAME)
        except OSError:
            pass

    def start(self, python=None):
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        for extra in (subprocess.CREATE_BREAKAWAY_FROM_JOB, 0):      # not every window allows leaving its job
            try:
                subprocess.Popen(command(python), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, close_fds=True, creationflags=flags | extra)
                return
            except OSError as exc:
                reason = exc
        raise ServiceError(f"Windows did not start Laserbox ({reason}). Start it by hand with: laserbox run")


def system():
    return Mac() if sys.platform == "darwin" else Windows() if os.name == "nt" else Linux()


# ------------------------------------------------------------------ for the others

def enabled():
    return system().enabled()


def wait_running(python=None, timeout=30.0):
    """Wait until the driver and the dashboard answer. True or False."""
    from .live_api import LiveClient, LiveDown
    client = LiveClient(paths.private(), runner.ports()["api"])
    wanted = None if python is None else str(Path(python).parents[1])
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        found = runner.running()
        if found and found.get("parts", {}).get("driver") == "running" and (
                wanted is None or os.path.normcase(str(found.get("prefix"))) == os.path.normcase(wanted)):
            try:
                if client.json("GET", "/state", timeout=2)[0] == 200:
                    return True
            except LiveDown:
                pass
        time.sleep(.2)
    return False


def on(python=None):
    """Start now and at every log-in. Returns a note for the owner, or ""."""
    note = system().on(python)
    if not note and not wait_running(python):
        raise ServiceError(f"Laserbox was started but does not answer. Run: laserbox doctor. The reason may be in "
                           f"{paths.logs()}.")
    return note


def off():
    """Do not start at log-in, and end what runs now."""
    system().off()
    if not runner.stop():
        raise ServiceError("The running Laserbox did not end. Close its window, or restart the computer.")


def why_busy():
    """Why the driver must not be stopped now, or None. Raises Busy when that cannot be found out."""
    if runner.running() is None:
        return None
    from .live_api import LiveClient, LiveDown
    client = LiveClient(paths.private(), runner.ports()["api"])
    try:
        status, state = client.json("GET", "/state")
        if status != 200:
            raise LiveDown("refused")
        if state["job"]:
            return "A job is active. Wait until it has ended, or press Stop, then try again."
        if state["head"]["moving"]:
            return "The head is moving. Wait a moment, then try again."
        last = state["last_job"] or {}
        if last.get("started_unix") and last.get("duration_s") is not None:
            left = last["started_unix"] + last["duration_s"] + HEAD_REST - time.time()
            if 0 < left <= HEAD_REST:            # the next driver could not know that it still moves
                return f"The head may still be returning from the last job. Try again in {left:.0f} seconds."
        return None
    except (LiveDown, KeyError, TypeError):
        raise Busy("The running driver does not say whether a job is active. " + LOOK) from None


def stop_for_change(machine_is_idle=False):
    """End the driver, but only between jobs. Returns whether it ran. Raises Busy."""
    if runner.running() is None:
        return False
    if not machine_is_idle:
        if reason := why_busy():
            raise Busy(reason)
        from .live_api import LiveClient, LiveDown
        try:                                     # from here it refuses new jobs, so none can slip in
            status, answer = LiveClient(paths.private(), runner.ports()["api"]).json(
                "POST", "/action", b'{"action": "retire"}')
        except LiveDown:
            raise Busy("The running driver stopped answering. " + LOOK) from None
        if status != 200:
            raise Busy("The driver has just taken a job. " + str(answer.get("error") or ""))
    if not runner.stop():
        raise ServiceError("The running Laserbox did not end. Close its window, or restart the computer.")
    return True
