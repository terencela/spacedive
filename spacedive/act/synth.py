"""Every input event Spacedive makes itself goes out through here.

1. Tagged: kCGEventSourceUserData = TAG on each event, so the takeover tap (spacedive/control.py) tells our clicks, moves and
   keys apart from the person's. Only the person's input stops a task.
2. Held state: a mouse button or key that went down and did not come up yet is remembered, and `release_held()` sends
   the missing up events. control.py calls it on stop, quit, atexit and SIGTERM/SIGINT/SIGHUP, so a crash mid-drag
   never leaves the mouse button or a modifier pressed.

3. Stop comes first: right before each event goes out, `post` asks spacedive/control.py whether the task was stopped (Esc,
   the talk key, Stop in the menu bar, a newer command). If so the event is not sent and `Stopped` is raised, so a
   stop lands between two characters of a typed word or two events of one click, not only between steps. Only the
   up event of something we hold still goes out, so a stop never leaves a key or button pressed.

5. Our own panels step aside: right before a mouse button goes down at the HID tap, the buddy is told
   ({"cmd":"input","on":true}) so its pill and notch bar let clicks through, and after the button comes up it is told
   "off". A click on a control under them then reaches the app, not our panel. Best-effort: never raises, never
   starts a buddy; the buddy drops "on" by itself after 0.5 s.

`post(ev, pid=0, Q=None, always=False)`: pid posts to one app (background mode); Q is the Quartz module (tests pass
fakes); `always` is for input the person asked for after a stop (the panel's Undo), and for cleanup that must finish.

4. Clean events: `key_event` / `mouse_event` build every event from one shared source whose local-events suppression is
   0 (our first event right after the person lets go of the talk key is not swallowed) and set the modifier flags
   explicitly, 0 unless a shortcut asks for some, so a still-held Control or Command never turns typed text into
   commands.
"""
from __future__ import annotations

import threading
import time
from typing import Any

TAG = 0x53504456  # "SPDV"
USER_DATA_FIELD = 42  # kCGEventSourceUserData
KEYCODE_FIELD = 9  # kCGKeyboardEventKeycode

# CGEventType numbers (stable since 10.4)
LEFT_DOWN, LEFT_UP, RIGHT_DOWN, RIGHT_UP = 1, 2, 3, 4
KEY_DOWN, KEY_UP = 10, 11
OTHER_DOWN, OTHER_UP = 25, 26
_DOWN_UP = {LEFT_DOWN: ("button", 0), LEFT_UP: ("button", 0), RIGHT_DOWN: ("button", 1), RIGHT_UP: ("button", 1),
            OTHER_DOWN: ("button", 2), OTHER_UP: ("button", 2)}

_LOCK = threading.Lock()
_HELD_BUTTONS: dict[int, tuple[float, float]] = {}  # button -> where it went down
_HELD_KEYS: set[int] = set()
_KEY_PID: dict[int, int] = {}  # held key -> the app it went to (0 = the HID tap)
_SOURCE: dict[str, Any] = {}


def _quartz(Q: Any = None) -> Any:
    if Q is not None:
        return Q
    import Quartz  # type: ignore

    return Quartz


def tag(ev: Any, Q: Any = None) -> Any:
    Q = _quartz(Q)
    try:
        Q.CGEventSetIntegerValueField(ev, getattr(Q, "kCGEventSourceUserData", USER_DATA_FIELD), TAG)
    except Exception:  # noqa: BLE001  (a fake or an odd event: still post it)
        pass
    return ev


def is_ours(user_data: int) -> bool:
    return int(user_data) == TAG


def source(Q: Any = None) -> Any:
    """The one event source for our events (None when Quartz has none: a fake, or an odd system).
    Local-events suppression 0: macOS otherwise drops synthetic input for a moment after real input."""
    import types as _types

    Q = _quartz(Q)
    real = isinstance(Q, _types.ModuleType)
    if real and "src" in _SOURCE:
        return _SOURCE["src"]
    src = None
    try:
        create = getattr(Q, "CGEventSourceCreate", None)
        if create is not None:
            src = create(getattr(Q, "kCGEventSourceStateHIDSystemState", 1))
            quiet = getattr(Q, "CGEventSourceSetLocalEventsSuppressionInterval", None)
            if src is not None and quiet is not None:
                quiet(src, 0.0)
    except Exception:  # noqa: BLE001
        src = None
    if real:
        _SOURCE["src"] = src
    return src


def set_flags(ev: Any, flags: int, Q: Any = None) -> Any:
    """Exactly these modifiers on the event (0 = none), whatever the person holds right now."""
    Q = _quartz(Q)
    try:
        Q.CGEventSetFlags(ev, int(flags))
    except Exception:  # noqa: BLE001
        pass
    return ev


def key_event(code: int, down: bool, flags: int = 0, Q: Any = None) -> Any:
    Q = _quartz(Q)
    return set_flags(Q.CGEventCreateKeyboardEvent(source(Q), int(code), bool(down)), flags, Q)


def mouse_event(kind: Any, at: tuple[float, float], button: Any, flags: int = 0, Q: Any = None) -> Any:
    Q = _quartz(Q)
    return set_flags(Q.CGEventCreateMouseEvent(source(Q), kind, at, button), flags, Q)


def note(kind: int, code: int = 0, at: tuple[float, float] = (0.0, 0.0), pid: int = 0) -> None:
    """Record one posted event's effect on what is held (also used by sinks that do not post through here)."""
    with _LOCK:
        if kind in _DOWN_UP:
            btn = _DOWN_UP[kind][1]
            if kind in (LEFT_DOWN, RIGHT_DOWN, OTHER_DOWN):
                _HELD_BUTTONS[btn] = at
            else:
                _HELD_BUTTONS.pop(btn, None)
        elif kind == KEY_DOWN:
            _HELD_KEYS.add(int(code))
            _KEY_PID[int(code)] = int(pid or 0)
        elif kind == KEY_UP:
            _HELD_KEYS.discard(int(code))
            _KEY_PID.pop(int(code), None)


def _track(ev: Any, Q: Any, pid: int = 0) -> None:
    try:
        kind = int(Q.CGEventGetType(ev))
    except Exception:  # noqa: BLE001
        return
    code, at = 0, (0.0, 0.0)
    try:
        if kind in (KEY_DOWN, KEY_UP):
            code = int(Q.CGEventGetIntegerValueField(ev, getattr(Q, "kCGKeyboardEventKeycode", KEYCODE_FIELD)))
        elif kind in _DOWN_UP:
            p = Q.CGEventGetLocation(ev)
            at = (float(p.x), float(p.y))
    except Exception:  # noqa: BLE001
        pass
    note(kind, code, at, pid)


class Stopped(Exception):
    """The task was stopped: this input event was not sent (and none after it will be)."""


UPS = frozenset({LEFT_UP, RIGHT_UP, OTHER_UP, KEY_UP})
FLAGS_CHANGED = 12  # kCGEventFlagsChanged: a modifier going down or up


def releases_held(ev: Any, Q: Any) -> bool:
    """True when `ev` lets go of a button or key we hold (it must go out even after a stop)."""
    try:
        kind = int(Q.CGEventGetType(ev))
    except Exception:  # noqa: BLE001
        return False
    if kind not in UPS:
        return False
    with _LOCK:
        if kind == KEY_UP:
            try:
                code = int(Q.CGEventGetIntegerValueField(ev, getattr(Q, "kCGKeyboardEventKeycode", KEYCODE_FIELD)))
            except Exception:  # noqa: BLE001
                return False
            return code in _HELD_KEYS
        return _DOWN_UP[kind][1] in _HELD_BUTTONS


def stop_requested() -> bool:
    try:
        from spacedive import control

        return control.cancelled()
    except Exception:  # noqa: BLE001  (never in the way of input when the check itself breaks)
        return False


MOUSE_DOWNS = frozenset({LEFT_DOWN, RIGHT_DOWN, OTHER_DOWN})
MOUSE_UPS = frozenset({LEFT_UP, RIGHT_UP, OTHER_UP})
INPUT_SETTLE_S = 0.015  # time for the buddy to read "on" before the button goes down


def _tell_buddy(on: bool) -> bool:
    """Tell a running buddy our own click is going out (on) or done (off). Tests replace it."""
    from spacedive.pointer import buddy

    return buddy.synthetic_input(on)


def _input_note(on: bool) -> bool:
    try:
        return bool(_tell_buddy(on))
    except Exception:  # noqa: BLE001  (never in the way of input)
        return False


def _kind(ev: Any, Q: Any) -> int:
    try:
        return int(Q.CGEventGetType(ev))
    except Exception:  # noqa: BLE001
        return -1


def post(ev: Any, pid: int = 0, Q: Any = None, always: bool = False) -> None:
    Q = _quartz(Q)
    if not always and stop_requested() and not releases_held(ev, Q):
        raise Stopped("stopped before this input event went out")
    kind = _kind(ev, Q) if not pid else -1  # only clicks at the screen pointer can land on our panels
    if kind in MOUSE_DOWNS and _input_note(True):
        time.sleep(INPUT_SETTLE_S)
    tag(ev, Q)
    _track(ev, Q, pid)
    try:
        if pid:
            Q.CGEventPostToPid(int(pid), ev)
        else:
            Q.CGEventPost(Q.kCGHIDEventTap, ev)
    finally:
        if kind in MOUSE_UPS:
            _input_note(False)


def held() -> dict:
    with _LOCK:
        return {"buttons": dict(_HELD_BUTTONS), "keys": sorted(_HELD_KEYS)}


def release_held(Q: Any = None) -> list[str]:
    """Mouse buttons up first, then keys up (modifiers last of all). Returns what was released. Never raises."""
    with _LOCK:
        buttons, keys = dict(_HELD_BUTTONS), sorted(_HELD_KEYS)
        where = dict(_KEY_PID)
        _HELD_BUTTONS.clear()
        _HELD_KEYS.clear()
        _KEY_PID.clear()
    if not buttons and not keys:
        return []
    done: list[str] = []
    try:
        Q = _quartz(Q)
    except Exception:  # noqa: BLE001
        return done
    ups = {0: (getattr(Q, "kCGEventLeftMouseUp", LEFT_UP), 0), 1: (getattr(Q, "kCGEventRightMouseUp", RIGHT_UP), 1),
           2: (getattr(Q, "kCGEventOtherMouseUp", OTHER_UP), 2)}
    for btn, at in buttons.items():
        try:
            t, b = ups.get(btn, ups[0])
            ev = Q.CGEventCreateMouseEvent(None, t, at, b)
            tag(ev, Q)
            Q.CGEventPost(Q.kCGHIDEventTap, ev)
            done.append(f"button{btn}")
        except Exception:  # noqa: BLE001
            pass
    modifiers = {54, 55, 56, 57, 58, 59, 60, 61, 62, 63}  # cmd, shift, caps, option, control (both sides), fn
    for code in sorted(keys, key=lambda c: c in modifiers):
        try:
            ev = Q.CGEventCreateKeyboardEvent(None, code, False)
            tag(ev, Q)
            pid = where.get(code, 0)
            if pid:  # it went down in one app (background mode): it comes up there
                Q.CGEventPostToPid(int(pid), ev)
            else:
                Q.CGEventPost(Q.kCGHIDEventTap, ev)
            done.append(f"key{code}")
        except Exception:  # noqa: BLE001
            pass
    return done


def reset() -> None:
    with _LOCK:
        _HELD_BUTTONS.clear()
        _HELD_KEYS.clear()
        _KEY_PID.clear()
