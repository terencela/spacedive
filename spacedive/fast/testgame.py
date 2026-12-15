"""A fake game on a fake screen: a headless Chromium page that keys are sent to over CDP.

Used by tests and scripts/bench_fast.py to prove the whole path (spoken text -> key events ->
a game that moves) without touching this Mac's real keyboard, mouse, focus or windows.
Headless Chromium draws nothing on screen. Needs a Playwright Chromium in ~/Library/Caches/ms-playwright
(or CHROME_HEADLESS=/path/to/binary) and the `websockets` package.
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from spacedive.fast.keys import Key

GAME_HTML = """<!doctype html><meta charset=utf-8><title>fake game</title>
<body style="margin:0;background:#111"><canvas id=c width=270 height=270></canvas>
<script>
window.state = {x: 4, y: 4, jumps: 0, enters: 0, escapes: 0, tabs: 0, pages: 0, undo: 0, w: 0, holds: {}, log: []};
const down = {};
const moves = {ArrowUp: [0,-1], ArrowDown: [0,1], ArrowLeft: [-1,0], ArrowRight: [1,0], KeyW: [0,-1], KeyA: [-1,0], KeyS: [0,1], KeyD: [1,0]};
addEventListener('keydown', e => {
  const s = window.state;
  s.log.push(['down', e.code, performance.now(), e.metaKey]);
  if (e.repeat) return;
  down[e.code] = performance.now();
  if (e.code === 'KeyZ' && e.metaKey) { s.undo++; return; }
  if (moves[e.code]) { s.x = Math.max(0, Math.min(8, s.x + moves[e.code][0])); s.y = Math.max(0, Math.min(8, s.y + moves[e.code][1])); }
  if (e.code === 'KeyW') s.w++;
  if (e.code === 'Space') s.jumps++;
  if (e.code === 'Enter') s.enters++;
  if (e.code === 'Escape') s.escapes++;
  if (e.code === 'Tab') { s.tabs++; e.preventDefault(); }
  if (e.code === 'PageDown' || e.code === 'PageUp') s.pages++;
  draw();
});
addEventListener('keyup', e => {
  const s = window.state;
  s.log.push(['up', e.code, performance.now()]);
  if (down[e.code] !== undefined) { (s.holds[e.code] = s.holds[e.code] || []).push(performance.now() - down[e.code]); delete down[e.code]; }
});
function draw() {
  const g = document.getElementById('c').getContext('2d');
  g.fillStyle = '#111'; g.fillRect(0, 0, 270, 270);
  g.fillStyle = '#e8e2d4'; g.fillRect(window.state.x * 30 + 5, window.state.y * 30 + 5, 20, 20);
}
draw();
</script>"""

# Key.name -> (DOM key, DOM code, Windows virtual key code)
_DOM: dict[str, tuple[str, str, int]] = {
    "up": ("ArrowUp", "ArrowUp", 38), "down": ("ArrowDown", "ArrowDown", 40), "left": ("ArrowLeft", "ArrowLeft", 37),
    "right": ("ArrowRight", "ArrowRight", 39), "space": (" ", "Space", 32), "enter": ("Enter", "Enter", 13),
    "escape": ("Escape", "Escape", 27), "tab": ("Tab", "Tab", 9), "page_down": ("PageDown", "PageDown", 34),
    "page_up": ("PageUp", "PageUp", 33), "backspace": ("Backspace", "Backspace", 8), "delete": ("Delete", "Delete", 46),
    "home": ("Home", "Home", 36), "end": ("End", "End", 35),
}


def _dom(k: Key) -> tuple[str, str, int, int]:
    main = k.name.split("+")[-1]
    mods = 0
    if k.flags & 0x80000:
        mods |= 1
    if k.flags & 0x40000:
        mods |= 2
    if k.flags & 0x100000:
        mods |= 4
    if k.flags & 0x20000:
        mods |= 8
    if main in _DOM:
        key, code, vk = _DOM[main]
    elif len(main) == 1 and main.isalpha():
        key, code, vk = main, f"Key{main.upper()}", ord(main.upper())
    elif len(main) == 1 and main.isdigit():
        key, code, vk = main, f"Digit{main}", ord(main)
    elif main.startswith("f") and main[1:].isdigit():
        key, code, vk = main.upper(), main.upper(), 111 + int(main[1:])
    else:
        raise ValueError(f"no DOM key for {k.name}")
    return key, code, vk, mods


def find_headless() -> str | None:
    env = os.environ.get("CHROME_HEADLESS")
    if env and Path(env).exists():
        return env
    base = Path.home() / "Library" / "Caches" / "ms-playwright"
    hits = sorted(glob.glob(str(base / "chromium_headless_shell-*" / "chrome-*" / "*headless*shell")), reverse=True)
    hits = [h for h in hits if os.access(h, os.X_OK) and not h.endswith(".pak")]
    return hits[0] if hits else None


class FakeGame:
    """Start a headless browser with the fake game; .sink() sends key events into it; .state() reads it back."""

    def __init__(self) -> None:
        from websockets.sync.client import connect

        binary = find_headless()
        if binary is None:
            raise RuntimeError("no headless Chromium found")
        self.tmp = tempfile.mkdtemp(prefix="spacedive-fakegame-")
        page = Path(self.tmp) / "game.html"
        page.write_text(GAME_HTML)
        self.proc = subprocess.Popen(
            [binary, "--headless", "--remote-debugging-port=0", f"--user-data-dir={self.tmp}/profile", "--no-first-run",
             "--no-default-browser-check", "--disable-gpu", page.as_uri()],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        port_file = Path(self.tmp) / "profile" / "DevToolsActivePort"
        deadline = time.monotonic() + 15
        while not port_file.exists():
            if time.monotonic() > deadline or self.proc.poll() is not None:
                self.close()
                raise RuntimeError("headless Chromium did not start")
            time.sleep(0.05)
        time.sleep(0.05)
        port = int(port_file.read_text().split()[0])
        import httpx

        ws_url = ""
        while time.monotonic() < deadline:
            pages = [t for t in httpx.get(f"http://127.0.0.1:{port}/json/list", timeout=2).json() if t.get("type") == "page"]
            if pages:
                ws_url = pages[0]["webSocketDebuggerUrl"]
                break
            time.sleep(0.05)
        self.ws = connect(ws_url, max_size=None, open_timeout=10)
        self._id = 0
        self._lock = threading.Lock()
        while not self.eval("typeof window.state === 'object'"):
            time.sleep(0.05)
        self.sent: list[tuple[float, str, str]] = []

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            self._id += 1
            mid = self._id
            self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
            while True:
                msg = json.loads(self.ws.recv(timeout=10))
                if msg.get("id") == mid:
                    if "error" in msg:
                        raise RuntimeError(msg["error"])
                    return msg.get("result", {})

    def eval(self, js: str) -> Any:
        r = self.call("Runtime.evaluate", {"expression": js, "returnByValue": True})
        return r.get("result", {}).get("value")

    def state(self) -> dict[str, Any]:
        return self.eval("JSON.parse(JSON.stringify(window.state))")

    def sink(self) -> "CDPSink":
        return CDPSink(self)

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:  # noqa: BLE001
            pass
        if getattr(self, "proc", None) is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        shutil.rmtree(self.tmp, ignore_errors=True)


class CDPSink:
    """A key sink that types into the fake game page (same interface as QuartzSink)."""

    def __init__(self, game: FakeGame) -> None:
        self.game = game
        self.events: list[tuple[float, str, str]] = []

    def _send(self, k: Key, kind: str) -> None:
        key, code, vk, mods = _dom(k)
        params: dict[str, Any] = {"type": "keyDown" if kind == "down" else "keyUp", "key": key, "code": code,
                                  "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": k.code, "modifiers": mods}
        if kind == "down" and len(key) == 1 and not mods & 6:
            params["text"] = key
        self.events.append((time.perf_counter(), kind, k.name))
        self.game.call("Input.dispatchKeyEvent", params)

    def down(self, k: Key) -> None:
        self._send(k, "down")

    def up(self, k: Key) -> None:
        self._send(k, "up")
