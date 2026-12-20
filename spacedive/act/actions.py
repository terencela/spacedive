"""macOS execution layer. Everything here is plain code: no model involved."""
from __future__ import annotations
from spacedive.act.synth import post as synth_post  # tagged, held keys/buttons tracked (spacedive/act/synth.py)

import contextlib
import contextvars
import os
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

# ---------------------------------------------------------------- apps

APP_DIRS = [
    Path("/Applications"),
    Path("/Applications/Utilities"),
    Path("/System/Applications"),
    Path("/System/Applications/Utilities"),
    Path.home() / "Applications",
]

# Apps that are almost always worth having in the choice set even if not installed
# in /Applications (they live in system locations or are aliases people say aloud).
ALWAYS_APPS = ["Finder", "Safari", "Terminal", "System Settings", "Notes", "Messages",
               "Mail", "Calendar", "Music", "Reminders", "Photos", "Calculator",
               "TextEdit", "Preview", "Activity Monitor", "FaceTime", "Maps"]


APPS_TTL_S = 60.0  # an app installed while Spacedive runs is offered within a minute
_APPS: dict[str, object] = {"at": None, "names": []}


def app_bundles(dirs: list[Path] | None = None) -> list[Path]:
    """Every .app in the app folders, and one folder deeper (suites keep theirs in a folder of their own:
    /Applications/Adobe Photoshop 2025/Adobe Photoshop 2025.app)."""
    out: list[Path] = []
    for d in dirs if dirs is not None else APP_DIRS:
        try:
            entries = sorted(Path(d).iterdir())
        except OSError:
            continue
        for p in entries:
            if p.suffix == ".app":
                out.append(p)
            elif p.is_dir() and not p.name.startswith(".") and not p.is_symlink() and p.name != "Utilities":
                try:
                    out.extend(q for q in sorted(p.iterdir()) if q.suffix == ".app")
                except OSError:
                    continue
    return out


def running_apps() -> list[str]:
    """Names of the regular apps running now (Dock apps; no helpers, no menu-bar agents)."""
    try:
        from AppKit import NSWorkspace  # type: ignore

        return [str(a.localizedName()) for a in NSWorkspace.sharedWorkspace().runningApplications()
                if int(a.activationPolicy()) == 0 and a.localizedName()]
    except Exception:  # noqa: BLE001
        return []


def installed_apps(*, now: float | None = None, dirs: list[Path] | None = None, running: object = None) -> list[str]:
    """App names to offer: the app folders (one level of subfolders too), the running apps, and the always-there
    ones. Read again after APPS_TTL_S."""
    t = time.monotonic() if now is None else now
    at = _APPS["at"]
    if dirs is None and running is None and at is not None and t - float(at) < APPS_TTL_S:  # type: ignore[arg-type]
        return list(_APPS["names"])  # type: ignore[arg-type]
    names: set[str] = set(ALWAYS_APPS)
    names.update(p.stem for p in app_bundles(dirs))
    names.update(n for n in (running or running_apps)() if n)  # type: ignore[operator]
    out = sorted(names, key=str.lower)
    if dirs is None and running is None:
        _APPS.update(at=t, names=out)
    return out


installed_apps.cache_clear = lambda: _APPS.update(at=None)  # type: ignore[attr-defined]  (callers of the old cache)


def frontmost_pid() -> int:
    """Live focused application. NSWorkspace.frontmostApplication() goes stale in a process
    without a running main loop; the AX system-wide element is always current."""
    try:
        import ApplicationServices as AS  # type: ignore

        err, app = AS.AXUIElementCopyAttributeValue(AS.AXUIElementCreateSystemWide(), "AXFocusedApplication", None)
        if err == 0 and app is not None:
            err, pid = AS.AXUIElementGetPid(app, None)
            if err == 0:
                return int(pid)
    except Exception:
        pass
    try:
        from AppKit import NSWorkspace  # type: ignore

        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        return int(app.processIdentifier()) if app else 0
    except Exception:
        return 0


def frontmost_app() -> str:
    try:
        from AppKit import NSRunningApplication  # type: ignore

        pid = frontmost_pid()
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid) if pid else None
        return str(app.localizedName()) if app else ""
    except Exception:
        return ""


def app_exists(name: str) -> bool:
    """macOS knows an app by this name (installed anywhere Launch Services looks)."""
    try:
        from AppKit import NSWorkspace  # type: ignore

        return bool(NSWorkspace.sharedWorkspace().fullPathForApplication_(name))
    except Exception:  # noqa: BLE001  (cannot tell: let `open -a` try)
        return True


def open_app(name: str) -> bool:
    """Start (or bring up) an app. False, and nothing is run, when no app by that name is installed."""
    from spacedive.act import app_names

    resolved = app_names.resolve(name)  # "Rechner" opens Calculator (its German name), never another app
    if resolved is None and _tied(name):
        return False  # two apps answer to that name equally well: ask, never guess
    if resolved is None and not app_exists(name):
        return False
    subprocess.Popen(["open", "-a", resolved or name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def _tied(name: str) -> bool:
    try:
        from spacedive.act import app_names

        return bool(app_names.ties(name, app_names._INDEX.apps()))
    except Exception:  # noqa: BLE001
        return False


def _activate(name: str) -> bool:
    """Bring a running app to the front. `open -a`, AppleScript `activate` and NSRunningApplication
    are all deferred by macOS while the user is actively typing or clicking in another app.
    The Carbon SetFrontProcessWithOptions call is honoured immediately (it is what window
    managers use); AXFrontmost is the fallback."""
    try:
        import ctypes

        from AppKit import NSWorkspace  # type: ignore

        from spacedive.act import app_names

        pid = next((int(a.processIdentifier()) for a in NSWorkspace.sharedWorkspace().runningApplications()
                    if app_names.same_app(str(a.localizedName()), name)), None)
        if pid is None:
            return False
        try:
            lib = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")

            class PSN(ctypes.Structure):
                _fields_ = [("hi", ctypes.c_uint32), ("lo", ctypes.c_uint32)]

            psn = PSN()
            if lib.GetProcessForPID(ctypes.c_int(pid), ctypes.byref(psn)) == 0:
                if lib.SetFrontProcessWithOptions(ctypes.byref(psn), ctypes.c_uint32(1)) == 0:  # front window only
                    return True
        except Exception:
            pass
        import ApplicationServices as AS  # type: ignore

        return AS.AXUIElementSetAttributeValue(AS.AXUIElementCreateApplication(pid), "AXFrontmost", True) == 0
    except Exception:
        return False


def bundle_of(name: str) -> str:
    """The bundle id of the app `name` opens ("" when unknown)."""
    try:
        from AppKit import NSBundle, NSWorkspace  # type: ignore

        path = NSWorkspace.sharedWorkspace().fullPathForApplication_(name)
        b = NSBundle.bundleWithPath_(path) if path else None
        return str(b.bundleIdentifier() or "") if b is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def front_bundle() -> str:
    try:
        from AppKit import NSRunningApplication  # type: ignore

        pid = frontmost_pid()
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid) if pid else None
        return str(app.bundleIdentifier() or "") if app is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def is_front(name: str, front: str, front_id: str = "", want_id: str = "") -> bool:
    """Is the app in front (`front`, its bundle `front_id`) the app `name` (bundle `want_id`)? When both bundle ids
    are known they decide: two apps can carry the same visible name, and a renamed .app keeps its id."""
    if front_id and want_id:
        return front_id == want_id
    from spacedive.act import app_names

    return bool(front) and (front.lower() == name.lower() or app_names.same_app(front, name))


def _front_is(name: str, want_id: str) -> bool:
    return is_front(name, frontmost_app(), front_bundle() if want_id else "", want_id)


REOPEN_WAIT_S = 0.5


def _has_window(pid: int) -> bool:
    try:
        from spacedive.see import screen

        return screen.front_window(pid) is not None
    except Exception:  # noqa: BLE001  (cannot tell: count it as there)
        return True


def _unminimize(pid: int) -> bool:
    try:
        import ApplicationServices as AS  # type: ignore

        app_el = AS.AXUIElementCreateApplication(int(pid))
        err, wins = AS.AXUIElementCopyAttributeValue(app_el, "AXWindows", None)
        for w in (list(wins) if err == 0 and wins is not None else []):
            e, mini = AS.AXUIElementCopyAttributeValue(w, "AXMinimized", None)
            if e == 0 and bool(mini):
                return AS.AXUIElementSetAttributeValue(w, "AXMinimized", False) == 0
    except Exception:  # noqa: BLE001
        pass
    return False


def bring_back_window(name: str, pid: int, *, has_window: object = None, reopen: object = None,
                      unminimize: object = None, sleep: object = time.sleep) -> bool:
    """The app is in front but shows no window (all minimized, or none open): reopen it the way a Dock click does
    (unhides, un-minimizes, makes a window); still none after REOPEN_WAIT_S: un-minimize the first one directly.
    True when a window is there in the end. Never starts a second copy."""
    has = has_window or _has_window
    if not pid or has(pid):  # type: ignore[operator]
        return True
    (reopen or open_app)(name)  # type: ignore[operator]
    sleep(REOPEN_WAIT_S)  # type: ignore[operator]
    if has(pid):  # type: ignore[operator]
        return True
    (unminimize or _unminimize)(pid)  # type: ignore[operator]
    sleep(0.2)  # type: ignore[operator]
    return bool(has(pid))  # type: ignore[operator]


def focus_app(name: str, timeout: float = 2.0) -> bool:
    """Open/activate an app and wait until it is frontmost (so keystrokes land in it)."""
    from spacedive.act import app_names

    name = app_names.resolve(name) or name
    want_id = bundle_of(name)
    if _front_is(name, want_id):
        bring_back_window(name, frontmost_pid())  # in front with every window minimized: bring one back
        return True
    if not open_app(name):
        return False  # no app by that name: nothing will come to the front
    t0 = time.time()
    last_ax = 0.0
    while time.time() - t0 < timeout:
        if _front_is(name, want_id):  # "Rechner" in front is Calculator; same name, other bundle is not
            time.sleep(0.15)  # let the window take key focus
            return True
        if time.time() - last_ax > 0.25:
            _activate(name)
            last_ax = time.time()
        time.sleep(0.05)
    return False


BROWSERS = ("Safari", "Google Chrome", "Arc", "Firefox", "Brave Browser", "Microsoft Edge", "Dia", "Orion", "Vivaldi", "Opera")


def browser_for_links() -> str | None:
    """Where a spoken "go to …" opens: SPACEDIVE_BROWSER, else the browser in front, else the system default when it
    is a real browser, else Safari. (A terminal or editor set as the default would open pages where you are not
    signed in, and sites then ask for a passkey.)"""
    pick = os.environ.get("SPACEDIVE_BROWSER", "").strip()
    if pick:
        return pick
    try:
        front = frontmost_app()
    except Exception:  # noqa: BLE001
        front = ""
    if front in BROWSERS:
        return front
    try:
        from AppKit import NSWorkspace
        from Foundation import NSURL

        app = NSWorkspace.sharedWorkspace().URLForApplicationToOpenURL_(NSURL.URLWithString_("https://example.com"))
        name = app.lastPathComponent().removesuffix(".app") if app else ""
        if name in BROWSERS:
            return name  # named explicitly: a terminal that catches plain `open` URLs (cmux) cannot take the page
    except Exception:  # noqa: BLE001
        pass
    return "Safari"


def open_url(url: str) -> bool:
    """Open a web page in the person's browser. An address that downloads or opens an installer or a script
    (spacedive/broker.opens_program: ".dmg", ".pkg", ".command" …) asks first; a no opens nothing (False)."""
    from spacedive import broker

    if broker.opens_program(url) and not broker.get().check("open_url", f"Open {url[:100]}", detail=url):
        return False
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    app = browser_for_links()
    cmd = ["/usr/bin/open", "-a", app, url] if app else ["/usr/bin/open", url]
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


# ---------------------------------------------------------------- sites / search

# A site's own search page: "go to LinkedIn and search for X" opens the results in one step, no clicking around.
SITE_SEARCH: dict[str, str] = {
    "linkedin": "https://www.linkedin.com/search/results/all/?keywords={q}",
    "youtube": "https://www.youtube.com/results?search_query={q}",
    "google": "https://www.google.com/search?q={q}",
    "github": "https://github.com/search?q={q}",
    "twitter_x": "https://x.com/search?q={q}",
    "reddit": "https://www.reddit.com/search/?q={q}",
    "amazon": "https://www.amazon.com/s?k={q}",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search={q}",
    "google_maps": "https://www.google.com/maps/search/{q}",
    "spotify_web": "https://open.spotify.com/search/{q}",
    "netflix": "https://www.netflix.com/search?q={q}",
    "hacker_news": "https://hn.algolia.com/?q={q}",
    "twitch": "https://www.twitch.tv/search?term={q}",
    "facebook": "https://www.facebook.com/search/top/?q={q}",
    "facebook_marketplace": "https://www.facebook.com/marketplace/search/?query={q}",
    "instagram": "https://www.instagram.com/explore/search/keyword/?q={q}",
    "google_drive": "https://drive.google.com/drive/search?q={q}",
    "gmail": "https://mail.google.com/mail/u/0/#search/{q}",
}


def site_search_url(site: str, query: str) -> str | None:
    from urllib.parse import quote

    tpl = SITE_SEARCH.get(site)
    return tpl.format(q=quote(query.strip())) if tpl and query.strip() else None


SITES: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "google_calendar": "https://calendar.google.com",
    "google_drive": "https://drive.google.com",
    "google_docs": "https://docs.google.com",
    "google_maps": "https://maps.google.com",
    "github": "https://github.com",
    "twitter_x": "https://x.com",
    "reddit": "https://www.reddit.com",
    "amazon": "https://www.amazon.com",
    "netflix": "https://www.netflix.com",
    "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai",
    "notion": "https://www.notion.so",
    "spotify_web": "https://open.spotify.com",
    "linkedin": "https://www.linkedin.com",
    "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com",
    "facebook_marketplace": "https://www.facebook.com/marketplace",
    "wikipedia": "https://en.wikipedia.org",
    "hacker_news": "https://news.ycombinator.com",
    "twitch": "https://www.twitch.tv",
    "figma": "https://www.figma.com",
    "typesafe_console": "https://console.typesafe.ai",
}

SEARCH_ENGINES: dict[str, str] = {
    "google": "https://www.google.com/search?q={q}",
    "youtube": "https://www.youtube.com/results?search_query={q}",
    "amazon": "https://www.amazon.com/s?k={q}",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search={q}",
    "github": "https://github.com/search?q={q}",
    "google_maps": "https://www.google.com/maps/search/{q}",
    "twitter_x": "https://x.com/search?q={q}",
    "reddit": "https://www.reddit.com/search/?q={q}",
    "spotify": "https://open.spotify.com/search/{q}",
    "perplexity": "https://www.perplexity.ai/search?q={q}",
}


def web_search(engine: str, query: str) -> None:
    tpl = SEARCH_ENGINES.get(engine, SEARCH_ENGINES["google"])
    open_url(tpl.format(q=quote_plus(query)))


# ---------------------------------------------------------------- keyboard

def _osascript(script: str, target_pid: int | None = None) -> str:
    if "keystroke" in script or "key code" in script:  # System Events input has no tag: not the person's (takeover)
        from spacedive import control
        from spacedive.act import synth

        if synth.stop_requested():  # the same last-moment stop check as every event through synth.post
            raise synth.Stopped("stopped before these keys went out")
        from spacedive.act import typing

        typing.guard_secure_input(target_pid, front=frontmost_pid)  # never into another app's password prompt
        control.expect_own_input(1.5 + 0.02 * len(script))
    out = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip())
    return out.stdout.strip()


# ---------------------------------------------------------------- keys go only to the app they are meant for

_KEY_TARGET: "contextvars.ContextVar[int | None]" = contextvars.ContextVar("spacedive_key_target", default=None)


@contextlib.contextmanager
def keys_for(pid: int | None):
    """Every key sent inside this block (press, press_keys, type_text) is meant for app `pid`: it goes out only
    while that app holds the keyboard (macOS hands keys to the focused app, whatever was decided)."""
    token = _KEY_TARGET.set(int(pid) if pid else None)
    try:
        yield
    finally:
        _KEY_TARGET.reset(token)


def key_target() -> int | None:
    return _KEY_TARGET.get()


def keys_reach(pid: int | None, front: Any = None, what: str = "Keys") -> None:
    """Raise NotInFront (held keys released first) unless app `pid` holds the keyboard, after the same short grace
    typing gets. No pid, our own process, or a front app that cannot be read: nothing to check."""
    if not pid or pid == os.getpid():
        return
    from spacedive.act import typing as typing_mod

    read = front or frontmost_pid
    first = read()
    if not first or first == pid or typing_mod.front_within(pid, front=read):
        return
    from spacedive.act import synth

    synth.release_held()
    raise typing_mod.not_in_front(pid, what=what)


def type_text(text: str, pid: int | None = None, front: Any = None) -> None:
    keys_reach(pid or key_target(), front, what="Typing")
    # System Events keystroke handles Unicode; escape for AppleScript string literal.
    esc = text.replace("\\", "\\\\").replace('"', '\\"')
    _osascript(f'tell application "System Events" to keystroke "{esc}"')


# name -> (key or key code, modifiers)
# Use "code:NN" for key codes, otherwise a literal character.
SHORTCUTS: dict[str, tuple[str, list[str]]] = {
    "enter": ("code:36", []),
    "escape": ("code:53", []),
    "tab": ("code:48", []),
    "space": ("code:49", []),
    "backspace": ("code:51", []),
    "delete_forward": ("code:117", []),
    "arrow_up": ("code:126", []),
    "arrow_down": ("code:125", []),
    "arrow_left": ("code:123", []),
    "arrow_right": ("code:124", []),
    "copy": ("c", ["command"]),
    "paste": ("v", ["command"]),
    "cut": ("x", ["command"]),
    "undo": ("z", ["command"]),
    "redo": ("z", ["command", "shift"]),
    "select_all": ("a", ["command"]),
    "save": ("s", ["command"]),
    "find": ("f", ["command"]),
    "new": ("n", ["command"]),
    "new_tab": ("t", ["command"]),
    "close_tab_or_window": ("w", ["command"]),
    "reopen_closed_tab": ("t", ["command", "shift"]),
    "quit_app": ("q", ["command"]),
    "minimize_window": ("m", ["command"]),
    "hide_app": ("h", ["command"]),
    "fullscreen": ("f", ["command", "control"]),
    "next_tab": ("code:48", ["control"]),
    "previous_tab": ("code:48", ["control", "shift"]),
    "browser_back": ("[", ["command"]),
    "browser_forward": ("]", ["command"]),
    "reload": ("r", ["command"]),
    "address_bar": ("l", ["command"]),
    "spotlight": ("code:49", ["command"]),
    "switch_app": ("code:48", ["command"]),
    "next_window": ("`", ["command"]),
    "select_line_start": ("code:123", ["command", "shift"]),
    "select_line_end": ("code:124", ["command", "shift"]),
    "delete_word": ("code:51", ["option"]),
    "delete_line": ("code:51", ["command"]),
    "zoom_in": ("=", ["command"]),
    "zoom_out": ("-", ["command"]),
    "bold": ("b", ["command"]),
    "italic": ("i", ["command"]),
    "send_message": ("code:36", ["command"]),
    "screenshot_region": ("4", ["command", "shift"]),
    "emoji_picker": ("code:49", ["command", "control"]),
    "lock_screen": ("q", ["command", "control"]),
    "show_desktop": ("code:103", []),
    "help_search": ("/", ["command", "shift"]),
    "open_file": ("o", ["command"]),
    "settings": (",", ["command"]),
}


def press(shortcut: str, times: int = 1, pid: int | None = None, front: Any = None) -> None:
    if shortcut.startswith("chord:"):  # a key combination named in the request (spacedive/act/pointer.chords)
        from spacedive.act.pointer import chord_spec

        key, mods = chord_spec(shortcut)
    else:
        key, mods = SHORTCUTS[shortcut]
    press_keys(key, mods, times, pid=pid, front=front)


PRESS_BATCH = 5  # repeats per System Events call


def press_keys(key: str, mods: list[str] | tuple[str, ...], times: int = 1, pid: int | None = None,
               front: Any = None) -> None:
    """One key (a character or "code:NN") with modifiers, e.g. a menu item's own shortcut or one the user named.
    `pid` (or the `keys_for` block around the call): the app the keys are meant for; before each batch it must hold
    the keyboard, else NotInFront and nothing more goes out."""
    target = pid or key_target()
    using = ""
    if mods:
        using = " using {" + ", ".join(f"{m} down" for m in mods) + "}"
    if key.startswith("code:"):
        cmd = f"key code {key[5:]}{using}"
    else:
        safe = key.replace("\\", "\\\\").replace('"', '\\"')
        cmd = f'keystroke "{safe}"{using}'
    from spacedive.act import synth

    left = max(1, times)
    while left > 0:
        # Small batches, a stop check before each: Stop lands between repeats, not after all forty.
        n = min(PRESS_BATCH, left)
        if synth.stop_requested():
            raise synth.Stopped("stopped before these keys went out")
        keys_reach(target, front)
        if key == "code:53" and not mods:  # Escape sent by System Events: not the user's Esc-Esc quit (spacedive/control)
            from spacedive import control

            control.autodo_pressed_esc(n)  # credit only for Escapes that really go out (after the stop check)
        body = "\n".join([cmd] * n)
        _osascript(f'tell application "System Events"\n{body}\nend tell')
        left -= n


# ---------------------------------------------------------------- scroll

def scroll(direction: str, amount: str = "page") -> None:
    """direction: up|down|top|bottom ; amount: little|page|a_lot."""
    if direction in ("top", "bottom"):
        # Command-Up / Command-Down only: an arrow press first would move the selection (in Finder, ⌘↓ then opens it).
        _osascript(
            'tell application "System Events" to key code %d using {command down}'
            % (126 if direction == "top" else 125)
        )
        return
    lines = {"little": 5, "page": 15, "a_lot": 40}.get(amount, 15)
    sign = 1 if direction == "up" else -1
    from spacedive.act import synth

    try:
        import Quartz  # type: ignore

        for _ in range(lines):
            ev = Quartz.CGEventCreateScrollWheelEvent(synth.source(Quartz), Quartz.kCGScrollEventUnitLine, 1, sign * 3)
            synth_post(synth.set_flags(ev, 0, Quartz), Q=Quartz)  # a held Control would zoom the screen instead
            time.sleep(0.004)
    except synth.Stopped:
        raise  # a stop is a stop: never "scroll" on with arrow keys
    except Exception:
        press("arrow_up" if direction == "up" else "arrow_down", times=lines)


# ---------------------------------------------------------------- volume / media

def get_volume() -> int:
    return int(_osascript("output volume of (get volume settings)"))


def set_volume(level: int) -> None:
    level = max(0, min(100, level))
    _osascript(f"set volume output volume {level}")


def volume(op: str) -> str:
    if op == "mute":
        _osascript("set volume with output muted")
        return "Muted."
    if op == "unmute":
        _osascript("set volume without output muted")
        return "Unmuted."
    cur = get_volume()
    if op == "up":
        set_volume(cur + 15)
        return "Louder."
    if op == "down":
        set_volume(cur - 15)
        return "Quieter."
    if op == "max":
        set_volume(100)
        return "Max volume."
    if op == "half":
        set_volume(50)
        return "Half volume."
    return ""


_NX_KEYS = {"play_pause": 16, "next": 17, "previous": 18}


def media(op: str) -> None:
    """Post a HID media key event (works for Music, Spotify, YouTube in browsers)."""
    from AppKit import NSEvent  # type: ignore
    import Quartz  # type: ignore

    key = _NX_KEYS[op]
    for down in (True, False):
        flags = 0xA00 if down else 0xB00
        data1 = (key << 16) | ((0xA if down else 0xB) << 8)
        ev = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
            14, (0, 0), flags, 0, 0, None, 8, data1, -1
        )
        synth_post(ev.CGEvent(), Q=Quartz)


# ---------------------------------------------------------------- misc

FOLDERS = {
    "home": Path.home(),
    "desktop": Path.home() / "Desktop",
    "downloads": Path.home() / "Downloads",
    "documents": Path.home() / "Documents",
    "pictures": Path.home() / "Pictures",
    "movies": Path.home() / "Movies",
    "applications": Path("/Applications"),
    "trash": Path.home() / ".Trash",
}


def open_folder(name: str) -> None:
    subprocess.Popen(["open", str(FOLDERS.get(name, Path.home()))])


def screenshot() -> Path:
    out = Path.home() / "Desktop" / f"Screenshot {time.strftime('%Y-%m-%d %H.%M.%S')}.png"
    subprocess.run(["screencapture", "-x", str(out)])
    return out


def system(op: str) -> str:
    if op == "lock":
        press("lock_screen")
        return "Locking."
    if op == "sleep_display":
        subprocess.Popen(["pmset", "displaysleepnow"])
        return "Sleeping the display."
    if op == "show_desktop":
        press("show_desktop")
        return "Showing desktop."
    if op == "toggle_dark_mode":
        _osascript('tell application "System Events" to tell appearance preferences to set dark mode to not dark mode')
        return "Toggled dark mode."
    if op == "empty_trash":
        _osascript('tell application "Finder" to empty trash')
        return "Emptied the trash."
    return ""


def accessibility_ok() -> bool:
    try:
        _osascript('tell application "System Events" to get name of first process')
        return True
    except Exception:
        return False
