"""Tools the live model may call, and the ToolBox that checks, approves and runs them.

Coordinates are pixels in the latest frame the model saw (origin top-left of that image). The ToolBox maps them to
screen points with the frame's geometry. Every change goes through the approval broker (spacedive/broker): with the
default "risky" policy, clicks and typing run by themselves and sending, deleting, paying … ask first. The label of
a click is the model's own words plus what the Accessibility tree says is under that point, so a click on a "Send"
button asks even when the model called it something else.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, Protocol

from spacedive import broker

_XY = {"x": {"type": "number", "description": "x pixel in the latest screen frame"},
       "y": {"type": "number", "description": "y pixel in the latest screen frame"}}
_LABEL = {"type": "string", "description": "a few honest words: what this does, e.g. 'Crit event' or 'Send button'"}

DECLARATIONS: list[dict[str, Any]] = [
    {"name": "read_screen_elements",
     "description": "List the clickable and typeable elements of the front window from the Accessibility tree: "
                    "id, kind, role, label, value and centre (x, y in frame pixels). Use it before clicking native "
                    "buttons, menus and fields so the click is exact. Canvases, games and calendars may expose little.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "click",
     "description": "Click an element (id from read_screen_elements) or a point (x, y in frame pixels).",
     "parameters": {"type": "object", "properties": {
         "element": {"type": "string", "description": "element id like e12"}, **_XY, "label": _LABEL,
         "button": {"type": "string", "enum": ["left", "right"]},
         "count": {"type": "integer", "description": "1 = click, 2 = double-click"}},
         "required": ["label"]}},
    {"name": "type_text",
     "description": "Type text into the focused field, or into an element (id) first. submit=true presses Return after.",
     "parameters": {"type": "object", "properties": {
         "text": {"type": "string"}, "element": {"type": "string"}, "submit": {"type": "boolean"}},
         "required": ["text"]}},
    {"name": "key",
     "description": "Press a key or shortcut, e.g. 'enter', 'escape', 'cmd+z', 'cmd+shift+t', 'left', 'tab', 'space'.",
     "parameters": {"type": "object", "properties": {"combo": {"type": "string"}}, "required": ["combo"]}},
    {"name": "drag",
     "description": "Drag and drop from one point to another (frame pixels), e.g. move a calendar event to another "
                    "day or a clip in a timeline. Elements may be given instead of points.",
     "parameters": {"type": "object", "properties": {
         "from_x": {"type": "number"}, "from_y": {"type": "number"}, "to_x": {"type": "number"},
         "to_y": {"type": "number"}, "from_element": {"type": "string"}, "to_element": {"type": "string"},
         "label": _LABEL}, "required": ["label"]}},
    {"name": "scroll",
     "description": "Scroll at a point (frame pixels; default the window centre).",
     "parameters": {"type": "object", "properties": {
         "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
         "amount": {"type": "integer", "description": "notches, 1-20 (default 5)"}, **_XY},
         "required": ["direction"]}},
    {"name": "open_app",
     "description": "Open or switch to a Mac app by name.",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"name": "run_script",
     "description": "Run one AppleScript that talks only to one scriptable app (Calendar, Mail, Music, Finder, Notes "
                    "…). Exact and fast when the app has a dictionary. No shell, no System Events, no keystrokes.",
     "parameters": {"type": "object", "properties": {
         "app": {"type": "string"}, "script": {"type": "string"}, "label": _LABEL},
         "required": ["app", "script", "label"]}},
]

SYSTEM_PROMPT = """You are Spacedive, a voice assistant on the user's Mac. You see the front window as a live video
(about one frame per second) and you act with tools. Speak short, plain sentences in the user's language.
- Act at once when the request is clear; say in a few words what you are doing. Do not ask for permission:
  Spacedive itself asks the user before sending, deleting or paying.
- Native buttons, menus and text fields: call read_screen_elements, then click/type with the element id.
- Canvases, calendars, timelines, games and anything the element list misses: use x, y pixels of the latest frame.
- Moving things (calendar events, clips, files, cards): use drag from the item's centre to the target.
- Scriptable apps (Calendar, Mail, Notes, Music, Finder, Reminders): run_script may be the most exact way.
- After acting, check the next frame and correct yourself. If the user corrects you mid-task, follow the new words.
- Give every action an honest label."""

MESSAGING = {"messages", "mail", "slack", "whatsapp", "telegram", "discord", "signal", "microsoft teams",
             "microsoft outlook", "outlook", "teams"}


@dataclass
class Geometry:
    """Where the latest frame sits on screen: window origin/size in points and the frame's pixel size."""
    x: float
    y: float
    w: float
    h: float
    img_w: int
    img_h: int

    def to_screen(self, px: float, py: float) -> tuple[float, float]:
        if not (-2 <= px <= self.img_w + 2 and -2 <= py <= self.img_h + 2):
            raise ValueError(f"point ({px:.0f}, {py:.0f}) is outside the frame ({self.img_w}x{self.img_h})")
        return self.x + px * self.w / self.img_w, self.y + py * self.h / self.img_h

    def to_image(self, sx: float, sy: float) -> tuple[int, int]:
        return round((sx - self.x) * self.img_w / self.w), round((sy - self.y) * self.img_h / self.h)


class Hands(Protocol):
    def front_app(self) -> str: ...
    def elements(self) -> list[dict[str, Any]]: ...
    def element_center(self, eid: str) -> tuple[float, float]: ...
    def click_element(self, eid: str) -> None: ...
    def fill_element(self, eid: str, text: str) -> None: ...
    def describe_at(self, x: float, y: float) -> str: ...
    def click(self, x: float, y: float, button: str = "left", count: int = 1) -> None: ...
    def type_text(self, text: str) -> None: ...
    def key(self, combo: str) -> None: ...
    def drag(self, x1: float, y1: float, x2: float, y2: float) -> None: ...
    def scroll(self, direction: str, amount: int, x: float | None, y: float | None) -> None: ...
    def open_app(self, name: str) -> None: ...
    def run_script(self, script: str) -> str: ...


def _num(v: Any) -> float | None:
    try:
        return None if v is None or v == "" else float(v)
    except (TypeError, ValueError):
        return None


class ToolBox:
    def __init__(self, hands: Hands, geometry: Geometry | None = None) -> None:
        self.hands = hands
        self.geometry = geometry
        self.log: list[dict[str, Any]] = []

    # ---------- helpers

    def _point(self, x: Any, y: Any) -> tuple[float, float]:
        px, py = _num(x), _num(y)
        if px is None or py is None:
            raise ValueError("give an element id or both x and y")
        if self.geometry is None:
            raise ValueError("the screen has not been read yet")
        return self.geometry.to_screen(px, py)

    def _target(self, element: Any, x: Any, y: Any) -> tuple[float, float]:
        if element:
            return self.hands.element_center(str(element))
        return self._point(x, y)

    def _ok(self, kind: str, label: str, detail: str = "") -> bool:
        return broker.get().check(kind, label[:120], app=self.hands.front_app(), detail=detail[:200], route="live")

    def _seen(self, x: float, y: float) -> str:
        try:
            return self.hands.describe_at(x, y)
        except Exception:  # noqa: BLE001
            return ""

    # ---------- entry point

    def run(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        t0 = time.perf_counter()
        fn = getattr(self, f"t_{name}", None)
        try:
            out = fn(args or {}) if fn else {"ok": False, "error": f"unknown tool {name}"}
        except Exception as e:  # noqa: BLE001  (stale elements, bad coordinates …: tell the model, it retries)
            out = {"ok": False, "error": str(e)[:300]}
        self.log.append({"tool": name, "args": args, "result": out, "ms": round((time.perf_counter() - t0) * 1000)})
        return out

    # ---------- tools

    def t_read_screen_elements(self, a: dict[str, Any]) -> dict[str, Any]:
        els = self.hands.elements()
        g = self.geometry
        out = []
        for e in els[:120]:
            row = {k: e[k] for k in ("id", "kind", "role", "label", "value") if e.get(k) not in (None, "")}
            if g and "cx" in e:
                row["x"], row["y"] = g.to_image(e["cx"], e["cy"])
            out.append(row)
        return {"ok": True, "app": self.hands.front_app(), "elements": out}

    def t_click(self, a: dict[str, Any]) -> dict[str, Any]:
        label = str(a.get("label") or "click")
        count = max(1, min(3, int(_num(a.get("count")) or 1)))
        button = "right" if a.get("button") == "right" else "left"
        if a.get("element"):
            sx, sy = self.hands.element_center(str(a["element"]))
            seen = self._seen(sx, sy)
            if not self._ok("click", f"{label} {seen}".strip()):
                return {"ok": False, "declined": True, "message": "the user said no"}
            if count == 1 and button == "left":
                self.hands.click_element(str(a["element"]))
            else:
                self.hands.click(sx, sy, button, count)
            return {"ok": True, "clicked": a["element"]}
        sx, sy = self._point(a.get("x"), a.get("y"))
        seen = self._seen(sx, sy)
        if not self._ok("click", f"{label} {seen}".strip()):
            return {"ok": False, "declined": True, "message": "the user said no"}
        self.hands.click(sx, sy, button, count)
        return {"ok": True, "clicked": [round(sx), round(sy)], "under_pointer": seen}

    def t_type_text(self, a: dict[str, Any]) -> dict[str, Any]:
        text = str(a.get("text") or "")
        if not text:
            return {"ok": False, "error": "no text"}
        submit = bool(a.get("submit"))
        app = self.hands.front_app()
        label = f"Type in {app}" + (" and send" if submit and app.lower() in MESSAGING else "")
        if not self._ok("type", label, detail=text):
            return {"ok": False, "declined": True, "message": "the user said no"}
        if a.get("element"):
            self.hands.fill_element(str(a["element"]), text)
        else:
            self.hands.type_text(text)
        if submit:
            self.hands.key("enter")
        return {"ok": True, "typed": len(text)}

    def t_key(self, a: dict[str, Any]) -> dict[str, Any]:
        combo = normalize_combo(str(a.get("combo") or ""))
        if not combo:
            return {"ok": False, "error": "no key"}
        if not self._ok("key", key_label(combo, self.hands.front_app())):
            return {"ok": False, "declined": True, "message": "the user said no"}
        self.hands.key(combo)
        return {"ok": True, "pressed": combo}

    def t_drag(self, a: dict[str, Any]) -> dict[str, Any]:
        x1, y1 = self._target(a.get("from_element"), a.get("from_x"), a.get("from_y"))
        x2, y2 = self._target(a.get("to_element"), a.get("to_x"), a.get("to_y"))
        seen, onto = self._seen(x1, y1), self._seen(x2, y2)
        label = f"Drag {a.get('label') or ''} {seen}".strip() + (f" → {onto}" if onto else "")
        # Onto the Trash is a delete: say so, so the risky policy asks (as the desktop agent's drag does).
        if re.search(r"\b(?:trash|bin|papierkorb|corbeille|cestino|papelera)\b", f"{onto} {a.get('label') or ''}", re.I):
            label += " (delete)"
        if not self._ok("drag", label):
            return {"ok": False, "declined": True, "message": "the user said no"}
        self.hands.drag(x1, y1, x2, y2)
        return {"ok": True, "dragged": [[round(x1), round(y1)], [round(x2), round(y2)]]}

    def t_scroll(self, a: dict[str, Any]) -> dict[str, Any]:
        direction = str(a.get("direction") or "down")
        if direction not in ("up", "down", "left", "right"):
            return {"ok": False, "error": "direction must be up, down, left or right"}
        amount = max(1, min(20, int(_num(a.get("amount")) or 5)))
        x = y = None
        if _num(a.get("x")) is not None and _num(a.get("y")) is not None:
            x, y = self._point(a["x"], a["y"])
        broker.get().check("scroll", f"Scroll {direction}", app=self.hands.front_app(), route="live")
        self.hands.scroll(direction, amount, x, y)
        return {"ok": True}

    def t_open_app(self, a: dict[str, Any]) -> dict[str, Any]:
        name = str(a.get("name") or "").strip()
        if not name:
            return {"ok": False, "error": "no app name"}
        if not self._ok("open_app", name):
            return {"ok": False, "declined": True, "message": "the user said no"}
        self.hands.open_app(name)
        return {"ok": True, "front": self.hands.front_app()}

    def t_run_script(self, a: dict[str, Any]) -> dict[str, Any]:
        from spacedive import lang
        from spacedive.routes import script as sr

        app, code = str(a.get("app") or "").strip(), str(a.get("script") or "").strip()
        if not app or not code:
            return {"ok": False, "error": "need app and script"}
        bad = sr.problems(code, app)
        if bad:
            return {"ok": False, "error": f"not allowed: {bad}"}
        changed = sr.writes(code, [])
        label = str(a.get("label") or f"Control {app}")[:80]
        if changed:
            danger = sorted({sr.DANGER[c] if lang.german() else sr.DANGER_EN[sr.DANGER[c]]
                             for c in changed if c in sr.DANGER})
            if not broker.get().check("script", label + (f" ({', '.join(danger)})" if danger else ""),
                                      app=app, detail=code, route="script"):
                return {"ok": False, "declined": True, "message": "the user said no"}
        else:
            broker.get().check("read", label, app=app, route="script")
        return {"ok": True, "result": self.hands.run_script(code)[:2000]}


KEY_ALIASES = {"return": "enter", "esc": "escape", "command": "cmd", "⌘": "cmd", "option": "alt", "opt": "alt",
               "control": "ctrl", "ctl": "ctrl", "backspace": "delete", "del": "delete", "arrowleft": "left",
               "arrowright": "right", "arrowup": "up", "arrowdown": "down", "pageup": "pageup", "pagedown": "pagedown"}


def normalize_combo(combo: str) -> str:
    parts = [p.strip().lower() for p in re.split(r"[+\-](?=.)", combo.replace(" ", "")) if p.strip()]
    parts = [KEY_ALIASES.get(p, p) for p in parts]
    mods = [m for m in ("cmd", "ctrl", "alt", "shift", "fn") if m in parts[:-1]]
    return "+".join(mods + parts[-1:]) if parts else ""


def key_label(combo: str, app: str) -> str:
    """Words for the broker: shortcuts that send or delete say so, so the risky policy asks."""
    if combo in ("cmd+enter", "ctrl+enter") or (combo == "enter" and app.lower() in MESSAGING):
        return f"Press {combo} (send)"
    if combo in ("cmd+delete", "cmd+backspace", "shift+cmd+delete", "cmd+shift+delete"):
        return f"Press {combo} (delete)"
    return f"Press {combo}"
