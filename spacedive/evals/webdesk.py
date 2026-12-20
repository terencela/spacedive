"""A headless browser page as the whole desktop, for the real Agent (spacedive/act/agent.py).

The page (tests/eval_pages, built on kit.js) exposes itself as an AX tree (``__axdump``); the observed screen is
built by the desktop's own code (``spacedive.evals.axjson`` → ``desktop.assemble_state``). Clicks are real mouse events
at the element's centre inside the page, typing is AXSetValue-like (``__setValue``), keys are CDP key events with
modifiers, the vision fallback gets real page screenshots. Nothing touches the real screen, mouse or keyboard.
"""
from __future__ import annotations

import base64
import json
import time
from typing import Any

from spacedive.act import actions
from spacedive.evals.browser import BrowserScreen
from spacedive.evals.axjson import screen_from_json
from spacedive.see import desktop as d
from spacedive.see.desktop import StaleScreen

VIEW = (1280, 800)
# macOS key codes used in actions.SHORTCUTS → CDP (key, code, windowsVirtualKeyCode, text)
CODES = {
    "36": ("Enter", "Enter", 13, "\r"), "53": ("Escape", "Escape", 27, ""), "48": ("Tab", "Tab", 9, ""),
    "49": (" ", "Space", 32, " "), "51": ("Backspace", "Backspace", 8, ""), "117": ("Delete", "Delete", 46, ""),
    "126": ("ArrowUp", "ArrowUp", 38, ""), "125": ("ArrowDown", "ArrowDown", 40, ""), "123": ("ArrowLeft", "ArrowLeft", 37, ""),
    "124": ("ArrowRight", "ArrowRight", 39, ""), "103": ("F11", "F11", 122, ""),
}
MODS = {"option": 1, "alt": 1, "control": 2, "ctrl": 2, "command": 4, "cmd": 4, "shift": 8}
DEFAULT_APPS = ["Finder", "Safari", "Google Chrome", "Mail", "Notes", "Calendar", "Reminders", "Music", "Photos", "Maps",
                "Messages", "Slack", "System Settings", "Numbers", "TextEdit", "Preview", "Terminal", "Visual Studio Code",
                "Contacts", "App Store"]


def key_spec(key: str, mods: list[str]) -> tuple[str, str, int, str, int]:
    """A key from actions.SHORTCUTS ("code:36" or a character) and its modifiers → CDP key event fields."""
    bits = sum(MODS.get(m, 0) for m in mods)
    if key.startswith("code:"):
        k, code, vk, text = CODES.get(key[5:], ("", "", 0, ""))
    else:
        ch = key
        k, code, vk, text = ch, (f"Key{ch.upper()}" if ch.isalpha() else (f"Digit{ch}" if ch.isdigit() else "")), \
            ord(ch.upper()) if ch.isalnum() else ord(ch), ch
        if bits & 8 and ch.isalpha():
            k = ch.upper()
    if bits & (1 | 2 | 4):
        text = ""  # a chord types nothing
    return k, code, vk, text, bits


class WebDesk:
    """Desktop-compatible: observe, fresh, act, click_at, drag, view, screenshot, close."""

    def __init__(self, url: str, *, session: str, apps: list[str] | None = None) -> None:
        self.page = BrowserScreen(url, session=session, viewport=VIEW)
        self.identity = d.Identity()
        self.display = None
        self.owned: set[int] = set()
        self.pid: int | None = None
        self.apps = list(apps if apps is not None else DEFAULT_APPS)
        self.after_input: dict[str, Any] | None = None
        self._pending: dict[str, Any] | None = None
        self.input_log: list[dict[str, Any]] = []
        self._wait_ready()

    def _wait_ready(self) -> None:
        for _ in range(50):
            try:
                if self.js("typeof window.__axdump === 'function' && !!Kit.front()"):
                    return
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.1)
        raise RuntimeError("eval page did not load the kit")

    def open(self, url: str) -> None:
        self.page.open(url)
        self.identity.reset()
        self._pending = None
        self.after_input = None
        self._wait_ready()

    # -------------------------------------------------------------- plumbing

    def js(self, expr: str) -> Any:
        r = self.page.cdp("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
        if "exceptionDetails" in r:
            raise RuntimeError(f"page error: {r['exceptionDetails'].get('text')} {r['exceptionDetails'].get('exception', {}).get('description', '')[:300]}")
        return (r.get("result") or {}).get("value")

    def state(self) -> dict[str, Any]:
        return self.js("JSON.parse(JSON.stringify(window.S || {}))") or {}

    def _el_id(self, action: dict[str, Any]) -> str:
        node = action.get("node")
        el = self.identity.nodes.get(node) if type(node) is int else None
        if el is None:
            raise StaleScreen("Target node is gone. Observe again.")
        return str(el).split(":")[0]

    def _rect(self, el_id: str) -> tuple[float, float, float, float]:
        r = self.js(f"__rect({json.dumps(el_id)})")
        if not r or r[2] <= 0 or r[3] <= 0:
            raise StaleScreen("Target disappeared. Observe again.")
        return r[0], r[1], r[2], r[3]

    def _mouse(self, kind: str, x: float, y: float, button: str = "left", count: int = 1, pressed: bool = False) -> None:
        p: dict[str, Any] = {"type": kind, "x": float(x), "y": float(y), "button": button if kind != "mouseMoved" or pressed else "none",
                             "buttons": (1 if button == "left" else 2) if pressed else 0}
        if kind in ("mousePressed", "mouseReleased"):
            p["clickCount"] = count
        self.page.cdp("Input.dispatchMouseEvent", p)

    def _click(self, x: float, y: float, button: str = "left", count: int = 1) -> None:
        self._mouse("mouseMoved", x, y)
        for c in range(1, count + 1):
            self._mouse("mousePressed", x, y, button, c, True)
            self._mouse("mouseReleased", x, y, button, c)

    def press_key(self, name: str) -> None:
        key, mods = actions.SHORTCUTS[name] if name in actions.SHORTCUTS else (name, [])
        self.chord(key, mods)

    def chord(self, key: str, mods: list[str]) -> None:
        k, code, vk, text, bits = key_spec(key, mods)
        down: dict[str, Any] = {"type": "keyDown" if text else "rawKeyDown", "key": k, "code": code, "windowsVirtualKeyCode": vk, "modifiers": bits}
        if text:
            down["text"] = text
        self.page.cdp("Input.dispatchKeyEvent", down)
        self.page.cdp("Input.dispatchKeyEvent", {"type": "keyUp", "key": k, "code": code, "windowsVirtualKeyCode": vk, "modifiers": bits})

    def type_text(self, text: str) -> None:
        self.page.cdp("Input.insertText", {"text": text})

    # -------------------------------------------------------------- observe

    def _snapshot(self) -> dict[str, Any]:
        dump = self.js("__axdump()")
        if dump["pid"] != self.pid:
            self.identity.reset()
            self.pid = dump["pid"]
        state = screen_from_json(dump, self.identity, self.apps)
        if d.MENU_COMMANDS and not self.legacy_fill:
            state["menu"] = dump.get("menus") or []
        return state

    def observe(self, screenshot: bool = False) -> dict[str, Any]:
        settling = self.after_input is not None
        self.after_input = None
        if self._pending is not None:
            page, self._pending = self._pending, None
            return page
        if settling:
            time.sleep(0.05)
        state = self._snapshot()
        if settling:
            for _ in range(8):
                time.sleep(0.06)
                again = self._snapshot()
                if again["marker"] == state["marker"]:
                    state = again
                    break
                state = again
        if screenshot:
            state["screenshot"] = self.screenshot(state["view"])
        return state

    def fresh(self, page: dict[str, Any], action: dict[str, Any] | None = None) -> bool:
        current = self._snapshot()
        if action is not None and action["kind"] in ("click", "fill") and type(action.get("node")) is int:
            node = action["node"]
            return (current["pid"] == page["pid"] and current["title"] == page["title"]
                    and node in self.identity.nodes and current["guards"].get(str(node)) == page["guards"].get(str(node))
                    and current["page_key"] == page["page_key"])
        if current["marker"] == page["marker"]:
            return True
        self._pending = current
        return False

    # -------------------------------------------------------------- act

    def act(self, action: dict[str, Any], page: dict[str, Any], text: str | None = None, force: bool = False) -> dict[str, Any]:
        if not force and not self.fresh(page, action):
            raise StaleScreen("Screen changed since this decision. Observe again.")
        kind = action["kind"]
        self.input_log.append({"kind": kind, "label": action.get("label"), "key": action.get("key"), "text": text})
        if kind == "wait":
            time.sleep(0.25)
        elif kind == "scroll":
            at = action.get("at") or {"x": VIEW[0] / 2, "y": VIEW[1] / 2}
            sideways = action.get("axis") == "x"
            self.page.cdp("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": float(at["x"]), "y": float(at["y"]),
                                                       "deltaX": float(action["delta"]) if sideways else 0,
                                                       "deltaY": 0 if sideways else float(action["delta"])})
            time.sleep(0.05)
        elif kind == "key":
            if action.get("combo"):
                key, mods = action["combo"]
                self.chord(key, list(mods))
            else:
                self.press_key(action["key"])
        elif kind == "open_app":
            self.js(f"__openApp({json.dumps(action['app'])})")
        elif kind == "menu":  # AXPress on a menu bar item, menu closed (spacedive/see/menus.py)
            if not self.js(f"__menuPress({json.dumps(action['menu_id'])})"):
                raise StaleScreen("Menu item is gone or disabled. Observe again.")
        elif kind in ("click", "fill", "right_click", "double_click"):
            el = self._el_id(action)
            if kind == "fill":
                if text is None:
                    raise ValueError("TYPE_TEXT needs a value")
                self.fill(el, action, text)
            elif kind == "right_click":
                if not self.js(f"__showMenu({json.dumps(el)})"):
                    raise StaleScreen("Target disappeared. Observe again.")
            else:
                if action.get("offscreen"):  # like AXScrollToVisible on the desktop
                    self.js(f"(() => {{ const e = document.querySelector('[data-axid=\"' + {json.dumps(el)} + '\"]'); "
                            f"if (e) e.scrollIntoView({{block: 'center', inline: 'center'}}); return !!e; }})()")
                    time.sleep(0.05)
                x, y, w, h = self._rect(el)
                self._click(x + w / 2, y + h / 2, count=2 if kind == "double_click" else 1)
        else:
            raise ValueError("Unknown action kind")
        self.after_input = action if kind != "wait" else None
        return {"executed": action["id"]}

    goal_hint = ""
    legacy_fill = False  # True: the old AXSetValue-only typing (the whole value becomes the text)

    def fill(self, el: str, action: dict[str, Any], text: str) -> None:
        """The page twin of spacedive.act.typing.type_into: place the text as planned and check it, else set the whole value."""
        from spacedive.act import typing

        if self.legacy_fill:
            if not self.js(f"__setValue({json.dumps(el)}, {json.dumps(text)})"):
                raise StaleScreen("Field disappeared. Observe again.")
            return
        info = self.js(f"__fieldInfo({json.dumps(el)})")
        if not info:
            raise StaleScreen("Field disappeared. Observe again.")
        p = typing.plan(self.goal_hint, info["role"], info["value"], text, info["sel"])
        if p.mode == "insert":
            span = f", {p.span[0]}, {p.span[1]}" if p.span else ""
            self.js(f"__insert({json.dumps(el)}, {json.dumps(p.text)}, {json.dumps(p.at_end)}{span})")
            after = self.js(f"__fieldInfo({json.dumps(el)})")["value"]
            if typing.landed(info["value"], after, p):
                self.typed_via = "placed"
                return
        whole = p.expect or (info["value"] + p.text)
        self.js(f"__setValue({json.dumps(el)}, {json.dumps(whole)})")
        self.typed_via = "set-value"

    def click_at(self, x: float, y: float, page: dict[str, Any], count: int = 1) -> dict[str, Any]:
        self.input_log.append({"kind": "click_at", "x": x, "y": y})
        self._click(x, y, count=count)
        self.after_input = {"kind": "click"}
        return {"executed": "LOOK_AND_CLICK", "x": x, "y": y}

    def drag(self, action: dict[str, Any], page: dict[str, Any], sink: Any = None) -> dict[str, Any]:
        from spacedive.act import drag as gesture

        x, y, w, h = self._rect(self._el_id(action))
        src = {"x": x, "y": y, "w": w, "h": h}
        if action.get("to_node") is not None:
            tx, ty, tw, th = self._rect(self._el_id({"node": action["to_node"]}))
            end = gesture.drop_point(src, {"x": tx, "y": ty, "w": tw, "h": th}, action.get("mode") or "centre")
        else:
            end = (float(action["to"]["x"]), float(action["to"]["y"]))
        start = gesture.centre(src)
        self.input_log.append({"kind": "drag", "from": start, "to": end})
        self._mouse("mouseMoved", *start)
        self._mouse("mousePressed", *start, pressed=True)
        steps = 14
        for i in range(1, steps + 1):
            t = i / steps
            self._mouse("mouseMoved", start[0] + (end[0] - start[0]) * t, start[1] + (end[1] - start[1]) * t, pressed=True)
        self._mouse("mouseReleased", *end)
        self.after_input = {"kind": "click"}
        return {"executed": "drag", "from": start, "to": end}

    # -------------------------------------------------------------- pixels

    def view(self) -> dict[str, float]:
        return {"x": 0.0, "y": 0.0, "w": float(VIEW[0]), "h": float(VIEW[1])}

    def screenshot(self, view: dict[str, float] | None = None, max_side: int | None = None) -> str:
        return self.page.cdp("Page.captureScreenshot", {"format": "jpeg", "quality": 70})["data"]

    def frame(self, pid: int | None = None) -> Any:
        """The page as a vision Frame (for on-device reading and the image fallback), from memory."""
        from Foundation import NSData  # type: ignore
        import Quartz  # type: ignore

        from spacedive.see import screen as scr

        png = base64.b64decode(self.page.cdp("Page.captureScreenshot", {"format": "png"})["data"])
        src = Quartz.CGImageSourceCreateWithData(NSData.dataWithBytes_length_(png, len(png)), None)
        image = Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)
        return scr.Frame(image=image, bounds={"x": 0.0, "y": 0.0, "w": float(VIEW[0]), "h": float(VIEW[1])},
                         pid=int(pid or self.pid or 0), app="eval", title="")

    def close(self) -> None:
        self.identity.reset()

    def shutdown(self) -> None:
        self.page.close()
