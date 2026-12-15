"""The real hands for live mode: Accessibility elements (spacedive/see/desktop.Desktop), Quartz mouse/key events,
`actions.open_app`, `osascript`. Only `spacedive live` builds this; tests use a fake."""
from __future__ import annotations
from spacedive.act.synth import post as synth_post  # tagged, held keys/buttons tracked (spacedive/act/synth.py)

import time
from typing import Any

KEYCODES = {
    "enter": 36, "tab": 48, "space": 49, "delete": 51, "escape": 53, "forwarddelete": 117, "home": 115, "end": 119,
    "pageup": 116, "pagedown": 121, "left": 123, "right": 124, "down": 125, "up": 126,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109,
    "f11": 103, "f12": 111,
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13,
    "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25,
    "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38,
    "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "`": 50,
}


def combo_events(combo: str) -> tuple[int, int]:
    """'cmd+shift+t' → (keycode, Quartz flag mask). Raises ValueError for an unknown key."""
    import Quartz  # type: ignore

    flags_for = {"cmd": Quartz.kCGEventFlagMaskCommand, "shift": Quartz.kCGEventFlagMaskShift,
                 "alt": Quartz.kCGEventFlagMaskAlternate, "ctrl": Quartz.kCGEventFlagMaskControl,
                 "fn": Quartz.kCGEventFlagMaskSecondaryFn}
    *mods, key = combo.split("+")
    if key not in KEYCODES:
        raise ValueError(f"unknown key {key!r}")
    flags = 0
    for m in mods:
        flags |= flags_for[m]
    return KEYCODES[key], flags


class MacHands:
    def __init__(self) -> None:
        from spacedive.see.desktop import Desktop

        self.desktop = Desktop()
        self.page: dict[str, Any] | None = None

    def front_app(self) -> str:
        from spacedive.act import actions

        return actions.frontmost_app()

    # ---------- Accessibility elements

    def elements(self) -> list[dict[str, Any]]:
        self.page = self.desktop.observe()
        out = []
        for a in self.page["actions"]:
            if a.get("kind") not in ("click", "fill"):
                continue
            r = a.get("rect") or {}
            row = {"id": a["id"], "kind": a["kind"], "role": a.get("role", ""), "label": a.get("label", ""),
                   "value": (a.get("value") or "")[:80]}
            if r:
                row["cx"], row["cy"] = r["x"] + r["w"] / 2, r["y"] + r["h"] / 2
            out.append(row)
        return out

    def _action(self, eid: str, kind: str) -> dict[str, Any]:
        if self.page is None:
            raise ValueError("call read_screen_elements first")
        for a in self.page["actions"]:
            if a["id"] == eid and a["kind"] == kind:
                return a
        for a in self.page["actions"]:
            if a["id"] == eid:
                return a
        raise ValueError(f"no element {eid}; call read_screen_elements again")

    def element_center(self, eid: str) -> tuple[float, float]:
        r = self._action(eid, "click").get("rect")
        if not r:
            raise ValueError(f"element {eid} has no position")
        return r["x"] + r["w"] / 2, r["y"] + r["h"] / 2

    def click_element(self, eid: str) -> None:
        self.desktop.act(self._action(eid, "click"), self.page)

    def fill_element(self, eid: str, text: str) -> None:
        self.desktop.act(self._action(eid, "fill"), self.page, text=text)

    def describe_at(self, x: float, y: float) -> str:
        import ApplicationServices as AS  # type: ignore

        err, el = AS.AXUIElementCopyElementAtPosition(AS.AXUIElementCreateSystemWide(), x, y, None)
        if err != 0 or el is None:
            return ""
        words = []
        for attr in ("AXTitle", "AXDescription", "AXValue", "AXHelp"):
            e, v = AS.AXUIElementCopyAttributeValue(el, attr, None)
            if e == 0 and isinstance(v, str) and v.strip():
                words.append(v.strip()[:60])
        return " · ".join(dict.fromkeys(words))[:120]

    # ---------- input events

    @staticmethod
    def _own(x: float, y: float) -> None:
        try:
            from spacedive.see.desktop import _own_move

            _own_move(x, y)  # the mouse-takeover watcher knows this move was ours
        except Exception:  # noqa: BLE001
            pass

    def click(self, x: float, y: float, button: str = "left", count: int = 1) -> None:
        import Quartz  # type: ignore

        self._own(x, y)
        right = button == "right"
        down, up = ((Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp) if right
                    else (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp))
        btn = Quartz.kCGMouseButtonRight if right else Quartz.kCGMouseButtonLeft
        synth_post(Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventMouseMoved, (x, y), btn), Q=Quartz)
        time.sleep(0.01)
        for n in range(1, count + 1):
            for t in (down, up):
                ev = Quartz.CGEventCreateMouseEvent(None, t, (x, y), btn)
                Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, n)
                synth_post(ev, Q=Quartz)
                time.sleep(0.01)

    def drag(self, x1: float, y1: float, x2: float, y2: float, steps: int = 24) -> None:
        import Quartz  # type: ignore

        btn = Quartz.kCGMouseButtonLeft
        self._own(x1, y1)
        synth_post(Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventMouseMoved, (x1, y1), btn), Q=Quartz)
        time.sleep(0.03)
        synth_post(Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseDown, (x1, y1), btn), Q=Quartz)
        time.sleep(0.12)  # apps (Calendar, timelines) start a drag only after a short hold
        for i in range(1, steps + 1):
            x, y = x1 + (x2 - x1) * i / steps, y1 + (y2 - y1) * i / steps
            self._own(x, y)
            synth_post(Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseDragged, (x, y), btn), Q=Quartz)
            time.sleep(0.012)
        time.sleep(0.08)
        synth_post(Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseUp, (x2, y2), btn), Q=Quartz)

    def type_text(self, text: str) -> None:
        from spacedive.see.desktop import Desktop

        Desktop.type_unicode(text)

    def key(self, combo: str) -> None:
        import Quartz  # type: ignore

        code, flags = combo_events(combo)
        for down in (True, False):
            ev = Quartz.CGEventCreateKeyboardEvent(None, code, down)
            Quartz.CGEventSetFlags(ev, flags)
            synth_post(ev, Q=Quartz)
            time.sleep(0.005)

    def scroll(self, direction: str, amount: int, x: float | None, y: float | None) -> None:
        import Quartz  # type: ignore

        if x is not None and y is not None:
            self._own(x, y)
            Quartz.CGWarpMouseCursorPosition((x, y))
            time.sleep(0.02)
        dy = {"up": 1, "down": -1}.get(direction, 0) * 3
        dx = {"left": 1, "right": -1}.get(direction, 0) * 3
        for _ in range(amount):
            ev = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 2, dy, dx)
            synth_post(ev, Q=Quartz)
            time.sleep(0.01)

    def open_app(self, name: str) -> None:
        from spacedive.act import actions

        actions.open_app(name)
        actions.focus_app(name, timeout=4.0)

    def run_script(self, script: str) -> str:
        from spacedive.routes.script import run_osascript

        return run_osascript(script)
