"""`laserbox run`: keeps the driver, the dashboard and the optional network page running.

Each part is a program of its own, so that a fault in one of them does not stop the
others. Only one copy runs at a time. Other commands talk to it through two small files
in the support folder: run.json says what runs, run.request asks for something.

Every part ends when this program ends, because it then loses its standard input.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import threading
import time

from . import __version__, paths

DASHBOARD, NETWORK = "dashboard", "network"
TITLES = {"driver": "driver for LightBurn", DASHBOARD: "dashboard", NETWORK: "network page"}
MAX_LOG = 1024 * 1024
KEEP_LOGS = 5
WAITS = (1, 2, 5, 10, 30)            # seconds before a part that ended is started again
STEADY = 60.0                        # after so long, the next fault counts as the first one
GRACE = 8.0                          # seconds for a part to end by itself
LOST_JOB = ("The driver stopped while a job was active. The job may still be running. Go to the Laserbox and look. "
            "Open the lid if anything is wrong. The driver is started again now.")


def ports():
    """The local ports. LASERBOX_PORTS=21003 moves them, for tests and the demo."""
    text = os.environ.get("LASERBOX_PORTS", "")
    base = int(text) if re.fullmatch("[0-9]{4,5}", text) and 1024 <= int(text) <= 65000 else None
    return {"preview": base or 20003, DASHBOARD: (base or 20003) + 1, "driver": (base or 20003) + 2,
            "api": (base or 20003) + 3, NETWORK: base + 4 if base else 20080}


def dashboard_url():
    return f"http://127.0.0.1:{ports()[DASHBOARD]}"


def network_page_on():
    """The page for other computers is off until its owner switches it on."""
    return (paths.private() / "network-page").is_file()


# ---------------------------------------------------- files shared with other commands

def _lock_path():
    return paths.support() / "run.lock"


def running():
    """What the running copy wrote about itself, or None when nothing runs."""
    if not _lock_path().is_file():
        return None
    try:
        with paths.file_lock(_lock_path(), timeout=0):
            return None
    except TimeoutError:
        pass
    try:
        found = json.loads((paths.support() / "run.json").read_bytes())
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}                        # it is just starting


def ask(word):
    """Ask the running copy for "stop" or "dashboard"."""
    paths.write_private(paths.support() / "run.request", word)


def stop(timeout=30.0):
    """End the running copy and wait for it. True when nothing runs any more."""
    if running() is None:
        return True
    ask("stop")
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if running() is None:
            return True
        time.sleep(.1)
    return False


def port_free(port, host="127.0.0.1"):
    with socket.socket() as probe:
        if os.name == "nt":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError:
            return False
    return True


# ------------------------------------------------------------------------------ logs

class RotatingLog:
    """A line-oriented stdout that moves live.log to live.log.1 … .5 at 1 MiB."""

    encoding = "utf-8"

    def __init__(self, path, limit=MAX_LOG, keep=KEEP_LOGS, also=None):
        self.path, self.limit, self.keep, self.also = path, limit, keep, also
        self.lock = threading.Lock()
        paths.private_folder(path.parent)
        self.stream = self._open()

    def _open(self):
        return open(self.path, "a", encoding="utf-8", errors="replace")

    def write(self, text):
        with self.lock:
            if self.stream.tell() + len(text) > self.limit and self.stream.tell():
                self.stream.close()
                try:
                    for number in range(self.keep, 0, -1):
                        older = self.path.with_name(f"{self.path.name}.{number}")
                        newer = self.path.with_name(f"{self.path.name}.{number - 1}") if number > 1 else self.path
                        if newer.exists():
                            os.replace(newer, older)
                except OSError:
                    pass                 # on Windows somebody may be reading it. Try again next time
                self.stream = self._open()
            self.stream.write(text)
            self.stream.flush()
            if self.also is not None:
                try:
                    self.also.write(text)
                    self.also.flush()
                except (OSError, ValueError):
                    self.also = None     # that window was closed
        return len(text)

    def flush(self):
        pass

    def isatty(self):
        return False


# --------------------------------------------------------------------------- parts

def _end_with_parent():
    """Leave when the program that started this one is gone, or asks for it by closing our input."""
    def watch():
        try:
            while sys.stdin.buffer.read(1):
                pass
        except (OSError, ValueError, AttributeError):
            pass
        if os.name == "nt":
            import _thread
            _thread.interrupt_main(signal.SIGTERM)
        else:
            os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(GRACE - 3)
        os._exit(0)

    def end(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, end)
    signal.signal(signal.SIGINT, signal.SIG_IGN)         # Ctrl+C is for the program that started us
    threading.Thread(target=watch, daemon=True).start()


def part(name, show=False):
    """The main program of one part."""
    os.umask(0o077)
    _end_with_parent()
    log = RotatingLog(paths.logs() / {"driver": "live.log"}.get(name, name + ".log"), also=sys.stdout if show else None)
    sys.stdout = sys.stderr = log
    use, private = ports(), paths.private()
    try:
        if name == "driver":
            from . import live
            return live.main(["--port", str(use["driver"]), "--api-port", str(use["api"])])
        if name == DASHBOARD:
            from .connect.server import start
            start(private, use[DASHBOARD], use["preview"], live_port=use["api"])
        else:
            from .viewer import main
            main(["--port", str(use[NETWORK]), "--pin-file", str(private / "viewer-pin"),
                  "--dashboard", str(use[DASHBOARD])])
    except KeyboardInterrupt:
        pass
    except Exception:
        import traceback
        traceback.print_exc()
        return 1
    return 0


SOURCE = "import sys; sys.path.insert(0, sys.argv.pop(1)); from laserbox.cli import main; sys.exit(main())"


def program(python=None):
    """The command that starts this program, whatever folder is open and whatever the user's Python settings are."""
    root = Path(__file__).resolve().parents[1]
    if python is None and root.name != "site-packages":          # a source folder that was not installed
        return [sys.executable, "-B", "-c", SOURCE, str(root)]
    return [str(python or sys.executable), "-I", "-B", "-m", "laserbox"]


class Part:
    def __init__(self, name, show, clock=time.monotonic):
        self.name, self.show, self.clock = name, show, clock
        self.process, self.faults, self.began, self.again_at = None, 0, 0.0, 0.0
        self.closed = False              # ended by its own Quit button

    def start(self):
        command = program() + ["_part", self.name] + (["--show"] if self.show else [])
        early = open(paths.logs() / "start.log", "ab") if not self.show else None
        try:
            self.process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=early, stderr=early,
                creationflags=0 if self.show or os.name != "nt" else subprocess.CREATE_NO_WINDOW)
        finally:
            if early:
                early.close()
        self.began, self.closed = self.clock(), False

    def alive(self):
        return self.process is not None and self.process.poll() is None

    def ended(self):
        """Seconds until the next start, after this part ended by itself."""
        if self.clock() - self.began > STEADY:
            self.faults = 0
        wait = WAITS[min(self.faults, len(WAITS) - 1)]
        self.faults += 1
        self.again_at, self.process = self.clock() + wait, None
        return wait

    def close(self):
        """Ask it to end."""
        if self.process:
            try:
                self.process.stdin.close()
            except OSError:
                pass

    def finish(self):
        """Wait for the end, and force it when needed."""
        if self.process:
            for push in (lambda: None, self.process.terminate, self.process.kill):
                push()
                try:
                    self.process.wait(GRACE)
                    break
                except subprocess.TimeoutExpired:
                    continue
            self.process = None


# ---------------------------------------------------------------------- the program

class Supervisor:
    def __init__(self, *, background=False, say=print):
        self.background, self.say = background, say
        self.parts = {"driver": Part("driver", not background), DASHBOARD: Part(DASHBOARD, not background)}
        self.stopping, self.job, self.asked = threading.Event(), None, 0
        self.shown = None

    def job_now(self):
        """The phase of the active job, False when there is none, None when that is not known."""
        from .live_api import LiveClient, LiveDown
        try:
            status, found = LiveClient(paths.private(), ports()["api"]).json("GET", "/state", timeout=1.5)
        except LiveDown:
            return None
        if status != 200:
            return None
        return found["job"]["phase"] if found.get("job") else False

    def describe(self):
        state = {"pid": os.getpid(), "version": __version__, "prefix": sys.prefix, "ports": ports(),
                 "background": self.background,
                 "parts": {n: "closed" if p.closed else "running" if p.alive() else "waiting"
                           for n, p in self.parts.items()}}
        if state != self.shown:
            self.shown = state
            paths.write_private(paths.support() / "run.json", json.dumps(state))

    def request(self):
        path = paths.support() / "run.request"
        try:
            word = path.read_text("ascii").strip()
            path.unlink()
        except (OSError, UnicodeError):
            return
        if word == "stop":
            self.stopping.set()
        elif word == "dashboard":
            self.parts[DASHBOARD].closed = False

    def interrupted(self, *_):
        """Ctrl+C, or the system asks to end."""
        self.asked += 1
        if self.job and self.asked == 1 and not self.background:
            self.say("\nA job is active. It continues on the Laserbox when this program ends, and Stop on this "
                     "computer then no longer works. Press Ctrl+C again to end anyway.")
            return
        self.stopping.set()

    def look(self):
        """One round: start what should run, and notice what ended."""
        now = time.monotonic()
        if network_page_on() and NETWORK not in self.parts:
            self.parts[NETWORK] = Part(NETWORK, not self.background)
        elif not network_page_on() and NETWORK in self.parts:
            gone = self.parts.pop(NETWORK)
            gone.close()
            gone.finish()
            self.say("The network page is off.")
        for name, item in self.parts.items():
            if item.alive() or item.closed:
                continue
            if item.process is not None:
                code = item.process.returncode
                if name == DASHBOARD and code == 0:
                    item.closed, item.process = True, None
                    self.say("The dashboard was closed. The driver keeps running. To open it again: laserbox run")
                    continue
                if name == "driver" and self.job:
                    self.say(LOST_JOB)
                    self.notify()
                    self.job = None
                    item.faults = 0      # without a driver nobody can stop the job from here
                wait = item.ended()
                self.say(f"The {TITLES[name]} ended (code {code}). It starts again in {wait} s. "
                         f"The reason is in {paths.logs()}.")
            if now >= item.again_at:
                item.start()

    @staticmethod
    def notify():
        try:
            from .live_api import notify
            notify("Laserbox needs attention", "The driver stopped during a job. Go to the machine.")
        except Exception:                # only an extra. The message is in the log
            pass

    def run(self):
        paths.private_folder(paths.logs())
        signal.signal(signal.SIGINT, self.interrupted)
        signal.signal(signal.SIGTERM, lambda *_: self.stopping.set())
        if hasattr(signal, "SIGHUP"):
            signal.signal(signal.SIGHUP, lambda *_: self.stopping.set())       # the window was closed
        (paths.support() / "run.request").unlink(missing_ok=True)
        asked_at = 0.0
        try:
            while not self.stopping.is_set():
                self.look()
                self.describe()
                self.request()
                if time.monotonic() - asked_at > 2:
                    asked_at = time.monotonic()
                    job = self.job_now()
                    if job is not None:
                        self.job = job
                self.stopping.wait(.3)
        finally:
            if self.job:
                self.say("Ending while a job is active. The job continues on the Laserbox. Stay there. "
                         "The lid stops it.")
            for item in self.parts.values():
                item.close()
            for item in self.parts.values():
                item.finish()
            (paths.support() / "run.json").unlink(missing_ok=True)
        return 0


def run(background=False, ready=None, say=None):
    """Run until stopped. Returns the exit code. 0 means: do not start me again."""
    os.umask(0o077)
    if background:
        log = RotatingLog(paths.logs() / "run.log")
        sys.stdout = sys.stderr = log
        early = paths.logs() / "start.log"
        if early.is_file() and early.stat().st_size > MAX_LOG:
            early.unlink(missing_ok=True)

    def stamped(text):
        print(time.strftime("%Y-%m-%d %H:%M:%S"), text, flush=True)
    say = say or (stamped if background else lambda text: print(text, flush=True))
    from .binding import load_binding
    if load_binding() is None:
        say("No Laserbox is set up on this computer yet. Run: laserbox setup")
        return 0 if background else 1
    if running() is not None:
        ask("dashboard")
        say(f"Laserbox is already running. Dashboard: {dashboard_url()}")
        return 0
    try:
        with paths.file_lock(_lock_path(), timeout=1):
            use = ports()
            for name in ("driver", "api", DASHBOARD, "preview"):
                for _ in range(20):          # a copy that just ended may need a moment
                    if free := port_free(use[name]):
                        break
                    time.sleep(.25)
                if not free:
                    say(f"Another program already uses port {use[name]} on this computer. An older Laserbox driver may "
                        "still be running. Quit that program, or restart the computer, and try again.")
                    return 1
            supervisor = Supervisor(background=background, say=say)
            if ready:
                ready(supervisor)
            say(f"Starting Laserbox {__version__}. Dashboard: {dashboard_url()}")
            return supervisor.run()
    except TimeoutError:
        say("Laserbox is already starting in another window.")
        return 0
