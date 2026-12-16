"""The everyday commands that make Spacedive easy to run and check.

    spacedive status          5 lines: running, key, permissions, start at login, version
    spacedive try             30-second self test, nothing on screen is touched (spacedive/selftest.py)
    spacedive key [set]       where the key comes from and whether it works; `set` stores a new one (spacedive/apikey.py)
    spacedive login on|off    start at login (spacedive/login.py)
"""
from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path
from typing import Callable

NEEDED = ("accessibility", "input_monitoring", "microphone")  # Speech Recognition is optional live text: never "needed"


def version(code: Path | None = None) -> str:
    from spacedive import apikey

    try:
        return tomllib.loads(((code or apikey.code_dir()) / "pyproject.toml").read_text())["project"]["version"]
    except (OSError, KeyError, ValueError):
        return "?"


def _tilde(p: Path | str) -> str:
    s, h = str(p), str(Path.home())
    return "~" + s[len(h):] if s.startswith(h + "/") else s


def permissions_line(data: Path, app: Path | None) -> str:
    from spacedive import setup

    f = data / "runtime" / "permissions.json"
    try:
        saved = json.loads(f.read_text())
    except (OSError, ValueError):
        if app is None:
            return "unknown: Spacedive.app is not installed (see: spacedive doctor)"
        return "not checked yet: open Spacedive once (it asks for what it needs), or run: spacedive doctor"
    perms = saved.get("perms") or {}
    off = [setup.name_of(p) for p in setup.required_missing(perms)]
    later = [setup.name_of(p) for p in NEEDED if perms.get(p) == "not_asked"]
    when = saved.get("time", "?")
    if off:
        return f"off: {', '.join(off)} (at the last start, {when}). Fix: spacedive doctor --fix"
    if later:
        return f"on; {', '.join(later)} not asked yet (macOS asks the first time you speak). Checked {when}"
    return f"all on (checked at the last start, {when})"


def status(out=print, offline: bool = False, running: Callable[[], list[int]] | None = None,
           key_status=None, app: Path | None | str = "find", data: Path | None = None) -> int:
    """Five plain lines. Exit 0 when Spacedive can work (key ok, no permission off)."""
    from spacedive import apikey, doctor, local, login

    data = data or doctor.home()
    if app == "find":
        app = doctor.find_app()
    if running is None:
        from spacedive import control

        running = lambda: control.find_running()["main"]  # noqa: E731
    pids = running()
    out(f"Running:         yes (pid {', '.join(map(str, pids))}). Stop: spacedive stop" if pids else "Running:         no. Start: spacedive")
    if local.enabled():
        key_ok = True
        out("Key:             not needed (local only)")
    else:
        import httpx

        st = key_status if key_status is not None else apikey.current(for_app=True, offline=offline, client=httpx.Client(timeout=4.0))[0]
        key_ok = st.status in apikey.OK_STATES or st.status == "unchecked"
        out(f"Key:             {'ok' if key_ok else 'PROBLEM'}: {st.line()}")
    perm = permissions_line(data, app)  # type: ignore[arg-type]
    out(f"Permissions:     {perm}")
    out(f"Start at login:  {'on' if login.enabled() else 'off (turn on: spacedive login on)'}")
    where = f"app {_tilde(app)}" if app else "app not installed"
    out(f"Version:         Spacedive {version()}; {where}; code {_tilde(apikey.code_dir())}")
    return 0 if key_ok and not perm.startswith("off") else 1


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    cmd, rest = (args[0], args[1:]) if args else ("status", [])
    if cmd == "status":
        from spacedive import config  # noqa: F401  (the same .env/Keychain view the app has)

        return status(offline="--offline" in rest)
    if cmd == "try":
        from spacedive import selftest

        return selftest.main(rest)
    if cmd == "key":
        from spacedive import apikey

        return apikey.main(rest or ["check"])
    if cmd == "login":
        from spacedive import login

        return login.main(rest)
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
