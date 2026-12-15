"""How Spacedive acts on the screen: one switch for the desktop loop and the instant commands.

    drive       the real mouse and keyboard, like a person (default). Moving the mouse takes over.
    background  acts through Accessibility in the target app (AXPress, set value, keys to that app);
                clicks that need a point are sent to the app only. The pointer never moves.
    dry_run     plans the step, shows the buddy pointer at the target, posts nothing.

Set with ``SPACEDIVE_RUN_MODE`` (Settings → Mode, ``spacedive settings set mode …``), or for one command with
``spacedive --dry-run "…"``. The older ``SPACEDIVE_CLICK=ax`` still reads as background.
"""
from __future__ import annotations

import contextlib
import os
import threading
from typing import Iterator

MODES = ("drive", "background", "dry_run")
ENV = "SPACEDIVE_RUN_MODE"
_ALIASES = {"dry": "dry_run", "dry-run": "dry_run", "dryrun": "dry_run", "plan": "dry_run",
            "bg": "background", "ax": "background", "invisible": "background",
            "mouse": "drive", "live": "drive", "real": "drive"}
_LOCAL = threading.local()  # a per-command override (spacedive --dry-run, the demo)


def normalise(value: str | None) -> str:
    v = (value or "").strip().lower()
    v = _ALIASES.get(v, v)
    return v if v in MODES else ""


def current() -> str:
    forced = getattr(_LOCAL, "mode", "")
    if forced:
        return forced
    v = normalise(os.environ.get(ENV))
    if v:
        return v
    click = (os.environ.get("SPACEDIVE_CLICK") or "").strip().lower()
    return "background" if click in ("ax", "invisible", "off", "0") else "drive"


def dry() -> bool:
    return current() == "dry_run"


def background() -> bool:
    return current() == "background"


@contextlib.contextmanager
def forced(mode: str) -> Iterator[str]:
    """Run one command in `mode` on this thread, whatever the setting says."""
    m = normalise(mode)
    if not m:
        raise ValueError(f"unknown mode {mode!r}: one of {', '.join(MODES)}")
    before = getattr(_LOCAL, "mode", "")
    _LOCAL.mode = m
    try:
        yield m
    finally:
        _LOCAL.mode = before


def label(mode: str | None = None) -> str:
    return {"drive": "Drive (real mouse)", "background": "Background (pointer stays put)",
            "dry_run": "Dry run (shows, posts nothing)"}[mode or current()]
