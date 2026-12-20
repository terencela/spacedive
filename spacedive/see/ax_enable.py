"""Chromium browsers and Electron apps build their Accessibility tree only when an assistive client asks.

`enable(pid)` asks once per running app: only a Chromium browser or an Electron app, only when the flag is off,
AXManualAccessibility first (it changes nothing else), AXEnhancedUserInterface only when that one is refused and the
app is a Chromium browser (Enhanced UI also changes window animation and placement, so native apps never get it).
A failed set is tried again after RETRY_S.

What we turned on is turned off again when Spacedive exits (`restore`, atexit), and after a crash at the next start:
the list is kept in `ax-flipped.json` in the data folder, and only the same process (pid and launch time) is touched.
SPACEDIVE_AX_ENABLE=off turns all of this off.
"""
from __future__ import annotations

import atexit
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

MANUAL = "AXManualAccessibility"
ENHANCED = "AXEnhancedUserInterface"
RETRY_S = 30.0
AX_TIMEOUT_S = 0.25
FILE = "ax-flipped.json"
MAX_ROWS = 64

# Browsers built on Chromium, by bundle id prefix family (stable, beta, dev and canary builds).
CHROMIUM = frozenset("ai.perplexity.comet com.brave.Browser com.brave.Browser.beta com.brave.Browser.nightly com.google.Chrome com.google.Chrome.beta com.google.Chrome.canary com.google.Chrome.dev com.microsoft.edgemac com.microsoft.edgemac.Beta com.microsoft.edgemac.Canary com.microsoft.edgemac.Dev com.naver.Whale com.openai.atlas com.operasoftware.Opera com.operasoftware.OperaGX com.vivaldi.Vivaldi com.yandex.desktop.yandex-browser company.thebrowser.Browser company.thebrowser.dia net.imput.helium org.chromium.Chromium ru.yandex.desktop.yandex-browser".split())

_lock = threading.Lock()
_done: dict[tuple[int, float], float] = {}            # (pid, launch) -> 0 handled, else when a set failed
_flipped: dict[tuple[int, float], str] = {}          # (pid, launch) -> the attribute we turned on
_crash_checked = False
_atexit = False


def off() -> bool:
    return (os.environ.get("SPACEDIVE_AX_ENABLE") or "").strip().lower() in ("off", "0", "false", "no")


def reset() -> None:
    """Tests: forget every app."""
    global _crash_checked, _atexit
    with _lock:
        _done.clear()
        _flipped.clear()
        _crash_checked = False


# ------------------------------------------------------------------ which apps

def is_electron(bundle_path: str | None) -> bool:
    return bool(bundle_path) and Path(bundle_path, "Contents", "Frameworks", "Electron Framework.framework").exists()


def kind(bundle_id: str | None, bundle_path: str | None) -> str:
    """"chromium", "electron" or "" (never asked)."""
    if (bundle_id or "") in CHROMIUM:
        return "chromium"
    return "electron" if is_electron(bundle_path) else ""


class LiveApps:
    """The real system: NSRunningApplication for who an app is, AX for the flags."""

    def identity(self, pid: int) -> tuple[str, str, float] | None:
        """(bundle id, bundle path, launch time) of a running app, or None."""
        try:
            from AppKit import NSRunningApplication  # type: ignore

            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid))
            if app is None:
                return None
            url, when = app.bundleURL(), app.launchDate()
            return (str(app.bundleIdentifier() or ""), str(url.path()) if url is not None else "",
                    round(float(when.timeIntervalSince1970()), 3) if when is not None else 0.0)
        except Exception:  # noqa: BLE001
            return None

    def _app(self, pid: int) -> Any:
        import ApplicationServices as AS  # type: ignore

        el = AS.AXUIElementCreateApplication(int(pid))
        AS.AXUIElementSetMessagingTimeout(el, AX_TIMEOUT_S)
        return el

    def read(self, pid: int, attr: str) -> bool | None:
        import ApplicationServices as AS  # type: ignore

        try:
            err, v = AS.AXUIElementCopyAttributeValue(self._app(pid), attr, None)
        except Exception:  # noqa: BLE001
            return None
        return bool(v) if err == 0 and v is not None else None

    def set(self, pid: int, attr: str, value: bool) -> bool:
        import ApplicationServices as AS  # type: ignore

        try:
            return AS.AXUIElementSetAttributeValue(self._app(pid), attr, bool(value)) == 0
        except Exception:  # noqa: BLE001
            return False


APPS: Any = LiveApps()


def _file(data: Path | None = None) -> Path:
    if data is None:
        from spacedive import config

        data = config.DATA
    return Path(data) / FILE


def _save(rows: dict[tuple[int, float], str], data: Path | None = None) -> None:
    try:
        p = _file(data)
        if not rows:
            p.unlink(missing_ok=True)
            return
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps([[pid, launch, attr] for (pid, launch), attr in list(rows.items())[-MAX_ROWS:]]))
        tmp.replace(p)
    except OSError:
        pass


def restore_after_crash(data: Path | None = None, apps: Any = None) -> int:
    """A previous run that ended without restoring left these apps with the flag on: set it back on each one that
    is still the same process. Returns how many were set back."""
    apps = apps or APPS
    p = _file(data)
    try:
        rows = json.loads(p.read_text())
    except (OSError, ValueError):
        return 0
    n = 0
    for row in rows if isinstance(rows, list) else []:
        try:
            pid, launch, attr = int(row[0]), float(row[1]), str(row[2])
        except (TypeError, ValueError, IndexError):
            continue
        who = apps.identity(pid)
        if who is not None and who[2] == launch and attr in (MANUAL, ENHANCED):
            n += bool(apps.set(pid, attr, False))
    try:
        p.unlink(missing_ok=True)
    except OSError:
        pass
    return n


def enable(pid: int | None, *, force: bool = False, apps: Any = None, data: Path | None = None,
           clock: Callable[[], float] = time.monotonic) -> str:
    """Make a Chromium or Electron app fill its Accessibility tree. Returns what happened: "flipped:<attr>",
    "already", "skipped", "failed", "" (asked before, or off). `force`: any app (its page showed nothing)."""
    global _crash_checked, _atexit
    if not pid or pid <= 0 or pid == os.getpid() or off():
        return ""
    apps = apps or APPS
    if not _crash_checked:
        _crash_checked = True
        restore_after_crash(data, apps)
    who = apps.identity(pid)
    if who is None:
        return ""
    key = (int(pid), who[2])
    with _lock:
        when = _done.get(key)
        if when is not None and (when == 0 or clock() - when < RETRY_S):
            return ""
    what = kind(who[0], who[1])
    if not what and not force:
        with _lock:
            _done[key] = 0
        return "skipped"
    if apps.read(pid, MANUAL) is True or (what == "chromium" and apps.read(pid, ENHANCED) is True):
        with _lock:
            _done[key] = 0
        return "already"
    attr = MANUAL if apps.set(pid, MANUAL, True) else ""
    if not attr and what == "chromium" and apps.set(pid, ENHANCED, True):
        attr = ENHANCED
    with _lock:
        if not attr:
            _done[key] = clock() or 1e-9  # try again after RETRY_S
            return "failed"
        _done[key] = 0
        _flipped[key] = attr
        rows = dict(_flipped)
    _save(rows, data)
    if not _atexit:
        _atexit = True
        atexit.register(restore)
    return "flipped:" + attr


def restore(apps: Any = None, data: Path | None = None) -> int:
    """Turn the flag off again in every app we turned it on for (still the same process). Returns how many."""
    apps = apps or APPS
    with _lock:
        rows = dict(_flipped)
        _flipped.clear()
        _done.clear()
    n = 0
    for (pid, launch), attr in rows.items():
        who = apps.identity(pid)
        if who is not None and who[2] == launch:
            n += bool(apps.set(pid, attr, False))
    if rows:
        _save({}, data)
    return n
