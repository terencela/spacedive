"""Tools the live model may call, and the ToolBox that checks, approves and runs them.

Clicks, drags and scrolls name their control: `target` ("Send button", "second row", "search field") is matched
against the Accessibility elements of the front window (word overlap, role words, ordinals), read again for up to
1 s while the window redraws. Raw pixels (x, y in the latest frame, origin top-left) are kept for canvases, games and
empty areas: a click there must sit within 16 pt of a known element, the window must expose very few elements, or
the call says free_point=true. Every result carries the frame size, so the model knows what its pixels mean.
The ToolBox maps frame pixels to screen points with the frame's geometry. Every change goes through the approval broker (spacedive/broker): with the
default "risky" policy, clicks and typing run by themselves and sending, deleting, paying … ask first. The label of
a click is the model's own words plus what the Accessibility tree says is under that point, so a click on a "Send"
button asks even when the model called it something else.
"""
from __future__ import annotations

import re
import time
import threading
from dataclasses import dataclass
from typing import Any, Protocol

from spacedive import broker

_XY = {"x": {"type": "number", "description": "x pixel in the latest screen frame"},
       "y": {"type": "number", "description": "y pixel in the latest screen frame"}}
_LABEL = {"type": "string", "description": "a few honest words: what this does, e.g. 'Crit event' or 'Send button'"}
_TARGET = {"type": "string", "description": "the control by its visible name and kind, e.g. 'Send button', "
                                            "'second row', 'search field'; matched against the window's elements"}
_FREE = {"type": "boolean", "description": "true only for a point on a canvas, game, calendar grid or empty area "
                                          "that no element covers"}

DECLARATIONS: list[dict[str, Any]] = [
    {"name": "read_screen_elements",
     "description": "List the clickable and typeable elements of the front window from the Accessibility tree: "
                    "id, kind, role, label, value and centre (x, y in frame pixels). Use it before clicking native "
                    "buttons, menus and fields so the click is exact. Canvases, games and calendars may expose little.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "click",
     "description": "Click a control by name (target), an element id from read_screen_elements, or a point (x, y in "
                    "frame pixels; near a control, or free_point=true on a canvas or empty area).",
     "parameters": {"type": "object", "properties": {
         "target": _TARGET, "element": {"type": "string", "description": "element id like e12"}, **_XY,
         "free_point": _FREE, "label": _LABEL,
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
                    "day or a clip in a timeline. Controls by name (from_target, to_target) or element ids may be "
                    "given instead of points.",
     "parameters": {"type": "object", "properties": {
         "from_target": _TARGET, "to_target": _TARGET,
         "from_x": {"type": "number"}, "from_y": {"type": "number"}, "to_x": {"type": "number"},
         "to_y": {"type": "number"}, "from_element": {"type": "string"}, "to_element": {"type": "string"},
         "free_point": _FREE, "label": _LABEL}, "required": ["label"]}},
    {"name": "scroll",
     "description": "Scroll over a control by name (target), at a point (frame pixels), or the window centre.",
     "parameters": {"type": "object", "properties": {
         "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
         "amount": {"type": "integer", "description": "notches, 1-20 (default 5)"}, "target": _TARGET, **_XY},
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

SYSTEM_PROMPT = """You are Spacedive, a voice assistant on the user's Mac. You see the front app (its window, menus and
dialogs) as a live video, up to one frame per second while things happen, and you act with tools. Speak short, plain
sentences in the user's language.
- Act at once when the request is clear; say in a few words what you are doing. Do not ask for permission:
  Spacedive itself asks the user before sending, deleting or paying.
- Buttons, menus, tabs, rows and text fields: name them with target ("Send button", "second row", "search field");
  or call read_screen_elements and use the element id. Both are exact; guessed pixels are not.
- Canvases, calendars, timelines, games and empty areas no element covers: x, y pixels of the latest frame with
  free_point=true. Tool results give the frame size ("frame": [width, height]); pixels are within it.
- Moving things (calendar events, clips, files, cards): use drag from the item's centre to the target.
- Scriptable apps (Calendar, Mail, Notes, Music, Finder, Reminders): run_script may be the most exact way.
- After acting, check the next frame and correct yourself. If the user corrects you mid-task, follow the new words.
- A tool result with "screen_changed": false means that click or key did nothing visible: never say it is done
  because of it; try another control or way.
- Give every action an honest label."""

MESSAGING = {"messages", "mail", "slack", "whatsapp", "telegram", "discord", "signal", "microsoft teams",
             "microsoft outlook", "outlook", "teams"}
MAIL_APPS = {"mail", "microsoft outlook", "outlook", "spark", "airmail", "mimestream", "thunderbird", "superhuman"}
TERMINALS = {"terminal", "iterm2", "iterm", "warp", "ghostty", "kitty", "alacritty", "wezterm", "hyper"}
BROWSERS = {"safari", "google chrome", "chrome", "arc", "firefox", "microsoft edge", "brave browser", "opera",
            "vivaldi", "orion", "zen", "chromium", "dia"}
CHATS = MESSAGING | {"zoom", "whatsapp", "skype", "element", "wechat", "line", "messenger", "beeper"}
SECRET_FIELD = re.compile(r"pass(?:word|wort|code)|\bpin\b|card|karte|cvc|cvv|iban|security code|"
                          r"one[- ]time|verification code|2fa|otp|secret|token", re.I)
NEAR_PT = 16.0      # a raw click may sit this far (points) outside a known control
FEW_ELEMENTS = 5    # with fewer positioned elements than this, a window is treated as a canvas
TYPE_CHUNK = 12     # characters typed between two checks for "stop"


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
    def __init__(self, hands: Hands, geometry: Geometry | None = None, *, follow_pause: bool = False) -> None:
        self.hands = hands
        self.geometry = geometry
        self.log: list[dict[str, Any]] = []
        # Set by the session when the user talks over a running tool or the server cancels it: typing stops between
        # chunks, a drag between steps, a scroll between notches.
        self.cancel = threading.Event()
        try:
            hands.should_stop = self.cancel.is_set  # type: ignore[attr-defined]
        except AttributeError:
            pass
        self.follow_pause = follow_pause  # re-read "pause everything" from disk before each tool (spacedive live)
        self.target_wait_s = 1.0
        # A cheap mark of the screen (the session sets the digest of the frame it streams). With it, a click or a
        # Return that changed nothing says so in its result (spacedive/act/effect.py).
        self.mark: Any = None

    def _before(self) -> Any:
        if self.mark is None:
            return None
        try:
            return self.mark()
        except Exception:  # noqa: BLE001
            return None

    def _effect(self, out: dict[str, Any], before: Any, kind: str, label: str = "", key: str = "") -> dict[str, Any]:
        """Add whether the screen changed after a click or a Return; with no change, the note for the model."""
        from spacedive.act import effect

        if self.mark is None or before is None or not effect.judged(kind, key):
            return out
        changed = effect.watch(self.mark, before)
        if changed is None:
            return out
        out["screen_changed"] = changed
        if not changed:
            out["note"] = effect.note(kind, label, key)
        return out

    # ---------- helpers

    def _point(self, x: Any, y: Any) -> tuple[float, float]:
        px, py = _num(x), _num(y)
        if px is None or py is None:
            raise ValueError("give an element id or both x and y")
        if self.geometry is None:
            raise ValueError("the screen has not been read yet")
        return self.geometry.to_screen(px, py)

    def _target(self, element: Any, x: Any, y: Any, target: Any = None, *, near: bool = False,
                free: bool = False) -> tuple[float, float]:
        if target:
            e = self.find(str(target))
            return float(e["cx"]), float(e["cy"])
        if element:
            return self.hands.element_center(str(element))
        pt = self._point(x, y)
        if near and not free:
            self._near_element(*pt)
        return pt

    def frame_size(self) -> list[int] | None:
        g = self.geometry
        return [g.img_w, g.img_h] if g else None

    def _with_frame(self, out: dict[str, Any]) -> dict[str, Any]:
        size = self.frame_size()
        if size:
            out.setdefault("frame", size)
        return out

    def _elements(self) -> list[dict[str, Any]]:
        try:
            return [e for e in self.hands.elements() if "cx" in e and "cy" in e]
        except Exception:  # noqa: BLE001
            return []

    def _near_element(self, sx: float, sy: float, reach: float = NEAR_PT) -> None:
        """A raw point must sit on or next to a known control, unless the window exposes almost nothing."""
        els = self._elements()
        if len(els) < FEW_ELEMENTS:
            return
        if any(abs(float(e["cx"]) - sx) <= reach + float(e.get("w", 0)) / 2
               and abs(float(e["cy"]) - sy) <= reach + float(e.get("h", 0)) / 2 for e in els):
            return
        near = sorted(els, key=lambda e: (float(e["cx"]) - sx) ** 2 + (float(e["cy"]) - sy) ** 2)[:5]
        names = ", ".join(f"{e.get('label') or e.get('role') or e.get('id')} ({e.get('id')})" for e in near)
        raise ValueError(f"no control at that point; nearest: {names}. Name it with target, use an element id, "
                         "or free_point=true for a canvas or an empty area")

    def find(self, name: str) -> dict[str, Any]:
        """The element `name` means, re-reading the window for up to target_wait_s while it redraws."""
        end = time.monotonic() + self.target_wait_s
        while True:
            els = self._elements()
            hit = match_target(name, els)
            if hit is not None or time.monotonic() >= end:
                break
            time.sleep(0.2)
        if hit is None:
            names = ", ".join(dict.fromkeys(str(e.get("label")) for e in els if e.get("label")))
            raise ValueError(f"no control matches {name!r}" + (f"; the window shows: {names[:300]}" if names else
                                                                 "; the window exposes no controls (use x, y)"))
        return hit

    def _focused(self) -> dict[str, Any]:
        fn = getattr(self.hands, "focused", None)
        if fn is None:
            return {}
        try:
            return fn() or {}
        except Exception:  # noqa: BLE001
            return {}

    def _ok(self, kind: str, label: str, detail: str = "", always_ask: bool = False) -> bool:
        return broker.get().check(kind, label[:120], app=self.hands.front_app(), detail=detail[:200], route="live",
                                  always_ask=always_ask)

    def _field_name(self, element: Any) -> str:
        """The name of the field typing goes into (the element given, else the focused one): the broker sees it."""
        if element:
            for e in self._elements_all():
                if str(e.get("id")) == str(element):
                    return str(e.get("label") or e.get("role") or "")[:60]
        f = self._focused()
        return str(f.get("label") or "")[:60]

    def _elements_all(self) -> list[dict[str, Any]]:
        page = getattr(self.hands, "page", None)  # the last read: no new read just for a name
        if isinstance(page, dict):
            return list(page.get("actions") or [])
        try:
            return self.hands.elements()
        except Exception:  # noqa: BLE001
            return []

    def _seen(self, x: float, y: float) -> str:
        try:
            return self.hands.describe_at(x, y)
        except Exception:  # noqa: BLE001
            return ""

    # ---------- entry point

    def run(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        from spacedive import safety

        t0 = time.perf_counter()
        fn = getattr(self, f"t_{name}", None)
        if self.follow_pause:
            safety.restore()  # the panel's "pause everything" may have been switched on since the last tool
        try:
            if fn is not None and name != "read_screen_elements" and safety.paused():
                out = {"ok": False, "paused": True, "message": safety.PAUSED_LINE}
            else:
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
        return self._with_frame({"ok": True, "app": self.hands.front_app(), "elements": out})

    def t_click(self, a: dict[str, Any]) -> dict[str, Any]:
        label = str(a.get("label") or "click")
        count = max(1, min(3, int(_num(a.get("count")) or 1)))
        button = "right" if a.get("button") == "right" else "left"
        if a.get("target") and not a.get("element"):
            a = {**a, "element": str(self.find(str(a["target"]))["id"])}
        if a.get("element"):
            sx, sy = self.hands.element_center(str(a["element"]))
            seen = self._seen(sx, sy)
            if not self._ok("click", f"{label} {seen}".strip()):
                return {"ok": False, "declined": True, "message": "the user said no"}
            before = self._before()
            if count == 1 and button == "left":
                self.hands.click_element(str(a["element"]))
            else:
                self.hands.click(sx, sy, button, count)
            return self._with_frame(self._effect({"ok": True, "clicked": a["element"]}, before, "click",
                                                 f"{label} {seen}".strip()))
        sx, sy = self._target(None, a.get("x"), a.get("y"), near=True, free=bool(a.get("free_point")))
        seen = self._seen(sx, sy)
        if not self._ok("click", f"{label} {seen}".strip()):
            return {"ok": False, "declined": True, "message": "the user said no"}
        before = self._before()
        self.hands.click(sx, sy, button, count)
        return self._with_frame(self._effect({"ok": True, "clicked": [round(sx), round(sy)], "under_pointer": seen},
                                             before, "click", f"{label} {seen}".strip()))

    def t_type_text(self, a: dict[str, Any]) -> dict[str, Any]:
        text = str(a.get("text") or "")
        if not text:
            return {"ok": False, "error": "no text"}
        submit = bool(a.get("submit"))
        app = self.hands.front_app()
        field = self._field_name(a.get("element"))
        label = f"Type in {app}" + (f" · {field}" if field else "") + \
            (" and send" if submit and app.lower() in MESSAGING else "")
        ask = False
        if "\n" in text or "\r" in text:
            label += " (presses Return)"  # a line break is a Return: in a chat or a form it sends
            ask = True
        if SECRET_FIELD.search(field):
            label += " (secret field)"
            ask = True
        if submit and "(send)" not in label and " and send" not in label:
            # Return after the text presses what has focus: a web chat, a compose box or a form sends or submits.
            how, must = key_gate("enter", app, self._focused())
            if must:
                label += f" · {how.removeprefix('Press enter').strip() or '(presses Return)'}"
                ask = True
        if not self._ok("type", label, detail=text, always_ask=ask):
            return {"ok": False, "declined": True, "message": "the user said no"}
        if a.get("element"):
            self.hands.fill_element(str(a["element"]), text)
        else:
            typed = 0
            for i in range(0, len(text), TYPE_CHUNK):
                if self.cancel.is_set():
                    return {"ok": False, "stopped": True, "typed": typed,
                            "message": "stopped part way: the user interrupted"}
                self.hands.type_text(text[i:i + TYPE_CHUNK])
                typed += len(text[i:i + TYPE_CHUNK])
        if self.cancel.is_set():
            return {"ok": False, "stopped": True, "typed": len(text), "message": "stopped before Return"}
        if submit:
            before = self._before()  # after the typing: only what Return did counts
            self.hands.key("enter")
            return self._effect({"ok": True, "typed": len(text)}, before, "key", app, "enter")
        return {"ok": True, "typed": len(text)}

    def t_key(self, a: dict[str, Any]) -> dict[str, Any]:
        combo = normalize_combo(str(a.get("combo") or ""))
        if not combo:
            return {"ok": False, "error": "no key"}
        app = self.hands.front_app()
        label, ask = key_gate(combo, app, self._focused() if combo in ("enter", "space") else {})
        if not self._ok("key", label, always_ask=ask):
            return {"ok": False, "declined": True, "message": "the user said no"}
        before = self._before()
        self.hands.key(combo)
        return self._effect({"ok": True, "pressed": combo}, before, "key", "", combo)

    def t_drag(self, a: dict[str, Any]) -> dict[str, Any]:
        free = bool(a.get("free_point"))
        x1, y1 = self._target(a.get("from_element"), a.get("from_x"), a.get("from_y"), a.get("from_target"),
                              near=True, free=free)
        x2, y2 = self._target(a.get("to_element"), a.get("to_x"), a.get("to_y"), a.get("to_target"))
        seen, onto = self._seen(x1, y1), self._seen(x2, y2)
        label = f"Drag {a.get('label') or ''} {seen}".strip() + (f" → {onto}" if onto else "")
        # Onto the Trash is a delete: say so, so the risky policy asks (as the desktop agent's drag does).
        if re.search(r"\b(?:trash|bin|papierkorb|corbeille|cestino|papelera)\b", f"{onto} {a.get('label') or ''}", re.I):
            label += " (delete)"
        if not self._ok("drag", label):
            return {"ok": False, "declined": True, "message": "the user said no"}
        self.hands.drag(x1, y1, x2, y2)
        if self.cancel.is_set():
            return {"ok": False, "stopped": True, "message": "stopped part way: the user interrupted"}
        return self._with_frame({"ok": True, "dragged": [[round(x1), round(y1)], [round(x2), round(y2)]]})

    def t_scroll(self, a: dict[str, Any]) -> dict[str, Any]:
        direction = str(a.get("direction") or "down")
        if direction not in ("up", "down", "left", "right"):
            return {"ok": False, "error": "direction must be up, down, left or right"}
        amount = max(1, min(20, int(_num(a.get("amount")) or 5)))
        x = y = None
        if a.get("target"):
            x, y = self._target(None, None, None, a["target"])
        elif _num(a.get("x")) is not None and _num(a.get("y")) is not None:
            x, y = self._point(a["x"], a["y"])
        if not broker.get().check("scroll", f"Scroll {direction}", app=self.hands.front_app(), route="live"):
            return {"ok": False, "declined": True, "message": "the user said no"}
        self.hands.scroll(direction, amount, x, y)
        if self.cancel.is_set():
            return {"ok": False, "stopped": True, "message": "stopped part way: the user interrupted"}
        return self._with_frame({"ok": True})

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
        elif not broker.get().check("read", label, app=app, route="script"):
            return {"ok": False, "declined": True, "message": "the user said no"}
        return {"ok": True, "result": self.hands.run_script(code)[:2000]}


KEY_ALIASES = {"return": "enter", "esc": "escape", "command": "cmd", "⌘": "cmd", "option": "alt", "opt": "alt",
               "control": "ctrl", "ctl": "ctrl", "backspace": "delete", "del": "delete", "arrowleft": "left",
               "arrowright": "right", "arrowup": "up", "arrowdown": "down", "pageup": "pageup", "pagedown": "pagedown"}


def normalize_combo(combo: str) -> str:
    parts = [p.strip().lower() for p in re.split(r"[+\-](?=.)", combo.replace(" ", "")) if p.strip()]
    # "rightcmd+delete", "lshift+tab": the side of a modifier never matters, and dropping it pressed plain Delete
    parts = [re.sub(r"^(?:left|right|l|r)(?=(?:cmd|command|ctrl|control|ctl|alt|option|opt|shift)$)", "", p) for p in parts]
    parts = [KEY_ALIASES.get(p, p) for p in parts]
    mods = [m for m in ("cmd", "ctrl", "alt", "shift", "fn") if m in parts[:-1]]
    return "+".join(mods + parts[-1:]) if parts else ""


def key_label(combo: str, app: str) -> str:
    """Words for the broker: shortcuts that send or delete say so, so the risky policy asks."""
    if combo in ("cmd+enter", "ctrl+enter") or (combo == "enter" and app.lower() in MESSAGING):
        return f"Press {combo} (send)"
    if combo == "cmd+shift+d" and (not app or app.lower() in MAIL_APPS):
        return f"Press {combo} (send)"  # Mail: Send Message
    if combo in ("cmd+delete", "cmd+backspace", "shift+cmd+delete", "cmd+shift+delete"):
        return f"Press {combo} (delete)"
    return f"Press {combo}"


_SEARCHY = re.compile(r"search|suche|address|adresse|url|location|find|filter", re.I)
_COMPOSE = re.compile(r"message|nachricht|compose|reply|antwort|comment|kommentar|chat|post|tweet|write|schreib", re.I)


def key_gate(combo: str, app: str, focused: dict[str, Any]) -> tuple[str, bool]:
    """(broker label, ask even under the risky policy) for a key. Return and Space press what has focus: a Send
    button, a compose box, a chat or mail window, a terminal (runs a command), a browser form (submits it)."""
    label = key_label(combo, app)
    if combo not in ("enter", "space") or "(send)" in label:
        return label, False
    role = str(focused.get("role") or "").lower()
    name = " ".join(str(focused.get(k) or "") for k in ("label", "title", "description", "placeholder")).strip()
    is_button = "button" in role or "menuitem" in role
    if is_button and broker.RISKY.search(name):
        return f"Press {combo} on {name[:60]}", True
    if combo == "space":
        return label, False
    a = app.lower()
    if a in TERMINALS:
        return f"Press {combo} (runs the command)", True
    if a in CHATS or a in MAIL_APPS:
        return f"Press {combo} (send)", True
    if "textarea" in role or ("text" in role and _COMPOSE.search(name)):
        return f"Press {combo} in {name[:40] or 'the text box'} (send)", True
    if a in BROWSERS and not _SEARCHY.search(name):
        return f"Press {combo} (submit the form)", True
    return label, False


_ORDINALS = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5,
             "5th": 5, "last": -1, "erste": 1, "ersten": 1, "erster": 1, "erstes": 1, "zweite": 2, "zweiten": 2,
             "zweiter": 2, "zweites": 2, "dritte": 3, "dritten": 3, "dritter": 3, "drittes": 3, "vierte": 4,
             "vierten": 4, "letzte": -1, "letzten": -1, "letzter": -1, "letztes": -1}
_ROLE_WORDS = {
    "button": ("button",), "knopf": ("button",), "taste": ("button",), "schaltfläche": ("button",),
    "field": ("field", "textarea", "combobox", "search", "fill"), "feld": ("field", "textarea", "combobox", "fill"),
    "box": ("field", "textarea", "checkbox", "combobox", "fill"), "input": ("field", "textarea", "fill"),
    "checkbox": ("checkbox",), "tab": ("tab", "radiobutton"), "link": ("link",), "menu": ("menu",),
    "row": ("row", "cell", "outline"), "zeile": ("row", "cell"), "item": ("row", "cell", "menuitem", "button"),
    "icon": ("button", "image"), "switch": ("checkbox", "switch"), "toggle": ("checkbox", "switch"),
    "slider": ("slider",), "popup": ("popup",), "dropdown": ("popup", "combobox", "menubutton"),
}
_FILLER = {"the", "a", "an", "on", "in", "at", "of", "to", "der", "die", "das", "den", "dem", "ein", "eine", "im",
           "am", "auf", "von", "this", "that", "one", "named", "called", "labeled", "labelled"}


def _words(text: str) -> list[str]:
    return [re.sub(r"'s$", "", w).strip("'") for w in re.findall(r"[\w']+", (text or "").lower()) if w.strip("'")]


def _same_word(a: str, b: str) -> bool:
    return a == b or (min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a)))


def match_target(name: str, elements: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The element a spoken name means: words of its label/value, role words ("button", "field", "row"), ordinals
    ("second", "last", "zweite"). Among equally good matches the n-th in reading order (top to bottom, left to
    right). None when nothing fits."""
    words = _words(name)
    ordinal = next((_ORDINALS[w] for w in words if w in _ORDINALS), None)
    roles = [r for w in words for r in _ROLE_WORDS.get(w, ())]
    content = [w for w in words if w not in _ORDINALS and w not in _ROLE_WORDS and w not in _FILLER]
    scored: list[tuple[float, dict[str, Any]]] = []
    for e in elements:
        role = f"{e.get('role') or ''} {e.get('kind') or ''}".lower().replace("ax", "")
        have = _words(f"{e.get('label') or ''} {e.get('value') or ''}")
        score = 0.0
        if content:
            hit = sum(1 for w in content if any(_same_word(w, h) for h in have))
            if hit / len(content) < 0.5:
                continue
            score = hit / len(content)
            if " ".join(content) == " ".join(_words(str(e.get("label") or ""))):
                score += 0.5  # the whole label, word for word
            elif have:
                score -= 0.1 * max(0, len(have) - len(content)) / len(have)  # fewer stray words is closer
        if roles:
            if any(r in role for r in roles):
                score += 0.3
            elif not content:
                continue
            else:
                score -= 0.2
        if not content and not roles:
            continue
        scored.append((score, e))
    if not scored:
        return None
    best = max(sc for sc, _ in scored)
    top = [e for sc, e in scored if sc >= best - 0.15] if ordinal else [e for sc, e in scored if sc >= best - 1e-9]
    top.sort(key=lambda e: (round(float(e.get("cy", 0)) / 6), float(e.get("cx", 0))))
    if ordinal is None:
        return top[0]
    if ordinal == -1:
        return top[-1]
    return top[ordinal - 1] if ordinal <= len(top) else None
