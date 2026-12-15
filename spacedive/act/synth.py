"""Every input event Spacedive makes itself goes out through here.

1. Tagged: kCGEventSourceUserData = TAG on each event, so the takeover tap (spacedive/control.py) tells our clicks, moves and
   keys apart from the person's. Only the person's input stops a task.
2. Held state: a mouse button or key that went down and did not come up yet is remembered, and `release_held()` sends
   the missing up events. control.py calls it on stop, quit, atexit and SIGTERM/SIGINT/SIGHUP, so a crash mid-drag
   never leaves the mouse button or a modifier pressed.

`post(ev, pid=0, Q=None)`: pid posts to one app (background mode); Q is the Quartz module (tests pass fakes).
"""
from __future__ import annotations

import threading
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


def note(kind: int, code: int = 0, at: tuple[float, float] = (0.0, 0.0)) -> None:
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
        elif kind == KEY_UP:
            _HELD_KEYS.discard(int(code))


def _track(ev: Any, Q: Any) -> None:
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
    note(kind, code, at)


def post(ev: Any, pid: int = 0, Q: Any = None) -> None:
    Q = _quartz(Q)
    tag(ev, Q)
    _track(ev, Q)
    if pid:
        Q.CGEventPostToPid(int(pid), ev)
    else:
        Q.CGEventPost(Q.kCGHIDEventTap, ev)


def held() -> dict:
    with _LOCK:
        return {"buttons": dict(_HELD_BUTTONS), "keys": sorted(_HELD_KEYS)}


def release_held(Q: Any = None) -> list[str]:
    """Mouse buttons up first, then keys up (modifiers last of all). Returns what was released. Never raises."""
    with _LOCK:
        buttons, keys = dict(_HELD_BUTTONS), sorted(_HELD_KEYS)
        _HELD_BUTTONS.clear()
        _HELD_KEYS.clear()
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
            Q.CGEventPost(Q.kCGHIDEventTap, ev)
            done.append(f"key{code}")
        except Exception:  # noqa: BLE001
            pass
    return done


def reset() -> None:
    with _LOCK:
        _HELD_BUTTONS.clear()
        _HELD_KEYS.clear()
