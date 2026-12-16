"""One Spacedive at a time: a pid file in the user data folder. `autodo stop` reads it too (spacedive/control.py).

Next to it, spacedive.pid.id holds when that process started (as `ps` shows it). After a crash the pid may belong to some
other program by now: a pid whose start time differs is not Spacedive, so it is never "already running" and the stale
files are removed before `autodo stop` reads them.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from spacedive import config


def _started(pid: int) -> str:
    """When process `pid` started, as `ps -o lstart` prints it ("" when unknown)."""
    try:
        return subprocess.run(["ps", "-o", "lstart=", "-p", str(int(pid))], capture_output=True, text=True,
                              timeout=3).stdout.strip()
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return ""


def _id_file(f: Path) -> Path:
    return f.with_name(f.name + ".id")


def _drop_stale(f: Path) -> None:
    """Remove the pid file when the process it names is gone or is another program now (a reused pid)."""
    try:
        if f.exists() and _id_file(f).exists() and live_pid(f) is None:
            f.unlink(missing_ok=True)
            _id_file(f).unlink(missing_ok=True)
    except (OSError, ValueError):
        pass


def pid_file() -> Path:
    f = config.DATA / "runtime" / "spacedive.pid"
    _drop_stale(f)  # `autodo stop` (spacedive/control.py) reads it right after: never a stranger's pid
    return f


_file = pid_file  # old name


def live_pid(pid_file: Path | None = None) -> int | None:
    """The pid in the file while that same process runs, else None. A file from before the start time was kept
    (no .id next to it) counts while the pid is alive."""
    f = pid_file or _file()
    try:
        pid = int(f.read_text().strip())
        os.kill(pid, 0)
    except (OSError, ValueError):
        return None
    try:
        stored = _id_file(f).read_text().strip()
    except FileNotFoundError:
        return pid
    except OSError:
        return None
    return pid if stored and _started(pid) == stored else None


def already_running(pid_file: Path | None = None) -> bool:
    pid = live_pid(pid_file)
    return pid is not None and pid != os.getpid()


def remember(pid_file: Path | None = None) -> None:
    f = pid_file or _file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(str(os.getpid()))
    started = _started(os.getpid())
    if started:
        _id_file(f).write_text(started)
    else:
        _id_file(f).unlink(missing_ok=True)


def forget(pid_file: Path | None = None) -> None:
    """Remove the pid file when it is ours."""
    f = pid_file or _file()
    try:
        if int(f.read_text().strip()) == os.getpid():
            f.unlink()
            _id_file(f).unlink(missing_ok=True)
    except (OSError, ValueError):
        pass
