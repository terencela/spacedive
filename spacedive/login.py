"""Start Spacedive when you log in: `spacedive login on|off|status`.

A LaunchAgent in ~/Library/LaunchAgents/app.spacedive.login.plist that runs `open <Spacedive.app>` once at login,
the same as a double-click (so macOS keeps the app's permissions). Turning it on does not start Spacedive now.
macOS shows it under System Settings > General > Login Items ("Allow in the Background"), named Spacedive.
`spacedive uninstall` removes it (it removes every app.spacedive* agent).
"""
from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path
from typing import Callable

LABEL = "app.spacedive.login"
BUNDLE_ID = "app.spacedive"


def plist_path() -> Path:
    return Path(os.environ.get("HOME") or Path.home()) / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def enabled() -> bool:
    return plist_path().exists()


def target() -> str:
    """The app the agent opens ("" when off or unreadable)."""
    try:
        with open(plist_path(), "rb") as f:
            args = plistlib.load(f).get("ProgramArguments") or []
        return args[-1] if args else ""
    except (OSError, plistlib.InvalidFileException, ValueError):
        return ""


def turn_on(app: Path) -> Path:
    p = plist_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "Label": LABEL,
        "ProgramArguments": ["/usr/bin/open", str(app)],
        "RunAtLoad": True,
        "LimitLoadToSessionType": "Aqua",
        "AssociatedBundleIdentifiers": [BUNDLE_ID],
        "ProcessType": "Interactive",
    }
    tmp = p.with_suffix(".tmp")
    with open(tmp, "wb") as f:
        plistlib.dump(body, f)
    tmp.replace(p)
    return p


def turn_off(run: Callable = subprocess.run) -> bool:
    """True when it was on. Also unloads it from this login session (no error when it is not loaded)."""
    p = plist_path()
    was = p.exists()
    if not was:  # nothing of ours in this HOME: never unload the same label another HOME's install loaded (tests)
        return False
    try:
        run(["/bin/launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass
    p.unlink(missing_ok=True)
    return was


def main(argv: list[str], out=print, find_app: Callable[[], Path | None] | None = None, run: Callable = subprocess.run) -> int:
    cmd = argv[0] if argv else "status"
    if cmd == "on":
        if find_app is None:
            from spacedive import doctor

            find_app = doctor.find_app
        app = find_app()
        if app is None:
            out("Spacedive.app is not installed, so there is nothing to start at login. Install it first (see: spacedive doctor).")
            return 1
        turn_on(app)
        out(f"Start at login: on. At your next login macOS opens {app}.")
        out("Turn off: spacedive login off  (or System Settings > General > Login Items)")
        return 0
    if cmd == "off":
        out("Start at login: off." if turn_off(run) else "Start at login was already off.")
        return 0
    if cmd == "status":
        out(f"Start at login: on ({target()})" if enabled() else "Start at login: off. Turn on: spacedive login on")
        return 0
    out("usage: spacedive login on|off|status")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
