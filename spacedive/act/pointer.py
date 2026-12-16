"""Pointer gestures beyond a plain click: double-click, right-click, hover, click on a non-control, select text,
set a slider, and key chords named in the request ("press command K").

Measured on a real screen (mouse gym, 15 Dec): the AX click loop could only AXPress controls, so a double-click,
a context menu, a hover menu, a clickable <div>, a range slider, a word selection and "command K" all failed.
OpenAI's computer-use agents have these as primitive actions (click button=left/right, double_click, move, drag,
keypress). Here they are offered to Spacedive only when the request asks for them (code reads the goal), so the usual
decision stays as small as before.

* ``wanted(goal)``        → the pointer operations to offer for this goal.
* ``chords(goal)``        → key chords named in the goal, as extra PRESS_KEY targets ("chord:cmd+k").
* ``select_target(goal)`` → the text to select ("select the word elephant").
* ``slider_value(goal)``  → the number to set a slider to ("set the volume slider to 70").
* ``click / hover``       real CGEvents at a point (marked as Spacedive's own moves, so the takeover watch ignores
                          them); tests pass a recording sink.
"""
from __future__ import annotations
from spacedive.act.synth import post as synth_post  # tagged, held keys/buttons tracked (spacedive/act/synth.py)
from spacedive.act.synth import mouse_event  # explicit modifier flags, one shared source

import re
import time
from typing import Any, Callable

DOUBLE = "DOUBLE_CLICK"
RIGHT = "RIGHT_CLICK"
HOVER = "HOVER"
CLICK_AT = "CLICK_AT"
ADD = "ADD_TO_SELECTION"
SELECT = "SELECT_TEXT"
SET_SLIDER = "SET_SLIDER"
OPS = (DOUBLE, RIGHT, HOVER, CLICK_AT, ADD)

LABELS = {
    DOUBLE: "Double-click a visible item (open it, edit a table cell, select a word).",
    RIGHT: "Right-click (secondary click) a visible item to open its context menu.",
    HOVER: "Move the pointer over a visible item without clicking, so a hover menu, submenu or tooltip opens.",
    ADD: "Command-click a visible item to add it to the selection, keeping what is already selected (select several items).",
    CLICK_AT: ("Click a visible item that is not offered as a button: a text label, row, card, picture, swatch, star "
               "or other plain element that reacts to a click. `pointer_target` says which."),
}
POINTER_TARGET_RULES = """Assume the next operation is a pointer gesture (double-click, right-click, hover, or a click on a
plain element). On which observed element must the pointer act to advance the goal? Choose only an offered index."""

_DOUBLE = re.compile(r"\b(double[\s-]?click|doppel[\s-]?klick|doppelklick)", re.I)
_RIGHT = re.compile(r"\b(right[\s-]?click|secondary[\s-]?click|control[\s-]?click|context\s+menu|rechts[\s-]?klick|"
                    r"kontextmen[uü])", re.I)
_MULTI = re.compile(r"\b(together|both|as well|multiple|several|all of|at once|zusammen|beide|mehrere|gleichzeitig)\b", re.I)
_HOVER = re.compile(r"\b(hover|mouse\s+over|point\s+(?:at|to)|menu|submenu|men[uü]s?|untermen[uü])\b", re.I)


def wanted(goal: str, history: list[dict[str, Any]] | None = None) -> list[str]:
    """Pointer operations worth offering for this goal. CLICK_AT is always offered (plain clickable elements are
    everywhere on the web); the others only when the goal asks for them."""
    out = []
    if _DOUBLE.search(goal or ""):
        out.append(DOUBLE)
    if _RIGHT.search(goal or ""):
        out.append(RIGHT)
    if _HOVER.search(goal or ""):
        out.append(HOVER)
    if _MULTI.search(goal or ""):
        out.append(ADD)
    if history and DOUBLE not in out and _clicked_without_effect(history):
        out.append(DOUBLE)  # a click that did nothing: an editable cell or a file often needs a double-click
    out.append(CLICK_AT)
    return out


def _clicked_without_effect(history: list[dict[str, Any]]) -> bool:
    """The same element clicked twice in a row, or a click that left the screen unchanged."""
    clicks = [h for h in history[-2:] if h.get("kind") == "click"]
    if clicks and clicks[-1].get("screen_changed") is False:
        return True
    return len(clicks) == 2 and clicks[0].get("action") == clicks[1].get("action")


def explicit(goal: str) -> str | None:
    """The gesture the user named outright ('double-click X', 'right-click X'), else None."""
    if _DOUBLE.search(goal or ""):
        return DOUBLE
    if _RIGHT.search(goal or ""):
        return RIGHT
    return None


def pending(goal: str, history: list[dict[str, Any]]) -> str | None:
    """The named gesture, as long as it has not been done yet in this task (the next steps are plain clicks)."""
    g = explicit(goal)
    if g is None:
        return None
    return None if any(h.get("operation") == g for h in history) else g


# ------------------------------------------------------------------ key chords

_MODS = {"command": "command", "cmd": "command", "⌘": "command", "befehl": "command", "control": "control",
         "ctrl": "control", "ctl": "control", "⌃": "control", "option": "option", "opt": "option", "alt": "option",
         "⌥": "option", "shift": "shift", "umschalt": "shift", "⇧": "shift"}
_NAMED = {"enter": "code:36", "return": "code:36", "escape": "code:53", "esc": "code:53", "tab": "code:48",
          "space": "code:49", "delete": "code:51", "backspace": "code:51", "up": "code:126", "down": "code:125",
          "left": "code:123", "right": "code:124", "comma": ",", "period": ".", "slash": "/"}
_CHORD = re.compile(
    r"(?<![\w])((?:(?:command|cmd|control|ctrl|ctl|option|opt|alt|shift|befehl|umschalt|[⌘⌃⌥⇧])\s*(?:[-+]|\s)?\s*){1,4})"
    r"(enter|return|escape|esc|tab|space|delete|backspace|up|down|left|right|comma|period|slash|f\d{1,2}|[a-z0-9,./;'\[\]=-])(?![\w])",
    re.I)
_FKEYS = {f"f{i}": f"code:{c}" for i, c in enumerate([122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111], 1)}


def parse_chord(text: str) -> tuple[str, list[str]] | None:
    """'command K' / 'cmd+shift+p' / '⌘K' → ('k', ['command']) ; ('code:36', ['command']) for 'command enter'."""
    m = _CHORD.search(text or "")
    if not m:
        return None
    mods: list[str] = []
    for tok in re.findall(r"command|cmd|control|ctrl|ctl|option|opt|alt|shift|befehl|umschalt|[⌘⌃⌥⇧]", m.group(1), re.I):
        mod = _MODS[tok.lower()]
        if mod not in mods:
            mods.append(mod)
    key = m.group(2).lower()
    key = _NAMED.get(key) or _FKEYS.get(key) or key
    return key, mods


def chords(goal: str) -> dict[str, dict[str, Any]]:
    """Key chords named in the goal, as PRESS_KEY actions: {"chord:cmd+k": {...}}."""
    out: dict[str, dict[str, Any]] = {}
    for m in _CHORD.finditer(goal or ""):
        parsed = parse_chord(m.group(0))
        if not parsed:
            continue
        key, mods = parsed
        kid = "chord:" + "+".join([*mods, key])
        out[kid] = {"id": "key:" + kid, "kind": "key", "key": kid,
                    "label": f"press {m.group(0).strip()} (the key combination named in the request)"}
    return out


def chord_spec(key_id: str) -> tuple[str, list[str]]:
    """'chord:command+shift+p' → ('p', ['command', 'shift'])."""
    parts = key_id.removeprefix("chord:").split("+")
    return parts[-1], parts[:-1]


# ------------------------------------------------------------------ text selection and sliders

_SELECT = re.compile(
    r"\b(?:select|highlight|markier\w*|w[aä]hle)\s+(?:the\s+)?(?:(?:word|words|text|phrase|sentence|wort|text|satz)\s+)?"
    r"[\"“'«]?(?P<t>[^\"”'».,;!?]+?)[\"”'»]?(?:\s+(?:on|in|from|auf|im)\s+(?:the|this|der|dem|die)\s+\w+)?\s*[.!?]?$", re.I)


def select_target(goal: str) -> str | None:
    """'select the word elephant' → 'elephant'. Only for an explicit word/text selection, not 'select Germany'."""
    if not re.search(r"\b(word|words|text|phrase|sentence|wort|satz|highlight|markier)", goal or "", re.I):
        return None
    m = _SELECT.search((goal or "").strip())
    if not m:
        return None
    t = m.group("t").strip()
    return t or None


_SLIDER = re.compile(r"\b(?:slider|regler|schieberegler|range)\b", re.I)
_TO_NUMBER = re.compile(r"\b(?:to|at|on|auf|zu)\s+(-?\d+(?:[.,]\d+)?)\s*(?:%|percent|prozent)?", re.I)


def slider_value(goal: str) -> float | None:
    """'set the volume slider to 70' → 70.0 (only when a slider is named)."""
    if not _SLIDER.search(goal or ""):
        return None
    m = _TO_NUMBER.search(goal or "")
    return float(m.group(1).replace(",", ".")) if m else None


def slider_point(rect: dict[str, float], lo: float, hi: float, value: float) -> tuple[float, float]:
    """Where on a horizontal slider track `value` sits (the thumb is about as wide as the track is high)."""
    thumb = min(rect["h"], rect["w"] / 4)
    frac = 0.0 if hi <= lo else min(1.0, max(0.0, (value - lo) / (hi - lo)))
    return rect["x"] + thumb / 2 + frac * (rect["w"] - thumb), rect["y"] + rect["h"] / 2


# ------------------------------------------------------------------ CGEvents


class QuartzSink:
    """Real mouse events. kind: move | down | up ; button: left | right ; count: click state (2 = double)."""

    def post(self, kind: str, x: float, y: float, button: str = "left", count: int = 1, cmd: bool = False) -> None:
        import Quartz  # type: ignore

        right = button == "right"
        types = {"move": Quartz.kCGEventMouseMoved,
                 "down": Quartz.kCGEventRightMouseDown if right else Quartz.kCGEventLeftMouseDown,
                 "up": Quartz.kCGEventRightMouseUp if right else Quartz.kCGEventLeftMouseUp}
        btn = Quartz.kCGMouseButtonRight if right else Quartz.kCGMouseButtonLeft
        # Flags always explicit: Command only for a ⌘-click, else none (a held Control would make it a right-click).
        ev = mouse_event(types[kind], (x, y), btn, Quartz.kCGEventFlagMaskCommand if cmd else 0, Q=Quartz)
        if kind != "move":
            Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, count)
        synth_post(ev, Q=Quartz)


class RecordingSink:
    def __init__(self) -> None:
        self.events: list[tuple] = []

    def post(self, kind: str, x: float, y: float, button: str = "left", count: int = 1, cmd: bool = False) -> None:
        self.events.append((kind, round(x, 1), round(y, 1), button, count) + (("cmd",) if cmd else ()))


def _mark(x: float, y: float) -> None:
    try:
        from spacedive import control

        control.autodo_moved(x, y)
    except Exception:  # noqa: BLE001
        pass


def gesture(op: str, x: float, y: float, *, sink: Any = None, sleep: Callable[[float], None] = time.sleep,
            hover_s: float = 0.45) -> None:
    """Do `op` (CLICK_AT, DOUBLE_CLICK, RIGHT_CLICK, HOVER) at (x, y) with real events."""
    from spacedive.act import mouse as _mouse

    _mouse.check_point(x, y)  # NaN / infinity never reach an event
    if sink is None:
        from spacedive.act import mouse

        if mouse.mode() == "mouse":
            mouse.glide(x, y)  # the real cursor travels there first, at the chosen mouse speed (as for every click)
    sink = sink or QuartzSink()
    _mark(x, y)
    sink.post("move", x, y)
    sleep(0.03)
    if op == HOVER:
        # Two moves a few pixels apart: some pages open a hover menu only on mousemove inside, not on enter.
        _mark(x + 2, y)
        sink.post("move", x + 2, y)
        sleep(hover_s)
        return
    if op == ADD:
        sink.post("down", x, y, "left", 1, cmd=True)
        sleep(0.02)
        sink.post("up", x, y, "left", 1, cmd=True)
        return
    if op == RIGHT:
        sink.post("down", x, y, "right", 1)
        sleep(0.02)
        sink.post("up", x, y, "right", 1)
        return
    clicks = 2 if op == DOUBLE else 1
    for n in range(1, clicks + 1):
        sink.post("down", x, y, "left", n)
        sleep(0.02)
        sink.post("up", x, y, "left", n)
        sleep(0.06)
