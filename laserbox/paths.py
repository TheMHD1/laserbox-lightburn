"""Where this program keeps its files, and the few file jobs that differ between systems.

Nothing here creates a folder until something is written into it.
"""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import stat
import sys
import tempfile
import time

NAME = "Laserbox LightBurn"


def support() -> Path:
    """The folder with settings, logs and job history. LASERBOX_HOME overrides it."""
    chosen = os.environ.get("LASERBOX_HOME")
    if chosen:
        return Path(chosen).expanduser().absolute()
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support" / NAME
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / NAME
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "laserbox-lightburn"


def private() -> Path:
    """Which laser this is, its camera grid, addresses, PIN and keys. Never share this folder."""
    return support() / "private"


def logs() -> Path:
    return support() / "logs"


def private_file_ok(info) -> bool:
    """An ordinary file that no other user of this computer can read.

    `info` is from lstat(). Windows has no such bits: there the user's own profile
    folder keeps others out.
    """
    if not stat.S_ISREG(info.st_mode):
        return False
    return os.name == "nt" or info.st_uid == os.getuid() and not stat.S_IMODE(info.st_mode) & 0o077


def private_folder(path) -> Path:
    """Make a folder that only this user can open."""
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def replace(source, target):
    """os.replace. On Windows a reader or a virus scanner can hold the old file for a moment."""
    for wait in (.02, .05, .1, .2, .5, None):
        try:
            return os.replace(source, target)
        except PermissionError:
            if os.name != "nt" or wait is None:
                raise
            time.sleep(wait)


def write_private(path, data):
    """Write bytes or text so that a reader sees the old file or the whole new one."""
    path = Path(path)
    private_folder(path.parent)
    fd, part = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + "-")     # 0600 on POSIX
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data.encode("utf-8") if isinstance(data, str) else data)
            out.flush()
            os.fsync(out.fileno())
        replace(part, path)
    except BaseException:
        Path(part).unlink(missing_ok=True)
        raise


@contextmanager
def file_lock(path, timeout=10.0):
    """One program at a time. Raises TimeoutError. The lock file itself stays behind, empty.

    The system lets go of the lock by itself when a program ends or crashes.
    """
    path = Path(path)
    private_folder(path.parent)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        until = time.monotonic() + timeout
        while not _try_lock(fd):
            if time.monotonic() >= until:
                raise TimeoutError(f"Another program is using {path.name}.")
            time.sleep(.02)
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)


if os.name == "nt":
    import msvcrt

    def _try_lock(fd):
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock(fd):
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _try_lock(fd):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False

    def _unlock(fd):
        fcntl.flock(fd, fcntl.LOCK_UN)
