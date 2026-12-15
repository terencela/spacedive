"""Pointer: the buddy flies to a control and shows a caption. It never clicks.

Uses the buddy cursor (bin/spacedive-buddy, see pointer/buddy.py); falls back to a small AppKit pointer.

Targets come from the Accessibility snapshot (`see/desktop.py`), so no screenshot or vision
model is needed: `[POINT:e12:Teilen]` points at snapshot element e12. The coordinate form
`[POINT:x,y:label]` (screen coordinates, top-left origin) also works; `:screenN` is ignored.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

TAG = re.compile(r"\[POINT:(?P<target>[^:\]]+?)(?::(?P<label>[^\]]*?))?(?::screen\d+)?\]")
_XY = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")


@dataclass(frozen=True)
class Point:
    target: str
    label: str = ""


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    w: float
    h: float

    @property
    def center(self) -> tuple[float, float]:
        return self.x + self.w / 2, self.y + self.h / 2


def parse(text: str) -> tuple[list[Point], str]:
    """Return the POINT tags and the text with the tags removed (what gets spoken)."""
    points = [Point(m.group("target").strip(), (m.group("label") or "").strip()) for m in TAG.finditer(text or "")]
    clean = re.sub(r"\s{2,}", " ", TAG.sub("", text or "")).strip()
    return points, clean


def resolve(point: Point, screen: dict[str, Any] | None) -> Rect | None:
    """Element id (e12) → its frame in the snapshot; 'x,y' → a 1×1 rect at that spot."""
    m = _XY.match(point.target)
    if m:
        return Rect(float(m.group(1)), float(m.group(2)), 1.0, 1.0)
    for a in (screen or {}).get("actions", []):
        if a.get("id") == point.target and a.get("rect"):
            r = a["rect"]
            return Rect(float(r["x"]), float(r["y"]), float(r["w"]), float(r["h"]))
    return None


def label_for(point: Point, screen: dict[str, Any] | None) -> str:
    if point.label:
        return point.label
    for a in (screen or {}).get("actions", []):
        if a.get("id") == point.target:
            return str(a.get("label") or "")
    return ""


def to_cocoa(rect: Rect, primary_height: float) -> Rect:
    """AX/CG frames use a top-left origin; AppKit windows use bottom-left on the primary screen."""
    return Rect(rect.x, primary_height - (rect.y + rect.h), rect.w, rect.h)


_VIEW = None


def show(rect: Rect, label: str, *, hold_s: float = 2.6) -> bool:
    """Glide the buddy to `rect` and show `label`. Returns False when no display is available."""
    global _VIEW
    from spacedive.pointer import buddy

    b = buddy.get()
    if b.available and b.point(*rect.center, label=label):
        print(f"  ↗ buddy points {label!r} at ({rect.center[0]:.0f}, {rect.center[1]:.0f})")
        import time

        time.sleep(hold_s + 1.2)  # let the arc flight and the bubble play before anything else moves
        return True
    try:
        from spacedive.pointer._appkit import PointerView
    except Exception as e:  # noqa: BLE001  (no AppKit: headless, CI, Windows)
        print(f"  ↗ point {label!r} at {rect.center} ({e.__class__.__name__})")
        return False
    if _VIEW is None:
        _VIEW = PointerView()
    _VIEW.point(rect, label, hold_s=hold_s)
    print(f"  ↗ point {label!r} at ({rect.center[0]:.0f}, {rect.center[1]:.0f})")
    return True
