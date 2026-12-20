"""One line per spoken turn: where the time went from key up to the first sound.

    ⏱ turn 1840 ms: heard 295 · intent 222 · decided 410 · first sound 913

Each figure is the time since the previous mark (the first since key up). Marks that did not happen are left out.
"""
from __future__ import annotations

import threading
import time

_LOCK = threading.Lock()
_T: dict[str, float] = {}
_ORDER: list[str] = []


def key_up(at: float | None = None) -> None:
    with _LOCK:
        _T.clear()
        _ORDER.clear()
        _T["key_up"] = time.monotonic() if at is None else at


def mark(name: str, at: float | None = None) -> None:
    with _LOCK:
        if "key_up" not in _T or name in _T:
            return
        _T[name] = time.monotonic() if at is None else at
        _ORDER.append(name)


def line() -> str:
    with _LOCK:
        if "key_up" not in _T or not _ORDER:
            return ""
        prev, parts = _T["key_up"], []
        for n in _ORDER:
            parts.append(f"{n.replace('_', ' ')} {round((_T[n] - prev) * 1000)}")
            prev = _T[n]
        return f"⏱ turn {round((prev - _T['key_up']) * 1000)} ms: " + " · ".join(parts)


def first_sound(at: float | None = None) -> str:
    """The reply started sounding: log the turn's line once."""
    with _LOCK:
        done = "key_up" not in _T or "first_sound" in _T
    if done:
        return ""
    mark("first_sound", at)
    s = line()
    if s:
        print(f"  {s}", flush=True)
    with _LOCK:
        _T.pop("key_up", None)  # one line per turn
    return s
