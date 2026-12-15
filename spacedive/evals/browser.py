"""A headless browser page as a `Screen`: agent-browser starts Chrome and opens the page; screenshots, mouse and
keys go straight to the page over the Chrome DevTools Protocol (one local websocket, ~1 ms per event).

Why not agent-browser's own `press` / `keyboard type`: in 0.33.1 one `press 7` reached the page as hundreds of
repeated keydown events (measured on tests/canvas_pages/sudoku.html), which breaks any game or puzzle.

Used for tests (real screenshots, real clicks and drags in a page, nothing on the user's screen) and for web
canvases. The viewport is set to device scale 1, so screenshot pixels = CSS pixels = the coordinates we click.
"""
from __future__ import annotations

import base64
import itertools
import json
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlparse

from spacedive.evals.screen import KEY_NAMES, Point, Region, Screen, Shot, interpolate

# name → (key, code, windowsVirtualKeyCode, text)
CDP_KEYS = {
    "right": ("ArrowRight", "ArrowRight", 39, ""), "left": ("ArrowLeft", "ArrowLeft", 37, ""), "up": ("ArrowUp", "ArrowUp", 38, ""),
    "down": ("ArrowDown", "ArrowDown", 40, ""), "enter": ("Enter", "Enter", 13, "\r"), "tab": ("Tab", "Tab", 9, ""),
    "escape": ("Escape", "Escape", 27, ""), "backspace": ("Backspace", "Backspace", 8, ""), "space": (" ", "Space", 32, " "),
}


def agent_browser() -> str | None:
    p = shutil.which("agent-browser") or str(Path.home() / ".local/bin/agent-browser")
    return p if p and Path(p).exists() else None


def char_key(ch: str) -> tuple[str, str, int, str]:
    if ch.isdigit():
        return ch, f"Digit{ch}", ord(ch), ch
    if ch.isalpha() and ch.isascii():
        return ch, f"Key{ch.upper()}", ord(ch.upper()), ch
    if ch == " ":
        return CDP_KEYS["space"]
    if ch == "\n":
        return CDP_KEYS["enter"]
    return ch, "", 0, ch


class CDP:
    """A minimal synchronous CDP client for one page target."""

    def __init__(self, ws_url: str) -> None:
        from websockets.sync.client import connect

        self.ws = connect(ws_url, max_size=64 * 1024 * 1024, open_timeout=10)
        self.ids = itertools.count(1)
        self.lock = threading.Lock()

    def send(self, method: str, params: dict[str, Any] | None = None, timeout: float = 30.0) -> dict[str, Any]:
        with self.lock:
            i = next(self.ids)
            self.ws.send(json.dumps({"id": i, "method": method, "params": params or {}}))
            while True:
                msg = json.loads(self.ws.recv(timeout=timeout))
                if msg.get("id") == i:
                    if "error" in msg:
                        raise RuntimeError(f"CDP {method}: {msg['error'].get('message')}")
                    return msg.get("result") or {}

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:  # noqa: BLE001
            pass


class BrowserScreen(Screen):
    name = "browser"

    def __init__(self, url: str | None = None, *, session: str = "spacedive-canvas", viewport: tuple[int, int] = (1280, 800),
                 drag_step: float = 5.0, exe: str | None = None, timeout: float = 30.0) -> None:
        self.exe = exe or agent_browser()
        if not self.exe:
            raise RuntimeError("agent-browser is not installed (npm install -g agent-browser && agent-browser install)")
        self.session = session
        self.viewport = viewport
        self.drag_step = drag_step
        self.timeout = timeout
        self._opened = False
        self._cdp: CDP | None = None
        self.url = ""
        if url:
            self.open(url)

    # ------------------------------------------------------------ plumbing

    def _ab(self, *args: str) -> str:
        env = {**os.environ, "AGENT_BROWSER_SESSION": self.session}
        r = subprocess.run([self.exe, *args], capture_output=True, text=True, timeout=self.timeout, env=env)
        if r.returncode != 0:
            raise RuntimeError(f"agent-browser {args[0]}: {(r.stderr or r.stdout).strip()[:300]}")
        return r.stdout

    def open(self, url: str) -> None:
        self._ab("open", url)
        self._ab("set", "viewport", str(self.viewport[0]), str(self.viewport[1]), "1")
        self._opened = True
        self.url = url
        if self._cdp is None:
            self._connect()

    def _connect(self) -> None:
        import httpx

        browser_ws = self._ab("get", "cdp-url").strip().splitlines()[-1]
        u = urlparse(browser_ws)
        pages = [t for t in httpx.get(f"http://{u.hostname}:{u.port}/json/list", timeout=5).json() if t.get("type") == "page"]
        if not pages:
            raise RuntimeError("no browser page to attach to")
        page = next((t for t in pages if self.url and t.get("url", "").split("?")[0] == self.url.split("?")[0]), pages[0])
        self._cdp = CDP(page["webSocketDebuggerUrl"])

    def cdp(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._cdp is None:
            self._connect()
        assert self._cdp is not None
        return self._cdp.send(method, params, self.timeout)

    def text(self, selector: str) -> str:
        return self._ab("get", "text", selector).strip()

    def state(self, selector: str = "#state") -> Any:
        """The page's own JSON state (test pages write it into #state)."""
        return json.loads(self.text(selector))

    # ------------------------------------------------------------ Screen

    def bounds(self) -> Region:
        return 0.0, 0.0, float(self.viewport[0]), float(self.viewport[1])

    def screenshot(self, region: Region | None = None) -> Shot:
        data = base64.b64decode(self.cdp("Page.captureScreenshot", {"format": "png"})["data"])
        shot = Shot(data, self.bounds())
        if region is None:
            return shot
        x0, y0 = shot.to_px(region[0], region[1])
        x1, y1 = shot.to_px(region[0] + region[2], region[1] + region[3])
        return Shot.from_image(shot.image.crop((round(x0), round(y0), round(x1), round(y1))), region)

    def _mouse(self, kind: str, x: float, y: float, pressed: bool = False) -> None:
        p: dict[str, Any] = {"type": kind, "x": float(x), "y": float(y), "button": "left" if kind != "mouseMoved" or pressed else "none",
                             "buttons": 1 if pressed else 0}
        if kind in ("mousePressed", "mouseReleased"):
            p["clickCount"] = 1
        self.cdp("Input.dispatchMouseEvent", p)

    def click(self, x: float, y: float) -> None:
        self._mouse("mouseMoved", x, y)
        self._mouse("mousePressed", x, y, True)
        self._mouse("mouseReleased", x, y)

    def drag(self, path: Sequence[Point]) -> None:
        pts = interpolate(path, self.drag_step)
        if not pts:
            return
        self._mouse("mouseMoved", *pts[0])
        self._mouse("mousePressed", *pts[0], True)
        for x, y in pts[1:]:
            self._mouse("mouseMoved", x, y, True)
        self._mouse("mouseReleased", *pts[-1])

    def _keypress(self, key: str, code: str, vk: int, text: str) -> None:
        down: dict[str, Any] = {"type": "keyDown" if text else "rawKeyDown", "key": key, "code": code, "windowsVirtualKeyCode": vk}
        if text:
            down["text"] = text
        self.cdp("Input.dispatchKeyEvent", down)
        self.cdp("Input.dispatchKeyEvent", {"type": "keyUp", "key": key, "code": code, "windowsVirtualKeyCode": vk})

    def type(self, text: str) -> None:
        for ch in text:
            self._keypress(*char_key(ch))

    def key(self, k: str, times: int = 1) -> None:
        name = KEY_NAMES.get(k.lower(), k.lower())
        spec = CDP_KEYS.get(name) or (char_key(k) if len(k) == 1 else None)
        if spec is None:
            raise ValueError(f"unknown key {k!r}")
        for _ in range(max(1, times)):
            self._keypress(*spec)

    def close(self) -> None:
        if self._cdp is not None:
            self._cdp.close()
            self._cdp = None
        if self._opened:
            try:
                self._ab("close")
            except Exception:  # noqa: BLE001
                pass
            self._opened = False
