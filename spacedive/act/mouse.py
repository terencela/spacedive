"""The real mouse, visibly: every click, double-click, right-click and drag glides the cursor there and clicks
with real events, like a person (and like Skydive). ``SPACEDIVE_CLICK=mouse`` (default) or ``ax`` (invisible:
AXPress / AXShowMenu, the cursor never moves).

The glide uses the same cosine easing as drag-and-drop (``spacedive.act.drag.ease_in_out``); its pace follows
``SPACEDIVE_MOUSE_SPEED`` (deliberate | balanced | fast, Settings → General). Every point is marked as our own
move (``control.autodo_moved``) so the takeover watch does not stop the task. The cursor stays where it clicked.
"""
from __future__ import annotations
from spacedive.act.synth import post as synth_post  # tagged, held keys/buttons tracked (spacedive/act/synth.py)
from spacedive.act.synth import mouse_event  # explicit modifier flags, one shared source

import math
import os
import time
from typing import Callable, Protocol

# speed → (ms per 100 px, min ms, max ms)
SPEEDS = {"deliberate": (140.0, 260.0, 700.0), "balanced": (80.0, 150.0, 420.0), "fast": (35.0, 60.0, 180.0)}
STEP_S = 0.008  # one move event every 8 ms (~120 Hz)


def mode() -> str:
    """"mouse" in Drive mode, "ax" in Background and Dry run (spacedive/act/run_mode.py): the pointer stays put."""
    from spacedive.act import run_mode

    return "mouse" if run_mode.current() == "drive" else "ax"


def speed() -> str:
    from spacedive import settings

    default = settings.FIELDS["mouse_speed"].default  # the same pace Settings and the overlay arrow show
    v = (os.environ.get("SPACEDIVE_MOUSE_SPEED") or default).strip().lower()
    return v if v in SPEEDS else default


def duration_s(start: tuple[float, float], end: tuple[float, float], pace: str | None = None) -> float:
    per100, lo, hi = SPEEDS[pace or speed()]
    dist = math.hypot(end[0] - start[0], end[1] - start[1])
    return min(hi, max(lo, dist / 100.0 * per100)) / 1000.0 if dist > 1 else 0.0


def glide_path(start: tuple[float, float], end: tuple[float, float], pace: str | None = None) -> list[tuple[float, float]]:
    """Eased points from start to end (the last exactly `end`); none when already there."""
    from spacedive.act.drag import ease_in_out

    d = duration_s(start, end, pace)
    if d <= 0:
        return []
    n = max(6, int(d / STEP_S))
    (x0, y0), (x1, y1) = start, end
    pts = [(x0 + (x1 - x0) * ease_in_out(i / n), y0 + (y1 - y0) * ease_in_out(i / n)) for i in range(1, n + 1)]
    pts[-1] = (float(x1), float(y1))
    return pts


class Sink(Protocol):
    def post(self, kind: str, x: float, y: float, button: str = "left", clicks: int = 1) -> None: ...


class RecordingSink:
    """Test sink: nothing reaches the screen."""

    def __init__(self, at: tuple[float, float] = (0.0, 0.0)) -> None:
        self.events: list[tuple] = []
        self.at = at

    def post(self, kind: str, x: float, y: float, button: str = "left", clicks: int = 1) -> None:
        self.events.append((kind, round(x, 1), round(y, 1), button, clicks))
        self.at = (x, y)

    def location(self) -> tuple[float, float]:
        return self.at


class QuartzSink:
    """Real HID mouse events."""

    def location(self) -> tuple[float, float]:
        import Quartz  # type: ignore

        p = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
        return float(p.x), float(p.y)

    def post(self, kind: str, x: float, y: float, button: str = "left", clicks: int = 1) -> None:
        import Quartz  # type: ignore

        right = button == "right"
        types = {"move": Quartz.kCGEventMouseMoved,
                 "down": Quartz.kCGEventRightMouseDown if right else Quartz.kCGEventLeftMouseDown,
                 "up": Quartz.kCGEventRightMouseUp if right else Quartz.kCGEventLeftMouseUp}
        btn = Quartz.kCGMouseButtonRight if right else Quartz.kCGMouseButtonLeft
        ev = mouse_event(types[kind], (x, y), btn, Q=Quartz)  # no modifier rides along (a held Control = right-click)
        if kind != "move":
            Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, clicks)
        synth_post(ev, Q=Quartz)


def _mark_own(x: float, y: float) -> None:
    try:
        from spacedive import control

        control.autodo_moved(x, y)
    except Exception:  # noqa: BLE001
        pass


def check_point(x: float, y: float) -> None:
    """A point that is not a real number (NaN, infinity, from a broken read) is never posted."""
    try:
        ok = math.isfinite(float(x)) and math.isfinite(float(y))
    except (TypeError, ValueError):
        ok = False
    if not ok:
        try:
            from spacedive.see.desktop import StaleScreen
        except Exception:  # noqa: BLE001  (no desktop module: off macOS, tests)
            raise ValueError("That point is not on the screen. Observe again.") from None
        raise StaleScreen("That point is not on the screen. Observe again.")


def glide(x: float, y: float, *, sink: Sink | None = None, sleep: Callable[[float], None] = time.sleep,
          mark: Callable[[float, float], None] = _mark_own, pace: str | None = None) -> list[tuple[float, float]]:
    """Move the real cursor to (x, y) along an eased path. Returns the points."""
    check_point(x, y)
    sink = sink or QuartzSink()
    start = sink.location()  # type: ignore[attr-defined]
    pts = glide_path(start, (x, y), pace)
    for px, py in pts:
        mark(px, py)
        sink.post("move", px, py)
        sleep(STEP_S)
    if not pts:
        mark(x, y)
        sink.post("move", x, y)
    return pts


def click(x: float, y: float, *, button: str = "left", count: int = 1, sink: Sink | None = None,
          sleep: Callable[[float], None] = time.sleep, mark: Callable[[float, float], None] = _mark_own,
          pace: str | None = None) -> None:
    """Glide there, then a real click (count 2 = double-click, button right = context menu). The cursor stays."""
    sink = sink or QuartzSink()
    glide(x, y, sink=sink, sleep=sleep, mark=mark, pace=pace)
    sleep(0.03)
    for c in range(1, max(1, count) + 1):
        mark(x, y)
        sink.post("down", x, y, button, c)
        sleep(0.012)
        sink.post("up", x, y, button, c)
        if c < count:
            sleep(0.06)
