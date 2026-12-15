"""One Spacedive at a time: a pid file in the user data folder. `autodo stop` reads it too (spacedive/control.py)."""
from __future__ import annotations

import os
from pathlib import Path

from spacedive import config


def pid_file() -> Path:
    return config.DATA / "runtime" / "spacedive.pid"


_file = pid_file  # old name


def already_running(pid_file: Path | None = None) -> bool:
    f = pid_file or _file()
    try:
        pid = int(f.read_text().strip())
        os.kill(pid, 0)
        return pid != os.getpid()
    except (OSError, ValueError):
        return False


def remember(pid_file: Path | None = None) -> None:
    f = pid_file or _file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(str(os.getpid()))


def forget(pid_file: Path | None = None) -> None:
    """Remove the pid file when it is ours."""
    f = pid_file or _file()
    try:
        if int(f.read_text().strip()) == os.getpid():
            f.unlink()
    except (OSError, ValueError):
        pass
