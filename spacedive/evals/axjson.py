"""An AX tree written as JSON → the observed screen, built by the desktop's own code (spacedive/see/desktop.py).

JSON node: {"id", "role", "subrole", "title", "desc", "value", "placeholder", "help", "role_desc", "enabled",
"focused", "selected", "frame": [x, y, w, h], "scroll": 0..1 (scroll areas), "editable" (combo boxes),
"children": [...]}. Missing keys mean what an absent AX attribute means. The walk below mirrors
``desktop.Walker.walk`` (skip roles, clipping, scroll areas, text fields); the table, controls, guards and
fingerprint come from ``desktop.assemble_state`` itself.
"""
from __future__ import annotations

from typing import Any

from spacedive.see import desktop as d


class JsonWalker:
    def __init__(self) -> None:
        self.visited = 0
        self.truncated = False
        self.scroll_areas: list[tuple[d.Node, float | None]] = []
        self.text_fields: list[d.Node] = []
        self.offscreen: list[d.Node] = []
        self.off_budget = d.OFFSCREEN_BUDGET

    def walk(self, nd: dict[str, Any], depth: int, clip: tuple[float, float, float, float] | None,
             parent: d.Node | None, off: bool = False) -> d.Node | None:
        if self.visited >= d.MAX_NODES or depth > d.MAX_DEPTH:
            self.truncated = True
            return None
        if off:
            if self.off_budget <= 0:
                return None
            self.off_budget -= 1
        self.visited += 1
        role = str(nd.get("role") or "AXGroup")
        if role in d.SKIP_ROLES and not d.walk_role_ok(role, nd.get("selected")):
            return None
        f = nd.get("frame")
        frame = (float(f[0]), float(f[1]), float(f[2]), float(f[3])) if f else None
        visible = False
        if frame and frame[2] > 0 and frame[3] > 0:
            cx, cy = frame[0] + frame[2] / 2, frame[1] + frame[3] / 2
            visible = not off and d._inside(clip, cx, cy)
            if not visible and clip is not None and not off:
                inter = d._intersect(clip, frame)
                if inter[2] <= 0 or inter[3] <= 0:
                    if self.off_budget <= 0:
                        return None
                    off = True
        enabled = nd.get("enabled")
        node = d.Node(
            el=str(nd.get("id") or id(nd)), role=role, subrole=str(nd.get("subrole") or ""), title=str(nd.get("title") or "")[:200],
            desc=str(nd.get("desc") or "")[:200], value=str(nd.get("value") or "")[:200], placeholder=str(nd.get("placeholder") or "")[:200],
            help=str(nd.get("help") or "")[:80], role_desc=str(nd.get("role_desc") or "")[:40],
            enabled=True if enabled is None else bool(enabled), focused=bool(nd.get("focused")),
            selected=nd.get("selected") if nd.get("selected") is None else bool(nd.get("selected")),
            frame=frame, visible=visible, depth=depth, parent=parent,
        )
        if node.subrole == d.SECURE:
            node.value = ""  # the same as the live walk: a password field's text is never read
        node.shortcut = str(nd.get("shortcut") or "")  # type: ignore[attr-defined]  (menu item key equivalent, e.g. ⇧⌘N)
        if role == "AXScrollArea" and visible:
            self.scroll_areas.append((node, nd.get("scroll")))
        node.editable = role in d.FILL_ROLES or (role == "AXComboBox" and visible and bool(nd.get("editable")))
        if node.editable and visible and node.subrole != "AXSecureTextField":
            self.text_fields.append(node)
        if off:
            node.off = True
            d.note_offscreen(self, node)
        child_clip = clip
        if role in d.CONTAINER_CLIP_ROLES and frame and frame[2] > 0 and frame[3] > 0 and not off:
            child_clip = d._intersect(clip, frame)
        if d.walk_children_ok(role, node.selected):
            for c in nd.get("children") or []:
                n = self.walk(c, depth + 1, child_clip, node, off)
                if n is not None:
                    node.children.append(n)
        return node


def screen_from_json(dump: dict[str, Any], identity: d.Identity, apps: list[str]) -> dict[str, Any]:
    """dump = {"app", "pid", "title", "window": tree, "extra": [open menus / dialogs], "menubar": tree,
    "view": {x, y, w, h}}."""
    identity.begin()
    view = dump.get("view") or {"x": 0, "y": 0, "w": 1280, "h": 800}
    clip = (view["x"], view["y"], view["w"], view["h"])
    w = JsonWalker()
    root = w.walk(dump["window"], 0, clip, None) if dump.get("window") else None
    extra: list[d.Node] = []
    for t in dump.get("extra") or []:
        n = w.walk(t, 0, clip, None)
        if n is not None:
            extra.append(n)
    if dump.get("menubar") and d.MENU_BAR:
        n = w.walk(dump["menubar"], 0, None, None)
        if n is not None:
            extra.append(n)
    title = str(dump.get("title") or (root.title if root else ""))
    scroll: tuple[dict[str, float] | None, float | None] = (None, None)
    if root is not None:
        best = max(w.scroll_areas, key=lambda t: t[0].frame[2] * t[0].frame[3], default=None)  # type: ignore[index]
        node, position = best if best else (root, None)
        if node.frame is not None:
            f = node.frame
            scroll = ({"x": f[0] + f[2] / 2, "y": f[1] + f[3] / 2}, position if best else None)
    pid = int(dump.get("pid") or 4242)
    name = str(dump.get("app") or "App")
    state = d.assemble_state(
        name, pid, title, root, extra, identity, apps, scroll,
        page_key=lambda: [pid, title, [[identity.get(n.el), n.value] for n in w.text_fields[:60]]],
        guard_of=d.Desktop._guard_of, truncated=w.truncated, visited=w.visited, offscreen=w.offscreen)
    state["view"] = dict(view)
    return state
