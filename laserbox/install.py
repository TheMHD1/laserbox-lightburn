"""Install or update the program for this user, from a downloaded folder.

    python3 -m laserbox install            (the supplied shell and batch launchers do this)

Every version gets its own folder in the support folder, with its own copy of Python's
packages. The new one is built and tried first. Only then the running one is stopped,
and only between two jobs. When the new one does not start, the old one is put back.
Your settings, the job history and LightBurn stay as they are.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from . import __version__, paths, service

NEEDED = ("pyproject.toml", "laserbox/__main__.py", "laserbox/live.py", "laserbox/connect/web/index.html",
          "laserbox/data/Laserbox-materials.json")
MARK = "Made by the Laserbox LightBurn installer"
PATH_LINE = f'export PATH="$HOME/.local/bin:$PATH"    # {MARK}\n'
VERSION = re.compile(r"[0-9][0-9A-Za-z.]*-[0-9]{8}-[0-9]{6}")
# What an uninstall may delete. Anything else in the support folder is left alone.
PROGRAM = ("versions", "current", "bin", "python", "uv", "source", "start-here.txt", "run.lock", "run.json",
           "run.request", "install.lock")
DATA = ("private", "logs", "lightburn", "backups", "shop")


class InstallError(RuntimeError):
    """What went wrong and what to do."""


def versions():
    return paths.support() / "versions"


def current():
    """The folder of the version in use, or None."""
    python = service.installed_python()
    return python.parents[1] if python else None


def _point(folder):
    paths.write_private(paths.support() / "current", folder.name + "\n")


# --------------------------------------------------------------------- building

def check_python():
    if sys.version_info < (3, 11):
        raise InstallError(f"This Python is {sys.version.split()[0]}. Laserbox needs Python 3.11 or newer, "
                           "from https://www.python.org/downloads/")
    try:
        import ensurepip                         # noqa: F401  (Debian and Ubuntu leave it out)
        import venv                              # noqa: F401
    except ImportError:
        raise InstallError("This Python cannot make its own package folder. On Debian or Ubuntu run: "
                           "sudo apt install python3-venv. Then start the installation again.") from None


def build(source, say=print):
    """Make a new version folder and check that it starts. Nothing that runs is touched."""
    source = Path(source).resolve()
    missing = [n for n in NEEDED if not (source / n).is_file()]
    if missing:
        raise InstallError(f"The folder {source} is not complete ({missing[0]} is missing). Download and unpack the "
                           "whole ZIP again.")
    check_python()
    found = re.search(r'__version__ = "([0-9][0-9A-Za-z.]*)"', (source / "laserbox/__init__.py").read_text("utf-8"))
    if not found:
        raise InstallError(f"The folder {source} has no version number. Download it again.")
    folder = versions() / f"{found[1]}-{time.strftime('%Y%m%d-%H%M%S')}"
    paths.private_folder(folder.parent)
    say(f"Installing Laserbox {found[1]}. This takes about a minute.")
    try:
        _run([sys.executable, "-m", "venv", str(folder)], "Python could not make its package folder.")
        python = service.python_in(folder)
        with tempfile.TemporaryDirectory(prefix="laserbox-") as work:        # pip would leave files in the source
            copy = Path(work) / "source"
            shutil.copytree(source / "laserbox", copy / "laserbox",
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            for name in ("pyproject.toml", "README.md", "LICENSE"):
                if (source / name).is_file():
                    shutil.copy2(source / name, copy / name)
            _run([str(python), "-I", "-m", "pip", "install", "--no-input", "--disable-pip-version-check", "--quiet",
                  "--prefer-binary", str(copy)],
                 "The packages could not be installed. This step needs an internet connection.")
        _run([str(python), "-I", "-B", "-m", "laserbox", "_check"], "The new version does not start.")
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return folder


def _run(command, problem):
    try:
        done = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=900)
    except (OSError, subprocess.SubprocessError) as exc:
        raise InstallError(f"{problem} {exc}") from None
    if done.returncode:
        raise InstallError(f"{problem} Nothing was changed.\n{(done.stderr or done.stdout).strip()[-1200:]}")


def self_check():
    """In the new version: load every part, and make sure that its files are there."""
    from PIL import features
    from . import binding, discover, live, viewer, wizard       # noqa: F401
    from .connect import server
    if not features.check("jpg"):
        raise InstallError("The picture library cannot read photos.")
    missing = [name for name, _ in server.FILES.values() if not (server.WEB / name).is_file()]
    if missing or not server.materials()["materials"]:
        raise InstallError("Files of the dashboard are missing: " + ", ".join(missing or ["materials"]))
    server.shop_routes()
    print(__version__)


# ------------------------------------------------------------------ switching over

def activate(folder, *, machine_is_idle=False, say=print):
    """Use this version from now on. Puts the old one back when the new one does not start."""
    before, auto = current(), service.enabled()
    ran = service.stop_for_change(machine_is_idle)
    _point(folder)
    if auto:
        try:
            if note := service.on(service.python_in(folder)):
                say(note)
        except service.ServiceError as exc:
            if before is None or before == folder:
                raise InstallError(f"{exc}") from None
            _point(before)
            try:
                service.system().off()
                service.runner.stop()
                service.on(service.python_in(before))
                back = "The version from before is running again."
            except service.ServiceError as again:
                back = f"The version from before was put back, but it does not answer either. {again}"
            raise InstallError(f"The new version did not start. {exc}\n{back}") from None
        say("The new version is running.")
    elif ran:
        say("Laserbox was stopped for the update. Start it again with: laserbox run")
    for old in versions().iterdir():
        if VERSION.fullmatch(old.name) and old not in (folder, before):
            shutil.rmtree(old, ignore_errors=True)


# ------------------------------------------------------------- the command "laserbox"

def command_path():
    if os.name == "nt":
        return paths.support() / "bin" / "laserbox.cmd"
    return Path.home() / ".local/bin/laserbox"


def write_command(folder):
    """Make `laserbox` start this version. Returns the path, or None when a stranger's file is there."""
    path, python = command_path(), service.python_in(folder)
    home = os.environ.get("LASERBOX_HOME") and str(paths.support())
    if os.name == "nt":
        lines = ["@echo off", f"rem {MARK}"] + ([f'set "LASERBOX_HOME={home}"'] if home else []) + [
            f'"{python}" -I -B -m laserbox %*']
        text = "\r\n".join(lines) + "\r\n"
    else:
        def quoted(value):
            return "'" + str(value).replace("'", "'\\''") + "'"
        text = f"#!/bin/sh\n# {MARK}\n" + (f"export LASERBOX_HOME={quoted(home)}\n" if home else "") + (
            f'exec {quoted(python)} -I -B -m laserbox "$@"\n')
    if os.path.lexists(path) and MARK not in _text(path):
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    paths.write_private(path, text.encode("mbcs" if os.name == "nt" else "utf-8"))
    path.chmod(0o755)
    return path


def _text(path):
    try:
        return path.read_bytes()[:4000].decode("utf-8", "replace")
    except OSError:
        return ""


def on_path():
    folder = os.path.normcase(str(command_path().parent))
    return folder in [os.path.normcase(p.rstrip("/\\")) for p in os.environ.get("PATH", "").split(os.pathsep)]


def shell_file():
    """The start file of the user's shell on a Mac or on Linux, or None when it is not known."""
    shell = Path(os.environ.get("SHELL", "")).name
    return {"zsh": Path.home() / ".zprofile", "bash": Path.home() / (
        ".bash_profile" if sys.platform == "darwin" else ".profile")}.get(shell)


def add_to_path():
    """Let new windows find the command. Returns one sentence."""
    if on_path():
        return "The command is: laserbox"
    direct = f"Until then, or if that fails, use the whole path:\n  {_shown(command_path())}"
    if os.name == "nt":
        import winreg
        folder = str(command_path().parent)
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, "Environment", 0,
                                winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as key:
            try:
                value, kind = winreg.QueryValueEx(key, "Path")
            except OSError:
                value, kind = "", winreg.REG_EXPAND_SZ
            if folder.lower() not in [p.lower() for p in value.split(";")]:
                winreg.SetValueEx(key, "Path", 0, kind, ";".join([p for p in value.split(";") if p] + [folder]))
                _tell_windows()
        return f"In a new window, the command is: laserbox\n{direct}"
    path = shell_file()
    if path is None:
        return f"The command is not on your PATH. Use the whole path:\n  {_shown(command_path())}"
    if MARK not in _text(path):
        with open(path, "a", encoding="utf-8") as out:
            out.write("\n" + PATH_LINE)
    return f"In a new Terminal window, the command is: laserbox\n{direct}"


def _tell_windows():
    """Programs started from now on see the new Path without a new log-in."""
    try:
        import ctypes
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x1A, 0, "Environment", 2, 3000, None)
    except (OSError, AttributeError):
        pass


def _shown(path):
    return f'"{path}"' if " " in str(path) else str(path)


# -------------------------------------------------------------------- the commands

def install(source=None, *, machine_is_idle=False, setup=(), say=print):
    """Everything from a downloaded folder to a ready program. Then the setup starts."""
    source = Path(source or Path(__file__).resolve().parents[1])
    paths.private_folder(paths.support())
    try:
        with paths.file_lock(paths.support() / "install.lock", timeout=0):
            if not machine_is_idle and service.runner.running() is not None and (reason := service.why_busy()):
                raise InstallError(reason)       # say so before a minute of work
            folder = build(source, say)
            try:
                activate(folder, machine_is_idle=machine_is_idle, say=say)
            except (InstallError, service.ServiceError):
                if current() != folder:
                    shutil.rmtree(folder, ignore_errors=True)
                raise
            paths.write_private(paths.support() / "source", str(source.resolve()) + "\n")
            path = write_command(folder)
    except TimeoutError:
        raise InstallError("Another installation is running. Wait until it has ended.") from None
    say(add_to_path() if path else f"The file {command_path()} belongs to another program and was left alone. "
        f"Start Laserbox with:\n  {_shown(service.python_in(folder))} -m laserbox")
    if setup is None:
        return 0
    say("")
    return subprocess.run(service.runner.program(service.python_in(folder)) + ["setup", *setup]).returncode


def update(folder=None, *, machine_is_idle=False, yes=False, say=print):
    """Install again, from a new download or from the Git folder of the last installation."""
    if folder is None:
        try:
            folder = Path((paths.support() / "source").read_text("utf-8").strip())
        except OSError:
            folder = None
        if folder is None or not (folder / ".git").exists():
            raise InstallError("To update, download the newest ZIP, unpack it and start its installer: Install on "
                               "Mac.command, Install on Windows.bat, or install.sh. Your settings stay. If it is already "
                               "unpacked: laserbox update FOLDER")
        say(f"Getting the newest files into {folder}.")
        try:
            done = subprocess.run(["git", "-C", str(folder), "pull", "--ff-only"], timeout=300)
        except (OSError, subprocess.SubprocessError) as exc:
            raise InstallError(f"Git did not work ({exc}). Nothing was changed.") from None
        if done.returncode:
            raise InstallError("Git could not get the newest files. Nothing was changed. The lines above say why.")
    folder = Path(folder).expanduser().resolve()
    if not (folder / "laserbox/install.py").is_file():
        raise InstallError(f"{folder} is not an unpacked Laserbox folder.")
    # The new version's own installer does the work. -P would hide the folder from Python.
    extra = ["--machine-is-idle"] if machine_is_idle else []
    base = getattr(sys, "_base_executable", None) or sys.executable
    return subprocess.run([base, "-B", "-m", "laserbox", "install", "--no-setup", *extra], cwd=folder).returncode


def uninstall(*, data=False, machine_is_idle=False, say=print):
    """Remove the program. `data` also removes settings, the PIN, logs and the job history."""
    service.stop_for_change(machine_is_idle)
    service.off()
    path = command_path()
    if MARK in _text(path):
        path.unlink(missing_ok=True)
    _forget_path()
    root = paths.support()
    gone = [root / n for n in PROGRAM + (DATA if data else ())]
    if os.name == "nt" and Path(sys.prefix).is_relative_to(root):
        _remove_later(gone)                      # a running program cannot delete itself there
    else:
        for item in gone:
            shutil.rmtree(item, ignore_errors=True) if item.is_dir() and not item.is_symlink() else (
                item.unlink(missing_ok=True))
        if data:
            try:
                root.rmdir()
            except OSError:
                pass                             # something of yours is still in it
    say("Laserbox was removed." + ("" if data else f" Your settings and the job history are still in {root}."))


def _forget_path():
    if os.name == "nt":
        import winreg
        folder = str(command_path().parent).lower()
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0,
                                winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as key:
                value, kind = winreg.QueryValueEx(key, "Path")
                rest = ";".join(p for p in value.split(";") if p.lower() != folder)
                if rest != value:
                    winreg.SetValueEx(key, "Path", 0, kind, rest)
        except OSError:
            pass
        return
    path = shell_file()
    if path and MARK in _text(path):
        text = path.read_text("utf-8")
        path.write_text(text.replace("\n" + PATH_LINE, "").replace(PATH_LINE, ""), "utf-8")


def _remove_later(items):
    lines = ["@echo off", "ping -n 4 127.0.0.1 >nul"]
    lines += [f'if exist "{i}\\" (rmdir /s /q "{i}") else (del /q "{i}" 2>nul)' for i in items]
    script = Path(tempfile.gettempdir()) / f"laserbox-remove-{os.getpid()}.cmd"
    script.write_bytes(("\r\n".join(lines + ['del "%~f0"']) + "\r\n").encode("mbcs"))
    subprocess.Popen(["cmd", "/c", str(script)], creationflags=subprocess.CREATE_NO_WINDOW,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
