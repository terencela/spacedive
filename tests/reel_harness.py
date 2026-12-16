"""Headless stand-ins for the Mac, so Spacedive's real decision loop runs on fixture pages (tests/reel_pages).

* ``BrowserDesktop``  spacedive.see.desktop.Desktop over one headless Chrome page (agent-browser + CDP). The page's DOM is
  turned into the same AX-like ``Node`` tree Chrome hands macOS Accessibility (button → AXButton, role=row → AXRow,
  text → AXStaticText …) and goes through the real ``build_table``. Clicks, typing, keys, drags and scrolls are CDP
  input events inside the page: nothing reaches the real mouse, keyboard, screen or apps.
* ``install_frames``  the on-device vision cache (spacedive/see/screen.CACHE) captures the page instead of the Mac window,
  so Apple Vision OCR, the 2048 reader and the cloud LOOK fallback see the fixture.
* ``ModelCalls``      records every model request (OpenRouter / Spacedive) the task makes: count, latency, cost.
"""
from __future__ import annotations

import base64
import json
import statistics
import time
from pathlib import Path
from typing import Any

import httpx

from spacedive.evals.browser import CDP_KEYS, BrowserScreen, char_key
from spacedive.see import desktop as dk
from spacedive.see.desktop import Desktop, Identity, Node, StaleScreen, build_table, fingerprint

PAGES = Path(__file__).parent / "reel_pages"
FAKE_PID = 424242  # the "app" in front: the headless page

# Chrome's mapping of web roles to macOS AX roles (the subset the fixtures use).
WALK_JS = r"""(() => {
 const W = window.__reelAX || (window.__reelAX = {ids: new WeakMap(), byId: new Map(), next: 1});
 const idOf = n => { let i = W.ids.get(n); if (!i) { i = W.next++; W.ids.set(n, i); } W.byId.set(i, new WeakRef(n)); return i; };
 const VW = innerWidth, VH = innerHeight, out = [];
 const R = r => [Math.round(r.x * 10) / 10, Math.round(r.y * 10) / 10, Math.round(r.width * 10) / 10, Math.round(r.height * 10) / 10];
 const onScreen = f => f[2] > 0 && f[3] > 0 && f[0] < VW && f[1] < VH && f[0] + f[2] > 0 && f[1] + f[3] > 0;
 const txt = e => (e.innerText || e.textContent || '').replace(/\s+/g, ' ').trim();
 const ROLE = {button: 'AXButton', link: 'AXLink', checkbox: 'AXCheckBox', switch: 'AXCheckBox', radio: 'AXRadioButton', tab: 'AXTab',
   menuitem: 'AXMenuItem', row: 'AXRow', gridcell: 'AXCell', cell: 'AXCell', heading: 'AXHeading', textbox: 'AXTextArea',
   searchbox: 'AXTextField', combobox: 'AXComboBox', img: 'AXImage', list: 'AXList', toolbar: 'AXToolbar', slider: 'AXSlider'};
 function labelOf(e) {
   const a = e.getAttribute('aria-label'); if (a) return a.trim();
   const lb = e.getAttribute('aria-labelledby');
   if (lb) return lb.split(/\s+/).map(i => document.getElementById(i)).filter(Boolean).map(txt).join(' ');
   if (e.id) { const l = document.querySelector(`label[for="${e.id}"]`); if (l) return txt(l); }
   const l = e.closest('label'); return l ? txt(l) : '';
 }
 function roleOf(e) {
   const r = (e.getAttribute('role') || '').toLowerCase();
   if (ROLE[r]) return ROLE[r];
   const t = e.tagName;
   if (e.isContentEditable && (!e.parentElement || !e.parentElement.isContentEditable)) return 'AXTextArea';
   if (t === 'BUTTON') return 'AXButton';
   if (t === 'A' && e.hasAttribute('href')) return 'AXLink';
   if (t === 'INPUT') { const ty = (e.type || 'text').toLowerCase();
     return ty === 'checkbox' ? 'AXCheckBox' : ty === 'radio' ? 'AXRadioButton' : ['button', 'submit', 'reset'].includes(ty) ? 'AXButton'
       : ty === 'range' ? 'AXSlider' : ty === 'hidden' ? null : 'AXTextField'; }
   if (t === 'TEXTAREA') return 'AXTextArea';
   if (t === 'SELECT') return 'AXPopUpButton';
   if (/^H[1-6]$/.test(t)) return 'AXHeading';
   if (t === 'IMG') return 'AXImage';
   if (t === 'UL' || t === 'OL') return 'AXList';
   return 'AXGroup';
 }
 function push(n) { out.push(n); return out.length - 1; }
 function walk(e, parent, depth) {
   if (e.nodeType === 3) {
     const t = e.textContent.replace(/\s+/g, ' ').trim(); if (!t) return;
     const rg = document.createRange(); rg.selectNodeContents(e); const f = R(rg.getBoundingClientRect());
     push({id: idOf(e), role: 'AXStaticText', value: t, frame: f, visible: onScreen(f), parent, depth}); return;
   }
   if (e.nodeType !== 1 || ['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE'].includes(e.tagName)) return;
   if (e.getAttribute('aria-hidden') === 'true') return;
   const cs = getComputedStyle(e); if (cs.display === 'none' || cs.visibility === 'hidden') return;
   const role = roleOf(e); if (!role) return;
   const f = R(e.getBoundingClientRect());
   const n = {id: idOf(e), role, frame: f, visible: onScreen(f) && cs.opacity !== '0', parent, depth,
     enabled: !(e.disabled || e.getAttribute('aria-disabled') === 'true'), focused: document.activeElement === e,
     title: '', desc: '', value: '', placeholder: e.getAttribute('placeholder') || '', help: e.getAttribute('title') || ''};
   const r = (e.getAttribute('role') || '').toLowerCase();
   if (r === 'dialog' || r === 'alertdialog') n.subrole = 'AXApplicationDialog';
   if (r === 'switch') n.subrole = 'AXSwitch';
   let leaf = false;
   if (['AXButton', 'AXLink', 'AXMenuItem', 'AXTab', 'AXCheckBox', 'AXRadioButton', 'AXPopUpButton'].includes(role)) {
     n.title = labelOf(e) || (['AXCheckBox', 'AXRadioButton'].includes(role) ? '' : txt(e)); leaf = true;
     if (role === 'AXCheckBox' || role === 'AXRadioButton') {
       const c = e.getAttribute('aria-checked'); n.value = (c != null ? c === 'true' : !!e.checked) ? '1' : '0'; }
     if (role === 'AXTab') n.selected = e.getAttribute('aria-selected') === 'true';
     if (role === 'AXPopUpButton') n.value = e.value || '';
   } else if (role === 'AXHeading') { n.title = txt(e); leaf = true; }
   else if (role === 'AXTextField' || role === 'AXTextArea' || role === 'AXComboBox') {
     n.editable = true; n.title = labelOf(e); n.value = e.isContentEditable ? (e.innerText || '').replace(/\n$/, '') : (e.value || '');
     if ((e.type || '') === 'search' || r === 'searchbox') n.subrole = 'AXSearchField'; leaf = true;
   } else if (role === 'AXRow' || role === 'AXCell') { n.selected = e.getAttribute('aria-selected') === 'true'; n.desc = e.getAttribute('aria-label') || ''; }
   else if (role === 'AXImage') { n.desc = e.getAttribute('alt') || e.getAttribute('aria-label') || ''; leaf = true; }
   else { n.desc = e.getAttribute('aria-label') || ''; }
   const me = push(n);
   if (!leaf) for (const c of e.childNodes) walk(c, me, depth + 1);
 }
 walk(document.body, -1, 1);
 return {title: document.title, nodes: out, scrollY: scrollY, scrollMax: Math.max(0, document.documentElement.scrollHeight - innerHeight)};
})()"""

ELEMENT_JS = "(() => { const r = (window.__reelAX && window.__reelAX.byId.get(%d)); const e = r && r.deref(); return e || null; })()"


class Page(BrowserScreen):
    """One headless Chrome page (agent-browser session) with JS access."""

    def js(self, expr: str) -> Any:
        res = self.cdp("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
        if res.get("exceptionDetails"):
            raise RuntimeError(f"page js: {res['exceptionDetails'].get('text')} {res['exceptionDetails'].get('exception', {}).get('description', '')[:200]}")
        return (res.get("result") or {}).get("value")

    def find_control(self, pattern: str) -> Any:
        """Like MacScreen.find_control: labelled controls from the same AX-like tree the Agent sees."""
        from spacedive.evals.screen import control_centre

        return control_centre(BrowserDesktop(self).observe()["actions"], pattern)

    def reel_state(self) -> Any:
        return self.js("window.reelState ? window.reelState() : null")

    def title(self) -> str:
        return str(self.js("document.title") or "")

    def png(self) -> bytes:
        return base64.b64decode(self.cdp("Page.captureScreenshot", {"format": "png"})["data"])

    def mouse(self, kind: str, x: float, y: float, buttons: int = 0) -> None:
        p: dict[str, Any] = {"type": kind, "x": float(x), "y": float(y), "button": "left" if kind != "mouseMoved" or buttons else "none",
                             "buttons": buttons}
        if kind in ("mousePressed", "mouseReleased"):
            p["clickCount"] = 1
        self.cdp("Input.dispatchMouseEvent", p)

    def press(self, key: str, modifiers: int = 0) -> None:
        name = {"arrow_up": "up", "arrow_down": "down", "arrow_left": "left", "arrow_right": "right"}.get(key, key)
        spec = CDP_KEYS.get(name) or (char_key(key) if len(key) == 1 else None)
        if spec is None:
            raise ValueError(f"unknown key {key!r}")
        k, code, vk, text = spec
        down: dict[str, Any] = {"type": "keyDown" if text and not modifiers else "rawKeyDown", "key": k, "code": code,
                                "windowsVirtualKeyCode": vk, "modifiers": modifiers}
        if text and not modifiers:
            down["text"] = text
        self.cdp("Input.dispatchKeyEvent", down)
        self.cdp("Input.dispatchKeyEvent", {"type": "keyUp", "key": k, "code": code, "windowsVirtualKeyCode": vk, "modifiers": modifiers})


class CDPSink:
    """spacedive.act.drag.perform's mouse sink, inside the page."""

    def __init__(self, page: Page) -> None:
        self.page = page

    def post(self, kind: str, x: float, y: float) -> None:
        if kind == "move":
            self.page.mouse("mouseMoved", x, y)
        elif kind == "down":
            self.page.mouse("mousePressed", x, y, 1)
        elif kind == "drag":
            self.page.mouse("mouseMoved", x, y, 1)
        elif kind == "up":
            self.page.mouse("mouseReleased", x, y)


class BrowserDesktop(Desktop):
    """The Desktop the Agent drives, over one headless page. Everything above observe/act is Spacedive's own code."""

    def __init__(self, page: Page, app: str = "Google Chrome") -> None:  # noqa: D401  (no AX permission check: no real AX)
        self.page = page
        self.app = app
        self.display = None
        self.owned: set[int] = set()
        self.identity = Identity()
        self.pid = FAKE_PID
        self.apps: list[str] = []  # nothing else to open: the page is the whole world
        self.after_input = None
        self._enabled_ax: set[int] = set()
        self._pending = None
        self.keys: list[str] = []
        self.ignored_keys: list[str] = []

    # -------------------------------------------------------------- observe

    def _tree(self) -> tuple[Node | None, str, list[Node]]:
        data = self.page.js(WALK_JS)
        nodes: list[Node] = []
        for raw in data["nodes"]:
            parent = nodes[raw["parent"]] if raw["parent"] >= 0 else None
            n = Node(el=raw["id"], role=raw["role"], subrole=raw.get("subrole", ""), title=raw.get("title", ""), desc=raw.get("desc", ""),
                     value=raw.get("value", ""), placeholder=raw.get("placeholder", ""), help=raw.get("help", ""), role_desc="",
                     enabled=raw.get("enabled", True), focused=raw.get("focused", False), selected=raw.get("selected"),
                     frame=tuple(raw["frame"]), visible=raw["visible"], depth=raw["depth"], editable=raw.get("editable", False),
                     parent=parent)
            if parent is not None:
                parent.children.append(n)
            nodes.append(n)
        vw, vh = self.page.viewport
        root = Node(el=-1, role="AXWindow", subrole="", title=data["title"], desc="", value="", placeholder="", help="", role_desc="",
                    enabled=True, focused=True, selected=None, frame=(0.0, 0.0, float(vw), float(vh)), visible=True, depth=0)
        web = Node(el=-2, role="AXWebArea", subrole="", title=data["title"], desc="", value="", placeholder="", help="", role_desc="",
                   enabled=True, focused=False, selected=None, frame=(0.0, 0.0, float(vw), float(vh)), visible=True, depth=0, parent=root)
        root.children.append(web)
        for n in nodes:
            if n.parent is None:
                n.parent = web
                web.children.append(n)
        self._scroll = (data["scrollY"], data["scrollMax"])
        return root, data["title"], [n for n in nodes if n.editable]

    def _snapshot(self, screenshot: bool = False) -> dict[str, Any]:
        self.identity.begin()
        root, title, fields = self._tree()
        drag_nodes: list[dict[str, Any]] = []
        acts, words, node_map = build_table(root, [], self.identity, drag_nodes)
        self.identity.commit()
        omitted = max(0, len(acts) - dk.MAX_ACTIONS)
        acts = acts[:dk.MAX_ACTIONS]
        for i, a in enumerate(acts):
            a["id"] = f"e{i + 1}"
        y, ymax = self._scroll
        position = (y / ymax) if ymax > 0 else None
        at = {"x": self.page.viewport[0] / 2, "y": self.page.viewport[1] / 2}
        if position is None or position < 0.999:
            acts.append({"id": "scroll_down", "kind": "scroll", "label": "Scroll down", "delta": dk.SCROLL_PIXELS, "at": at})
        if position is None or position > 0.001:
            acts.append({"id": "scroll_up", "kind": "scroll", "label": "Scroll up", "delta": -dk.SCROLL_PIXELS, "at": at})
        acts.append({"id": "wait", "kind": "wait", "label": "Wait for the screen to update"})
        for key, desc in dk.KEYS.items():
            acts.append({"id": f"key:{key}", "kind": "key", "label": desc, "key": key})
        text = "\n".join(words)[:dk.TEXT_LIMIT]
        page_key = [FAKE_PID, title, [[self.identity.get(n.el), n.value] for n in fields[:60]]]
        guards = {str(a["node"]): self._guard_of(node_map[a["node"]]) for a in [*acts, *drag_nodes] if "node" in a}
        for i, a in enumerate(drag_nodes):
            a["id"] = f"d{i + 1}"
        semantics = [{k: v for k, v in a.items() if k not in ("rect", "at")} for a in acts]
        state = {"app": self.app, "pid": FAKE_PID, "title": title, "url": f"{self.app} · {title}", "text": text, "actions": acts,
                 "drag_nodes": drag_nodes, "marker": [FAKE_PID, title, semantics], "page_key": page_key, "guards": guards,
                 "omitted_actions": omitted, "truncated": False, "visited": len(node_map), "observed_at": time.time()}
        state["fingerprint"] = fingerprint(state)
        state["view"] = self.view()
        if screenshot:
            state["screenshot"] = self.screenshot(state["view"])
        return state

    # -------------------------------------------------------------- freshness

    def fresh(self, page: dict[str, Any], action: dict[str, Any] | None = None) -> bool:
        if action is not None and action["kind"] in ("click", "fill"):
            node = action.get("node")
            if type(node) is not int or node not in self.identity.nodes:
                return False
            now = self._snapshot()
            return now["page_key"] == page["page_key"] and now["guards"].get(str(node)) == page["guards"].get(str(node))
        current = self.observe()
        if current["marker"] == page["marker"]:
            return True
        self._pending = current
        return False

    # -------------------------------------------------------------- execute

    def _dom(self, node: int) -> int:
        """The Agent's node id (spacedive.see.desktop.Identity) → the page's own element id."""
        el = self.identity.nodes.get(node)
        if el is None:
            raise StaleScreen("Target node is gone. Observe again.")
        return int(el)

    def _rect(self, node: int) -> dict[str, float]:
        r = self.page.js(f"(() => {{ const e = {ELEMENT_JS % self._dom(node)}; if (!e || !e.isConnected) return null;"
                         " const r = (e.nodeType === 3 ? (() => { const g = document.createRange(); g.selectNodeContents(e); return g; })() : e).getBoundingClientRect();"
                         " return {x: r.x, y: r.y, w: r.width, h: r.height}; })()")
        if not r or r["w"] <= 0 or r["h"] <= 0:
            raise StaleScreen("Target disappeared. Observe again.")
        return r

    def _hit(self, node: int, x: float, y: float) -> bool:
        return bool(self.page.js(f"(() => {{ const e = {ELEMENT_JS % self._dom(node)}; const h = document.elementFromPoint({x}, {y});"
                                 " if (!e || !h) return false; const el = e.nodeType === 3 ? e.parentElement : e;"
                                 " return h === el || el.contains(h) || h.contains(el); })()"))

    def click(self, x: float, y: float) -> None:
        self.page.mouse("mouseMoved", x, y)
        self.page.mouse("mousePressed", x, y, 1)
        self.page.mouse("mouseReleased", x, y)

    def act(self, action: dict[str, Any], page: dict[str, Any], text: str | None = None, force: bool = False) -> dict[str, Any]:
        if force and action["kind"] not in ("scroll", "wait"):
            raise ValueError("Only scroll and wait may skip the freshness check")
        if not force and not self.fresh(page, action):
            raise StaleScreen("Screen changed since this decision. Observe again.")
        kind = action["kind"]
        if kind == "wait":
            time.sleep(0.25)
        elif kind == "scroll":
            at = action.get("at") or {"x": 640, "y": 400}
            self.page.cdp("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": at["x"], "y": at["y"], "deltaX": 0, "deltaY": action["delta"]})
        elif kind == "key":
            self.press(action["key"])
        elif kind == "open_app":
            raise StaleScreen("No other apps in the headless test")
        elif kind in ("click", "fill"):
            node = action["node"]
            r = self._rect(node)
            x, y = r["x"] + r["w"] / 2, r["y"] + r["h"] / 2
            if kind == "click":
                if not self._hit(node, x, y):
                    raise StaleScreen("Target is covered by another element or window. Observe again.")
                self.click(x, y)
            else:
                if text is None:
                    raise ValueError("TYPE_TEXT needs a value")
                # AXSetValue: the field's whole value becomes `text` (input events fire, like Chrome's AX set value)
                self.page.js(f"(() => {{ const e = {ELEMENT_JS % self._dom(node)}; e.focus();"
                             " if (e.isContentEditable) { const s = getSelection(); s.selectAllChildren(e); } else { e.select && e.select(); } })()")
                if text:
                    self.page.cdp("Input.insertText", {"text": text})
                else:
                    self.page.press("backspace")
        else:
            raise ValueError("Unknown action kind")
        self.after_input = action if kind != "wait" else None
        return {"executed": action["id"]}

    def press(self, key: str) -> None:
        """A key the policy chose (KEYS / multimodal.EXTRA_KEYS / the 2048 player). Browser-chrome keys do nothing here."""
        self.keys.append(key)
        if key == "send_message":
            self.page.press("enter", modifiers=4)  # command-enter
        elif key in ("new_tab", "address_bar"):
            self.ignored_keys.append(key)  # would leave the page; the headless page has no browser chrome
        else:
            self.page.press(key)

    def frontmost_pid(self) -> int:
        return FAKE_PID

    def drag(self, action: dict[str, Any], page: dict[str, Any], sink: Any = None) -> dict[str, Any]:
        from spacedive.act import drag as gesture

        if action.get("node") is None:  # an end read on-device: its observed box (spacedive.see.desktop.Desktop.drag does the same)
            if not action.get("from") or not self.fresh(page):
                raise StaleScreen("Screen changed since this decision. Observe again.")
            src = dict(action["rect"])
        elif not self.fresh(page, {"kind": "click", "node": action["node"]}):
            raise StaleScreen("Screen changed since this decision. Observe again.")
        else:
            src = self._rect(action["node"])
        if action.get("to_node") is not None:
            end = gesture.drop_point(src, self._rect(action["to_node"]), action.get("mode") or "centre")
        elif action.get("to"):
            end = (float(action["to"]["x"]), float(action["to"]["y"]))
        else:
            raise ValueError("A drag needs a target element or point")
        start = gesture.centre(src) if action.get("node") is not None else (float(action["from"]["x"]), float(action["from"]["y"]))
        gesture.perform(start, end, sink=sink or CDPSink(self.page), mark=lambda x, y: None)
        self.after_input = {"kind": "click"}
        self.drags = getattr(self, "drags", []) + [(start, end)]
        return {"executed": "drag", "from": start, "to": end}

    def click_at(self, x: float, y: float, page: dict[str, Any]) -> dict[str, Any]:
        self.click(x, y)
        self.after_input = {"kind": "click"}
        return {"executed": "LOOK_AND_CLICK", "x": x, "y": y}

    def view(self) -> dict[str, float]:
        return {"x": 0.0, "y": 0.0, "w": float(self.page.viewport[0]), "h": float(self.page.viewport[1])}

    def screenshot(self, view: dict[str, float] | None = None, max_side: int | None = None) -> str:  # type: ignore[override]
        from spacedive.see import screen as scr

        img = cgimage(self.page.png())
        return scr.jpeg_b64(img, max_side=max_side or 1280)

    def close(self) -> None:
        self.identity.reset()


# ------------------------------------------------------------------ frames for on-device vision


def cgimage(png: bytes) -> Any:
    import Quartz  # type: ignore
    from Foundation import NSData  # type: ignore

    src = Quartz.CGImageSourceCreateWithData(NSData.dataWithBytes_length_(png, len(png)), None)
    return Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)


def install_frames(monkeypatch: Any, page: Page, app: str = "Google Chrome") -> None:
    """spacedive.see.screen.CACHE captures the headless page (nominal size, 1 px = 1 point) instead of the Mac's front window."""
    from spacedive.see import screen as scr

    def capture(pid: int | None) -> Any:
        t0 = time.perf_counter()
        img = cgimage(page.png())
        vw, vh = page.viewport
        return scr.Frame(image=img, bounds={"x": 0.0, "y": 0.0, "w": float(vw), "h": float(vh)}, pid=FAKE_PID, app=app,
                         title=page.title(), capture_ms=round((time.perf_counter() - t0) * 1000))

    monkeypatch.setattr(scr, "CACHE", scr.FrameCache(capture=capture))


# ------------------------------------------------------------------ model calls


class ModelCalls:
    """Every HTTP request to a model provider while installed: kind, model, latency, tokens, cost (USD)."""

    HOSTS = ("openrouter.ai", "typesafe", "api.openai.com", "generativelanguage")

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def install(self, monkeypatch: Any) -> "ModelCalls":
        orig = httpx.Client.send
        rec = self

        def send(client: httpx.Client, request: httpx.Request, *a: Any, **k: Any) -> httpx.Response:
            if not any(h in str(request.url) for h in rec.HOSTS) or str(request.url).endswith("/api/v1/key"):
                return orig(client, request, *a, **k)
            t0 = time.perf_counter()
            resp = orig(client, request, *a, **k)
            ms = round((time.perf_counter() - t0) * 1000)
            entry: dict[str, Any] = {"url": str(request.url).split("?")[0], "ms": ms, "status": resp.status_code}
            try:
                entry["model"] = json.loads(request.content or b"{}").get("model")
            except ValueError:
                entry["model"] = None
            try:
                resp.read()
                usage = resp.json().get("usage") or {}
            except Exception:  # noqa: BLE001
                usage = {}
            entry["usage"] = usage
            entry["usd"] = _cost(entry["model"], usage)
            rec.calls.append(entry)
            return resp

        monkeypatch.setattr(httpx.Client, "send", send)
        return self

    def summary(self) -> dict[str, Any]:
        return {"calls": len(self.calls), "usd": round(sum(c["usd"] for c in self.calls), 6),
                "by_model": {m: sum(1 for c in self.calls if c["model"] == m) for m in {c["model"] for c in self.calls}},
                "model_ms_p50": statistics.median([c["ms"] for c in self.calls]) if self.calls else 0}


def _cost(model: str | None, usage: dict[str, Any]) -> float:
    if isinstance(usage.get("cost"), (int, float)):
        return float(usage["cost"])
    from spacedive.brain import costs

    if model and ("jev" in model or "typesafe" in model):
        return costs.jev_cost(usage)
    # gpt-6-luna class fallback when the provider gave no cost: $0.10 / $0.40 per 1M (upper bound used for the budget)
    pin = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    pout = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    return (pin * 0.10 + pout * 0.40) / 1e6


def key_usage() -> float | None:
    """The OpenRouter key's total spend so far (USD), from OpenRouter itself. The key is never printed."""
    import os

    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        return None
    try:
        r = httpx.get("https://openrouter.ai/api/v1/key", headers={"Authorization": f"Bearer {key}"}, timeout=10)
        return float(r.json()["data"]["usage"])
    except Exception:  # noqa: BLE001
        return None


def p50(values: list[float]) -> float:
    return round(statistics.median(values), 1) if values else 0.0
