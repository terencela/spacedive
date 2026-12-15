"""BimCraft (getcadcraft/bimcraft, browser edition) as a drawing route — the Spacedive demo target.

Starts BimCraft's dev shell, opens it in a visible Chrome through agent-browser with Spacedive's bridge
(bimcraft_bridge.js: BimCraft's own assistant channel, Settings › Assistants turned on), creates a
building if none is open, and calls BimCraft's assistant tools (walls_add, opening_add, …).
For the product later: IPedrax/BIMCraft (desktop, `bimcraft --control`).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any

from spacedive.routes.browser import parse_snapshot

PORT = int(os.environ.get("BIMCRAFT_PORT", "8765"))
URL = f"http://127.0.0.1:{PORT}/"
SESSION = os.environ.get("BIMCRAFT_SESSION", "bimcraft")
BRIDGE = Path(__file__).with_name("bimcraft_bridge.js")


class BimCraftError(RuntimeError):
    pass


def bimcraft_dir() -> Path:
    return Path(os.environ.get("BIMCRAFT_DIR", Path.home() / "BimCraft"))


def _exe() -> str:
    exe = shutil.which("agent-browser") or str(Path.home() / ".local" / "bin" / "agent-browser")
    if not Path(exe).exists():
        raise BimCraftError("agent-browser not found")
    return exe


def _ab(*args: str, timeout: float = 40, env: dict[str, str] | None = None) -> str:
    r = subprocess.run([_exe(), "--session", SESSION, *args], capture_output=True, text=True, timeout=timeout,
                       env={**os.environ, **(env or {})})
    if r.returncode != 0:
        raise BimCraftError((r.stderr or r.stdout).strip()[:300])
    return r.stdout.strip()


def _eval(js: str, timeout: float = 40) -> Any:
    out = _ab("eval", js, timeout=timeout)
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return out


def server_up() -> bool:
    try:
        with urllib.request.urlopen(URL, timeout=2) as r:
            return r.status == 200
    except OSError:
        return False


def start_server() -> None:
    if server_up():
        return
    d = bimcraft_dir()
    if not (d / "devshell" / "serve.mjs").exists():
        raise BimCraftError(f"BimCraft not found at {d} (set BIMCRAFT_DIR)")
    node = shutil.which("node") or "/opt/homebrew/bin/node"
    subprocess.Popen([node, "devshell/serve.mjs", "--offline", "--port", str(PORT)], cwd=d,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    for _ in range(40):
        if server_up():
            return
        time.sleep(0.25)
    raise BimCraftError("BimCraft dev shell did not start")


def bridge_ready() -> bool:
    try:
        return _eval("!!(window.__jev && window.__jev.ready())", timeout=10) is True
    except (BimCraftError, subprocess.TimeoutExpired):
        return False


def open_browser() -> None:
    """Visible Chrome with Spacedive's bridge injected before BimCraft loads."""
    if bridge_ready():
        return
    try:
        _ab("close", timeout=15)
    except (BimCraftError, subprocess.TimeoutExpired):
        pass
    _ab("--headed", "open", URL, timeout=120, env={"AGENT_BROWSER_INIT_SCRIPTS": str(BRIDGE)})
    for _ in range(60):
        if bridge_ready():
            return
        time.sleep(0.5)
    raise BimCraftError("BimCraft opened but its assistant channel did not connect")


_rid = 0


def rpc(method: str, params: dict[str, Any] | None = None, timeout_ms: int = 20000) -> dict[str, Any]:
    global _rid
    _rid += 1
    msg = json.dumps({"jsonrpc": "2.0", "id": _rid, "method": method, "params": params or {}})
    js = f"window.__jev.call({msg}, {timeout_ms}).then(a => JSON.stringify(a))"
    out = _eval(js, timeout=timeout_ms / 1000 + 15)
    ans = json.loads(out) if isinstance(out, str) else out
    if not isinstance(ans, dict):
        raise BimCraftError(f"unexpected answer: {str(ans)[:200]}")
    if "error" in ans:
        raise BimCraftError(str(ans["error"].get("message", ans["error"])))
    return ans


def connect() -> None:
    if _eval("!!window.__jevInit", timeout=10) is not True:
        rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "Spacedive", "version": "0.1"}})
        _eval("window.__jevInit = true", timeout=10)


def call(tool: str, args: dict[str, Any] | None = None) -> str:
    """One BimCraft tool. Returns its text; raises BimCraftError on a tool error."""
    res = rpc("tools/call", {"name": tool, "arguments": args or {}}).get("result") or {}
    text = "\n".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
    if res.get("isError"):
        raise BimCraftError(text or f"{tool} failed")
    return text


def tools() -> list[dict[str, Any]]:
    return (rpc("tools/list").get("result") or {}).get("tools", [])


def ensure_model(name: str = "Spacedive Demo", levels: int = 1, level_height: str = "3000 mm") -> None:
    """Open a new building if BimCraft has no model yet (fills BimCraft's own 'Start a new building' form)."""
    try:
        call("model_describe")
        return
    except BimCraftError as e:
        if "No IFC model is open" not in str(e):
            raise
    els = parse_snapshot(_ab("snapshot", "-i"))
    if not any(e.role == "button" and e.name == "Create" for e in els):  # the form may already be open
        new = next((e for e in els if e.role == "button" and e.name == "New building"), None)
        if new is None:
            raise BimCraftError("No 'New building' button on the page")
        _ab("click", f"@{new.ref}")
    for _ in range(20):
        els = parse_snapshot(_ab("snapshot", "-i"))
        if any(e.role == "button" and e.name == "Create" for e in els):
            break
        time.sleep(0.3)

    def ref(role: str, starts: str) -> str:
        el = next((e for e in els if e.role == role and e.name.startswith(starts)), None)
        if el is None:
            raise BimCraftError(f"New building form: no {role} '{starts}'")
        return f"@{el.ref}"

    _ab("fill", ref("textbox", "Building name"), name)
    _ab("fill", ref("spinbutton", "Levels"), str(levels))
    _ab("fill", ref("textbox", "Level height"), level_height)
    _ab("click", ref("button", "Create"))
    for _ in range(40):
        try:
            call("model_describe")
            return
        except BimCraftError as e:
            if "middle of opening" not in str(e) and "No IFC model" not in str(e):
                raise
        time.sleep(0.5)
    raise BimCraftError("The new building did not open")


SELECTION_POINTS_JS = """(() => {
  const v = [...document.querySelectorAll('canvas')].map(c => c.viewer).find(Boolean);
  if (!v) return JSON.stringify({pts: []});
  const pts = [];
  for (const k of v.selection) {
    const bb = v.keyBounds([k]); if (!bb) continue;
    const p = v.project(bb.min.map((m, i) => (m + bb.max[i]) / 2)); if (!p) continue;
    pts.push([p.x, p.y]);
  }
  return JSON.stringify({pts, win: {sx: window.screenX, sy: window.screenY, oh: window.outerHeight, ih: window.innerHeight}});
})()"""


def screen_points(js_result: Any) -> list[tuple[float, float]]:
    """Page positions of the selected elements → Mac screen positions (top-left origin), for the buddy."""
    data = json.loads(js_result) if isinstance(js_result, str) else js_result
    win = data.get("win") or {}
    ox = float(win.get("sx", 0))
    oy = float(win.get("sy", 0)) + max(0.0, float(win.get("oh", 0)) - float(win.get("ih", 0)))  # window top + browser toolbar
    return [(ox + x, oy + y) for x, y in data.get("pts", [])]


def selected_screen_points() -> list[tuple[float, float]]:
    return screen_points(_eval(SELECTION_POINTS_JS, timeout=20))


def start() -> None:
    """Everything needed before Spacedive can draw: server, browser, channel, a model."""
    start_server()
    open_browser()
    connect()
    ensure_model()


if __name__ == "__main__":
    start()
    print("BimCraft ready:", URL)
