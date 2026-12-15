"""Where the pointer was when you stopped talking: "click this", "close that", "here" mean the element under it.

The talk key going up (spacedive/main.py on_release) calls `remember()`: the pointer position and the AX element under it
(role and name, read once, never a click). `note(goal)` turns that into one line for the task when the sentence
points ("this", "that", "here", "dies", "das hier", "hier", "ça", "questo"). A circled region (buddy circle-select)
wins over the pointer; a note older than MAX_AGE_S is not used.
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any, Callable

MAX_AGE_S = 30.0
DEICTIC = re.compile(r"\b(this|that|here|there|it|these|those|dies(?:e[nrms]?)?|das\s+hier|hier|da|ça|ceci|ici|questo|qui|esto|aquí)\b", re.I)

_LOCK = threading.Lock()
_LAST: dict[str, Any] = {}


def _pointer() -> tuple[float, float]:
    import Quartz  # type: ignore

    p = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
    return (float(p.x), float(p.y))


def _element_at(x: float, y: float) -> dict[str, str]:
    """Role and name of the AX element under (x, y). Read only. {} when unknown."""
    try:
        import ApplicationServices as AS  # type: ignore

        system = AS.AXUIElementCreateSystemWide()
        err, el = AS.AXUIElementCopyElementAtPosition(system, x, y, None)
        if err != 0 or el is None:
            return {}
        out = {}
        for key, attr in (("role", "AXRole"), ("title", "AXTitle"), ("desc", "AXDescription"), ("value", "AXValue")):
            e, v = AS.AXUIElementCopyAttributeValue(el, attr, None)
            if e == 0 and isinstance(v, str) and v.strip():
                out[key] = v.strip()[:80]
        return out
    except Exception:  # noqa: BLE001
        return {}


def remember(read: Callable[[], tuple[float, float]] = _pointer,
             element: Callable[[float, float], dict[str, str]] = _element_at, now: float | None = None) -> dict | None:
    try:
        x, y = read()
    except Exception:  # noqa: BLE001  (no display: nothing to remember)
        return None
    el = element(x, y)
    with _LOCK:
        _LAST.clear()
        _LAST.update(x=x, y=y, element=el, t=time.monotonic() if now is None else now)
        return dict(_LAST)


def last(max_age_s: float = MAX_AGE_S, now: float | None = None) -> dict | None:
    with _LOCK:
        if not _LAST:
            return None
        if (time.monotonic() if now is None else now) - _LAST["t"] > max_age_s:
            return None
        return dict(_LAST)


def note(goal: str, now: float | None = None) -> str:
    """One line for the task, or "" when the sentence does not point or nothing recent was remembered."""
    if not DEICTIC.search(goal or ""):
        return ""
    at = last(now=now)
    if not at:
        return ""
    el = at.get("element") or {}
    name = el.get("title") or el.get("desc") or el.get("value") or ""
    what = f' It is {el.get("role", "an element")}{f" named “{name}”" if name else ""}.' if el else ""
    return (f"When the user finished speaking, their pointer was at x={int(at['x'])}, y={int(at['y'])} (screen points, "
            f"top-left origin). \"This\", \"that\" or \"here\" means the element under the pointer.{what}")


def reset() -> None:
    with _LOCK:
        _LAST.clear()
