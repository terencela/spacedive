"""Observed actions on the macOS desktop through the Accessibility (AX) tree.

What the agent sees and does on the desktop:

* ``Desktop.observe()`` reads the frontmost application's focused window in one bounded walk
  and returns an indexed table of visible controls (role, label, current value, state), the
  visible text, freshness markers, and per-node guards. Every control keeps a code-owned
  identity: a small integer that maps to the actual ``AXUIElement`` reference, never a
  model-produced selector, coordinate, or script.
* ``Desktop.fresh()`` compares the semantic state again immediately before input. Clicks and
  typing use a scoped guard (the target's own state plus the window key: app, window title,
  every observed field value); scroll, wait, DONE and BLOCKED compare the whole control table.
* ``Desktop.act()`` for click/fill calls the accessibility helper (``macos_control`` →
  ``axhelper.mac.actions``): ``AXPress`` and ``AXUIElementSetAttributeValue`` / ``type_into``.
  Scroll/key still use local primitives. Mutations are never retried.

Nothing here talks to a model. Decision loop is ``agent.py`` / ``policy.py``.
"""
from __future__ import annotations
from spacedive.act.synth import post as synth_post  # tagged, held keys/buttons tracked (spacedive/act/synth.py)

import hashlib
import json
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import ApplicationServices as AS  # type: ignore
import Quartz  # type: ignore
from AppKit import NSWorkspace  # type: ignore

from spacedive.act import actions, mouse

# ------------------------------------------------------------------ constants

MAX_ACTIONS = 250          # candidates retained; truncated candidates cannot be selected
MAX_NODES = 3500           # AX elements visited per snapshot
MAX_DEPTH = 60
WALK_BUDGET_S = 0.9        # wall-clock cap for one snapshot
TEXT_LIMIT = 6000
SCROLL_PIXELS = 560
SETTLE_MAX_S = 2.0          # post-action: wait up to this long for two agreeing snapshots
SETTLE_STEP_S = 0.15
WAIT_WAKE = {"app", "window", "dialog", "menu", "loaded", "closed", "layout", "focus"}  # a WAIT ends on these

CLICK_ROLES = {
    "AXButton", "AXCheckBox", "AXRadioButton", "AXMenuItem", "AXMenuBarItem", "AXMenuButton",
    "AXPopUpButton", "AXLink", "AXDisclosureTriangle", "AXComboBox", "AXTab", "AXCell", "AXRow",
    "AXDockItem", "AXSwitch", "AXToggle",
}
FILL_ROLES = {"AXTextField", "AXTextArea", "AXSearchField"}
TEXT_ROLES = {"AXStaticText", "AXHeading"}
SECURE = "AXSecureTextField"
SKIP_ROLES = {"AXMenuBar", "AXUnknown", "AXSplitter", "AXGrowArea", "AXScrollBar", "AXValueIndicator"}
CONTAINER_CLIP_ROLES = {"AXWindow", "AXScrollArea", "AXSheet", "AXDrawer", "AXPopover", "AXWebArea"}
DIALOG_SUBROLES = {"AXDialog", "AXSystemDialog", "AXFloatingWindow",
                   "AXApplicationDialog", "AXApplicationAlertDialog"}  # last two: web role=dialog / alertdialog (WebKit, Chromium)
# Open popups: what a click just opened (context menu, dropdown list, listbox). Their text items are clickable options.
POPUP_ROLES = {"AXMenu"}
POPUP_DESCS = {"menu", "context menu", "pop-up menu", "popup menu", "list box", "listbox", "menu list"}
OPTION_DESCS = {"option", "menu item", "list box option"}
OFFSCREEN_BUDGET = 240      # extra AX elements read below the fold / outside a scroller, to find a named item there
OFFSCREEN_MAX = 120         # kept per snapshot (state["offscreen"]); never in the action table or the fingerprint
BROWSERS = {"google chrome", "safari", "arc", "firefox", "brave browser", "microsoft edge", "chromium", "opera", "vivaldi"}

ATTRS = [
    "AXRole", "AXSubrole", "AXTitle", "AXDescription", "AXValue", "AXPlaceholderValue", "AXHelp",
    "AXEnabled", "AXFocused", "AXSelected", "AXPosition", "AXSize", "AXChildren", "AXVisibleRows",
    "AXVisibleChildren", "AXRoleDescription",
]
GUARD_ATTRS = ["AXRole", "AXTitle", "AXDescription", "AXValue", "AXEnabled", "AXSelected", "AXPosition", "AXSize"]

MENU_BAR = False  # walk the app's menu bar (top-level titles; the items of an open menu)
MENU_COMMANDS = os.environ.get("SPACEDIVE_MENUS", "on").lower() not in ("0", "off", "no", "false")  # spacedive/see/menus.py


def walk_role_ok(role: str, selected: bool | None) -> bool:
    """A role in SKIP_ROLES that is walked anyway."""
    return False


def walk_children_ok(role: str, selected: bool | None) -> bool:
    """Whether a node's children are walked."""
    return True


# Keys the policy may press. Small on purpose: everything else is a CLICK on a visible control.
KEYS: dict[str, str] = {
    "enter": "press enter / return: submit the focused field, confirm the default button, open the selected item",
    "escape": "press escape: dismiss a menu, popup, dialog, or autocomplete list",
    "tab": "press tab: move keyboard focus to the next control",
    "arrow_down": "press the down arrow: move to the next suggestion, row, or menu item",
    "arrow_up": "press the up arrow: move to the previous suggestion, row, or menu item",
    "backspace": "press backspace: delete the character before the caret",
    "send_message": "press command-enter: send the message or submit the form in chat and mail apps",
    "new_tab": "press command-T: open a new, empty browser tab (use this before navigating when the current tab shows the user's own unrelated page)",
    "address_bar": "press command-L: focus the browser address bar so a URL or search can be typed",
    # Shortcuts every Mac app shares. App-specific ones come with the app's own menu commands (MENU).
    "arrow_left": "press the left arrow: move left (text caret, games, sliders, timelines)",
    "arrow_right": "press the right arrow: move right (text caret, games, sliders, timelines)",
    "space": "press space: play/pause media, toggle the focused checkbox, jump in games, Quick Look in Finder",
    "copy": "press command-C: copy the selected text or item to the clipboard",
    "paste": "press command-V: paste the clipboard at the caret or into the selected place",
    "cut": "press command-X: cut the selected text or item",
    "undo": "press command-Z: undo the last change (recover from a wrong step)",
    "select_all": "press command-A: select all text in the focused field, or all items",
    "save": "press command-S: save the document",
    "find": "press command-F: find or search in this window",
    "new": "press command-N: new document, note, message or window",
    "close_tab_or_window": "press command-W: close the tab or window",
    "help_search": "press shift-command-/: open the Help menu search to find any menu command by name",
    "open_file": "press command-O: open a file or document in this app",
    "settings": "press command-comma: open this app's settings / preferences",
}


def _num(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _range_bounds(el: Any, start: int, length: int) -> dict[str, float] | None:
    """Screen rect of characters [start, start+length) of a text element (AXBoundsForRange), or None."""
    try:
        rng = AS.AXValueCreate(AS.kAXValueCFRangeType, (start, length))
        err, val = AS.AXUIElementCopyParameterizedAttributeValue(el, "AXBoundsForRange", rng, None)
        if err != 0 or val is None:
            return None
        ok, r = AS.AXValueGetValue(val, AS.kAXValueCGRectType, None)
        if not ok or r.size.width <= 0 or r.size.height <= 0:
            return None
        return {"x": float(r.origin.x), "y": float(r.origin.y), "w": float(r.size.width), "h": float(r.size.height)}
    except Exception:  # noqa: BLE001
        return None


def _own_move(x: float, y: float) -> None:
    try:
        from spacedive import control

        control.autodo_moved(x, y)
    except Exception:  # noqa: BLE001
        pass


class StaleScreen(ValueError):
    """A decision no longer refers to the observed screen."""


# ------------------------------------------------------------------ AX helpers


def _is_axvalue(v: Any) -> bool:
    return type(v).__name__ == "AXValueRef"


def _point(v: Any) -> tuple[float, float] | None:
    if not _is_axvalue(v):
        return None
    try:
        ok, p = AS.AXValueGetValue(v, AS.kAXValueCGPointType, None)
        return (float(p.x), float(p.y)) if ok else None
    except Exception:  # noqa: BLE001
        return None


def _size(v: Any) -> tuple[float, float] | None:
    if not _is_axvalue(v):
        return None
    try:
        ok, s = AS.AXValueGetValue(v, AS.kAXValueCGSizeType, None)
        return (float(s.width), float(s.height)) if ok else None
    except Exception:  # noqa: BLE001
        return None


def _str(v: Any, limit: int = 200) -> str:
    if v is None or _is_axvalue(v):
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        s = v.strip()
        return s if len(s) <= limit else s[:limit] + "…"
    return ""


def _bool(v: Any) -> bool | None:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)) and not _is_axvalue(v):
        return bool(v)
    return None


def _list(v: Any) -> list:
    if v is None or _is_axvalue(v) or isinstance(v, (str, int, float)):
        return []
    try:
        return list(v)
    except Exception:  # noqa: BLE001
        return []


def _multi(el: Any, attrs: list[str]) -> list | None:
    try:
        err, vals = AS.AXUIElementCopyMultipleAttributeValues(el, attrs, 0, None)
    except Exception:  # noqa: BLE001
        return None
    if err != 0 or vals is None:
        return None
    return list(vals)


def _attr(el: Any, name: str) -> Any:
    try:
        err, v = AS.AXUIElementCopyAttributeValue(el, name, None)
    except Exception:  # noqa: BLE001
        return None
    return v if err == 0 else None


def _readings(el: Any, name: str) -> set[str]:
    """An attribute read both ways the desktop reads it: the walk's batched read (CopyMultipleAttributeValues) and the
    single read. Office answers the two differently for big text areas and window titles (real run: every click in
    Word and PowerPoint was "Screen changed since this decision" on an unchanged screen)."""
    out = set()
    vals = _multi(el, [name]) if el is not None else None
    if vals:
        out.add(_str(vals[0]))
    if el is not None:
        out.add(_str(_attr(el, name)))
    return out or {""}


def page_key_changed(key: list, pid: int, win: Any, nodes: dict[int, Any]) -> str:
    """Why the window around a click target is not the observed one ("" = still the same): app, window title, or the
    value of a text field. A value counts as the same when either way of reading it gives the observed text."""
    want_pid, want_title, want_fields = key
    if pid != want_pid:
        return "another app is in front"
    if want_title not in _readings(win, "AXTitle"):
        return f"the window title changed from {want_title!r}"
    for i, value in want_fields:
        if i not in nodes:
            return "a text field is gone"
        if value not in _readings(nodes[i], "AXValue"):
            return f"a text field changed (was {value[:40]!r})"
    return ""


def _intersect(a: tuple[float, float, float, float] | None, b: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    if a is None:
        return b
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[0] + a[2], b[0] + b[2]), min(a[1] + a[3], b[1] + b[3])
    return (x0, y0, max(0.0, x1 - x0), max(0.0, y1 - y0))


def _inside(clip: tuple[float, float, float, float] | None, x: float, y: float) -> bool:
    if clip is None:
        return True
    return clip[0] <= x < clip[0] + clip[2] and clip[1] <= y < clip[1] + clip[3]


# ------------------------------------------------------------------ tree walk


@dataclass
class Node:
    el: Any
    role: str
    subrole: str
    title: str
    desc: str
    value: str
    placeholder: str
    help: str
    role_desc: str
    enabled: bool
    focused: bool
    selected: bool | None
    frame: tuple[float, float, float, float] | None
    visible: bool
    depth: int
    editable: bool = False
    off: bool = False  # read outside the view (offscreen budget): never in labels, the table or the fingerprint
    children: list["Node"] = field(default_factory=list)
    parent: "Node | None" = None

    def child_text(self, limit: int = 120, depth: int = 3) -> str:
        parts: list[str] = []
        stack = [(c, 1) for c in self.children]
        while stack and sum(map(len, parts)) < limit:
            n, d = stack.pop(0)
            if n.off:
                continue
            if n.role in TEXT_ROLES:
                t = n.value or n.title
                if t:
                    parts.append(t)
            elif n.role in ("AXImage", "AXButton", "AXLink") and (n.title or n.desc):
                parts.append(n.title or n.desc)
            if d < depth:
                stack.extend((c, d + 1) for c in n.children)
        return " ".join(parts).strip()[:limit]

    def name(self) -> str:
        if self.editable or self.role == "AXComboBox":
            return self.title or self.desc or self.placeholder or self.help or self.child_text()
        return self.title or self.desc or self.child_text() or self.help or (self.value if self.role in ("AXPopUpButton",) else "") or self.role_desc


class Walker:
    """One bounded, preorder walk of an application's focused window (+ open menus)."""

    @staticmethod
    def _editable_combo(el: Any) -> bool:
        """A combobox that carries a text selection range is an editable input (web search boxes)."""
        try:
            err, names = AS.AXUIElementCopyAttributeNames(el, None)
        except Exception:  # noqa: BLE001
            return False
        return err == 0 and names is not None and "AXSelectedTextRange" in list(names)

    def __init__(self) -> None:
        self.visited = 0
        self.truncated = False
        self.deadline = time.perf_counter() + WALK_BUDGET_S
        self.scroll_areas: list[Node] = []
        self.text_fields: list[Node] = []
        self.offscreen: list[Node] = []
        self.off_budget = OFFSCREEN_BUDGET

    def walk(self, el: Any, depth: int, clip: tuple[float, float, float, float] | None, parent: Node | None,
             off: bool = False) -> Node | None:
        if self.visited >= MAX_NODES or depth > MAX_DEPTH or time.perf_counter() > self.deadline:
            self.truncated = True
            return None
        if off:
            # Below the fold or outside a scroller: read on a small separate budget, and only in the first half of the
            # time budget, so it never costs what is on screen.
            if self.off_budget <= 0 or time.perf_counter() > self.deadline - WALK_BUDGET_S / 2:
                return None
            self.off_budget -= 1
        vals = _multi(el, ATTRS)
        if vals is None:
            return None
        self.visited += 1
        role = _str(vals[0])
        if role in SKIP_ROLES:
            return None
        pos, size = _point(vals[10]), _size(vals[11])
        frame = (pos[0], pos[1], size[0], size[1]) if pos and size else None
        enabled = _bool(vals[7])
        enabled = True if enabled is None else enabled
        cx = cy = None
        visible = False
        if frame and frame[2] > 0 and frame[3] > 0:
            cx, cy = frame[0] + frame[2] / 2, frame[1] + frame[3] / 2
            visible = not off and _inside(clip, cx, cy)
            if not visible and clip is not None and not off:
                # Fully outside the clipping container: nothing below can be on screen. Read a little of it anyway
                # (off-screen), so a named item there can be scrolled into view and clicked.
                inter = _intersect(clip, frame)
                if inter[2] <= 0 or inter[3] <= 0:
                    if self.off_budget <= 0:
                        return None
                    off = True
        node = Node(
            el=el, role=role, subrole=_str(vals[1]), title=_str(vals[2]), desc=_str(vals[3]),
            value=_str(vals[4]), placeholder=_str(vals[5]), help=_str(vals[6], 80), role_desc=_str(vals[15], 40),
            enabled=enabled, focused=bool(_bool(vals[8])), selected=_bool(vals[9]),
            frame=frame, visible=visible, depth=depth, parent=parent,
        )
        if node.subrole == SECURE:
            node.value = ""  # a password field's text is never read: not into a prompt, a log or a done check
        if role == "AXScrollArea" and visible:
            self.scroll_areas.append(node)
        node.editable = role in FILL_ROLES or (role == "AXComboBox" and visible and self._editable_combo(el))
        if node.editable and visible and node.subrole != "AXSecureTextField":
            self.text_fields.append(node)
        if off:
            node.off = True
            note_offscreen(self, node)
        child_clip = clip
        if role in CONTAINER_CLIP_ROLES and frame and frame[2] > 0 and frame[3] > 0 and not off:
            child_clip = _intersect(clip, frame)
        kids = _list(vals[12]) if off else (_list(vals[13]) or _list(vals[14]) or _list(vals[12]))
        for child in kids:
            c = self.walk(child, depth + 1, child_clip, node, off)
            if c is not None:
                node.children.append(c)
        return node


def note_offscreen(walker: Any, n: Node) -> None:
    """Keep a labelled control or text that is outside the view (below the fold, past a carousel's edge)."""
    if len(walker.offscreen) >= OFFSCREEN_MAX or not n.frame or n.frame[2] <= 0 or n.frame[3] <= 0:
        return
    if n.role in CLICK_ROLES or n.role in TEXT_ROLES or n.editable or (n.role in ITEM_ROLES and (n.title or n.desc)):
        walker.offscreen.append(n)


def popup_area(n: Node) -> str:
    """"dialog" / "menu" / "list" when this node is an open sheet, dialog, menu or listbox, else ""."""
    if n.role == "AXSheet" or n.subrole in DIALOG_SUBROLES:
        return "dialog"
    desc = n.role_desc.lower()
    if n.role in POPUP_ROLES or desc in ("menu", "context menu", "pop-up menu", "popup menu", "menu list"):
        return "menu"
    if desc in POPUP_DESCS:
        return "list"
    return ""


# ------------------------------------------------------------------ snapshot → table


def _clickable(n: Node) -> bool:
    if n.role in ("AXRow", "AXCell"):
        # A row is a target only when selecting it means something and it holds no finer control.
        if n.selected is None:
            return False
        return not any(c.role in CLICK_ROLES - {"AXRow", "AXCell"} for c in n.children)
    if n.role == "AXCheckBox" or n.role == "AXRadioButton" or n.role in CLICK_ROLES:
        return True
    return False


def _state(n: Node) -> dict[str, Any]:
    s: dict[str, Any] = {}
    if n.role in ("AXCheckBox", "AXRadioButton", "AXSwitch", "AXToggle"):
        s["checked"] = "true" if n.value in ("1", "true", "2") else "false"
    if n.role == "AXDisclosureTriangle":
        s["expanded"] = "true" if n.value in ("1", "true") else "false"
    if n.selected is not None and n.role in ("AXRow", "AXCell", "AXTab", "AXRadioButton", "AXMenuItem"):
        s["selected"] = "true" if n.selected else "false"
    return s


def _in_web(n: Node) -> bool:
    """Inside a web page (an AXWebArea), as opposed to the browser's own toolbar and tabs."""
    p = n.parent
    for _ in range(80):
        if p is None:
            return False
        if p.role == "AXWebArea":
            return True
        p = p.parent
    return False


def _in_context(n: Node, levels: int = 4) -> str:
    """A control with no name of its own (Gmail's row checkboxes, icon-only buttons): its role plus the text of the
    nearest row or group around it, so "CheckBox" × 9 becomes "CheckBox in “Morning Brew ☕ Tuesday …”"."""
    kind = n.role_desc or n.role.removeprefix("AX")
    p = n.parent
    for _ in range(levels):
        if p is None or p.role in ("AXWindow", "AXWebArea", "AXScrollArea"):
            break
        text = p.child_text(70)
        if text:
            return f"{kind} in “{text}”"
        p = p.parent
    return kind


# Controls that take a value without being text fields: AXSetValue sets a slider or stepper (volume 30, size 14).
VALUE_ROLES = {"AXSlider", "AXIncrementor"}
# Labelled items without a press action that people still click to select or open: timeline clips, icon-view files,
# cards, tiles. Offered as clicks at their centre (only labelled, not huge, holding no finer control).
ITEM_ROLES = {"AXGroup", "AXImage", "AXLayoutItem"}
MAX_ITEMS = 80


def _item(n: Node) -> bool:
    if n.role not in ITEM_ROLES or not (n.title or n.desc) or not n.frame:
        return False
    w, h = n.frame[2], n.frame[3]
    if w < 12 or h < 12 or w * h > 360_000:
        return False
    return not any(_clickable(c) or c.editable or c.role in ITEM_ROLES and (c.title or c.desc) for c in n.children)


def _bare_control(n: Node) -> bool:
    """A small unnamed leaf next to a label in the same row: a custom switch or toggle drawn by a web page
    (<span class="switch" onclick>), an icon-only control. Offered as "group in “Email notifications”"."""
    if n.role != "AXGroup" or n.title or n.desc or n.value or n.children or not n.frame:
        return False
    w, h = n.frame[2], n.frame[3]
    if not (14 <= w <= 90 and 10 <= h <= 48):
        return False
    return _in_context(n) != (n.role_desc or n.role.removeprefix("AX"))


def _option(n: Node, area: str) -> bool:
    """A text item of an open menu or listbox (a web dropdown's options, a custom context menu): a click target.
    Native menu items are AXMenuItem already; this covers popups drawn from plain text."""
    if n.role_desc.lower() in OPTION_DESCS and (n.title or n.desc or n.value or n.child_text(60)):
        return bool(n.frame)
    if area not in ("menu", "list") or n.role not in TEXT_ROLES or not n.frame:
        return False
    t = (n.value or n.title).strip()
    return 0 < len(t) <= 80 and n.frame[2] * n.frame[3] <= 120_000


# Not clickable, but things people drag or drop onto: calendar events and day headers, timeline clips, icons, list items.
DRAG_ROLES = {"AXStaticText", "AXImage", "AXGroup", "AXLayoutItem", "AXHeading", "AXCell", "AXRow", "AXColumn", "AXList"}
MAX_DRAG_NODES = 150


def build_table(root: Node | None, extra_roots: list[Node], ids: "Identity",
                drags: list[dict] | None = None) -> tuple[list[dict], list[str], dict[int, Node]]:
    """`drags`, when given, collects labelled drag-only nodes (kind "drag"): kept out of the action table and the fingerprint."""
    acts: list[dict[str, Any]] = []
    words: list[str] = []
    length = 0
    nodes: dict[int, Node] = {}
    seen_text: str | None = None
    items: list[Node] = []

    def has_web(n: Node | None) -> bool:
        return n is not None and (n.role == "AXWebArea" or any(has_web(c) for c in n.children))

    # A browser shows a web page: its own toolbar fields and buttons (address bar, Page Menu) are marked
    # "chrome", so a page task never types into the address bar by mistake (spacedive/brain/policy.page_first).
    web_shown = any(has_web(r) for r in [root, *extra_roots])

    def visit(n: Node, area: str = "", in_click: bool = False, web: bool = False) -> None:
        nonlocal length, seen_text
        area = popup_area(n) or area
        web = web or n.role == "AXWebArea"
        if n.visible and n.enabled:
            if n.role in TEXT_ROLES:
                t = n.value or n.title
                if t and t != seen_text and length < TEXT_LIMIT:
                    words.append(t)
                    length += len(t)
                    seen_text = t
            elif n.editable and n.value and length < TEXT_LIMIT:
                words.append(f"[{n.name() or n.role}: {n.value}]")
                length += len(n.value)
            # Secure fields can be typed into (only text the user said, see Agent); sliders and steppers take a value.
            fill = n.editable or n.role in VALUE_ROLES
            bare = not fill and not _clickable(n) and len(items) < MAX_ITEMS and _bare_control(n)
            click = _clickable(n) or (len(items) < MAX_ITEMS and (_item(n) or bare) and not items.append(n))
            option = not (fill or click) and not in_click and _option(n, area)
            if fill or click or option:
                node_id = ids.get(n.el)
                nodes[node_id] = n
                label = _in_context(n) if bare else (
                    ((n.value or n.title).strip() if option and n.role in TEXT_ROLES else "") or n.name() or _in_context(n))
                base: dict[str, Any] = {"node": node_id, "role": n.role.removeprefix("AX").lower(), "label": label,
                                        "rect": {"x": n.frame[0], "y": n.frame[1], "w": n.frame[2], "h": n.frame[3]},  # type: ignore[index]
                                        "value": n.value, **_state(n)}
                if n.subrole:
                    base["subrole"] = n.subrole.removeprefix("AX")
                if web_shown and not web:
                    base["chrome"] = True
                if area:
                    base["area"] = area  # inside an open dialog / menu / list: what just opened, act there first
                if option:
                    base["role"] = "option"
                if _in_web(n):
                    base["web"] = True
                if fill and n.role == "AXSlider":
                    acts.append({**base, "kind": "fill"})  # value is in "current_value"; no "Focus" twin
                elif fill:
                    acts.append({**base, "kind": "fill"})
                    acts.append({**base, "kind": "click", "label": "Focus " + label})
                else:
                    acts.append({**base, "kind": "click"})
            elif drags is not None and len(drags) < MAX_DRAG_NODES and n.role in DRAG_ROLES and n.frame \
                    and n.frame[2] >= 6 and n.frame[3] >= 6:
                label = (n.title or n.desc or n.value or n.child_text(80, depth=2)).strip()
                if label:
                    node_id = ids.get(n.el)
                    nodes[node_id] = n
                    drags.append({"node": node_id, "kind": "drag", "role": n.role.removeprefix("AX").lower(), "label": label[:120],
                                  "rect": {"x": n.frame[0], "y": n.frame[1], "w": n.frame[2], "h": n.frame[3]},
                                  **({"web": True} if _in_web(n) else {})})
        for c in n.children:
            visit(c, area, in_click or bool(n.visible and (_clickable(n) or n.editable)), web)

    for r in [root, *extra_roots]:
        if r is not None:
            visit(r, web=r is not root)  # open menus and popups are never marked: a web page's select opens one
    return acts, words, nodes


class Identity:
    """Code-owned identities for AX elements. Equality is CFEqual, so the same control keeps
    its id across observations; ids for controls not seen this cycle are dropped (pruning)."""

    def __init__(self) -> None:
        self.ids: dict[Any, int] = {}
        self.next = 1
        self.nodes: dict[int, Any] = {}
        self._seen: dict[Any, int] = {}

    def begin(self) -> None:
        self._seen = {}

    def get(self, el: Any) -> int:
        try:
            i = self.ids.get(el)
        except Exception:  # noqa: BLE001
            i = None
        if i is None:
            i = self.next
            self.next += 1
        self._seen[el] = i
        self.nodes[i] = el
        return i

    def commit(self) -> None:
        self.ids = dict(self._seen)
        self.nodes = {i: el for el, i in self.ids.items()}

    def reset(self) -> None:
        self.ids, self.nodes, self._seen = {}, {}, {}


# ------------------------------------------------------------------ desktop


def fingerprint(state: dict[str, Any]) -> str:
    semantics = [{k: v for k, v in a.items() if k not in ("rect", "screen_id")} for a in state["actions"]]
    content = {"app": state["app"], "title": state["title"], "text": state["text"], "actions": semantics}
    return hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode()).hexdigest()


def display_bounds(which: str | None) -> tuple[float, float, float, float] | None:
    """Screen rectangle of one monitor: 'left' / 'right' / 'main' / an index, or None for all."""
    if not which or which in ("all", "any"):
        return None
    _err, ids, _n = Quartz.CGGetActiveDisplayList(16, None, None)
    rects = []
    for d in ids or []:
        b = Quartz.CGDisplayBounds(d)
        rects.append(((b.origin.x, b.origin.y, b.size.width, b.size.height), bool(Quartz.CGDisplayIsMain(d))))
    if not rects:
        return None
    if which == "main":
        return next((r for r, main in rects if main), rects[0][0])
    if which == "left":
        return min((r for r, _ in rects), key=lambda r: r[0])
    if which == "right":
        return max((r for r, _ in rects), key=lambda r: r[0])
    if which.isdigit():
        ordered = sorted((r for r, _ in rects), key=lambda r: (r[0], r[1]))
        return ordered[min(int(which), len(ordered) - 1)]
    raise ValueError(f"Unknown display {which!r}: use left, right, main, or an index")


def screen_controls(name: str, on_screen: bool, scroll: tuple[dict[str, float] | None, float | None],
                    apps: list[str]) -> list[dict[str, Any]]:
    """The non-element controls every screen offers: scroll (when there is room), wait, keys, other apps.
    A window that is not on the confined display offers nothing to press into: only OPEN_APP and wait."""
    acts: list[dict[str, Any]] = []
    if on_screen:
        scroll_target, position = scroll
        if position is None or position < 0.999:
            acts.append({"id": "scroll_down", "kind": "scroll", "label": "Scroll down", "delta": SCROLL_PIXELS, "at": scroll_target})
        if position is None or position > 0.001:
            acts.append({"id": "scroll_up", "kind": "scroll", "label": "Scroll up", "delta": -SCROLL_PIXELS, "at": scroll_target})
    acts.append({"id": "wait", "kind": "wait", "label": "Wait for the screen to update"})
    if on_screen:
        for key, desc in KEYS.items():
            acts.append({"id": f"key:{key}", "kind": "key", "label": desc, "key": key})
    for app in apps:
        if app != name or not on_screen:
            acts.append({"id": f"app:{app}", "kind": "open_app", "label": app, "app": app})
    return acts


def assemble_state(name: str, pid: int, title: str, root: "Node | None", extra: list["Node"], identity: "Identity",
                   apps: list[str], scroll: tuple[dict[str, float] | None, float | None], *, page_key: Any,
                   guard_of: Any, truncated: bool = False, visited: int = 0,
                   offscreen: list["Node"] | None = None) -> dict[str, Any]:
    """Walked nodes → the observed screen: indexed actions, text, drag nodes, guards, fingerprint.
    Shared by the real desktop and the eval harness (spacedive/evals), so both see the same action space.
    `offscreen`: labelled nodes read outside the view → state["offscreen"] (not offered by themselves; the agent
    offers the ones the goal names, scrolled into view before the click, see spacedive/act/reach.py)."""
    drag_nodes: list[dict[str, Any]] = []
    acts, words, node_map = build_table(root, extra, identity, drag_nodes)
    far = _offscreen_items(offscreen or [], identity, node_map)
    identity.commit()
    omitted = max(0, len(acts) - MAX_ACTIONS)
    acts = acts[:MAX_ACTIONS]
    _number_twins(acts)
    for i, a in enumerate(acts):
        a["id"] = f"e{i + 1}"
    acts += screen_controls(name, root is not None, scroll, apps)
    if root is not None:
        acts += sideways_scroll(root, offscreen or [])
    text = "\n".join(words)[:TEXT_LIMIT]
    from spacedive import safety

    # Orders written on the screen are noted, secrets hidden (text, title, labels, values) before any model sees them.
    seen = safety.screen_read({"app": name, "title": title, "text": text, "actions": acts})
    text, title = seen["text"], seen["title"]
    guards = {str(a["node"]): guard_of(node_map[a["node"]]) for a in [*acts, *drag_nodes, *far] if "node" in a}
    for i, a in enumerate(drag_nodes):
        a["id"] = f"d{i + 1}"
    semantics = [{k: v for k, v in a.items() if k not in ("rect", "at")} for a in acts]
    state = {
        "app": name, "pid": pid, "title": title, "url": f"{name} · {title}", "text": text,
        "actions": acts, "drag_nodes": drag_nodes, "marker": [pid, title, semantics], "page_key": page_key(),
        "guards": guards, "omitted_actions": omitted, "truncated": truncated, "visited": visited,
        "observed_at": time.time(), "offscreen": far,
    }
    dialog = open_dialog(root, extra)
    if dialog:
        state["dialog"] = dialog
    state["fingerprint"] = fingerprint(state)
    for a in [*acts, *drag_nodes]:
        a["screen_id"] = state["fingerprint"]  # which screen this action was read on: re-checked right before input
    return state


MOVED_PX = 8.0  # a target whose frame moved further than this since it was read is not the one decided on


def same_place(old: dict[str, float] | None, live: dict[str, float] | None, tol: float = MOVED_PX) -> bool:
    """The element is still where (and about as big as) it was when the screen was read."""
    if not old or not live:
        return True  # nothing to compare (no rect in the snapshot, or the app gives no frame): role/label check stands
    if abs(live["x"] - old["x"]) > tol or abs(live["y"] - old["y"]) > tol:
        return False
    return abs(live["w"] - old["w"]) <= max(tol, 0.25 * old["w"]) and abs(live["h"] - old["h"]) <= max(tol, 0.25 * old["h"])


SNAP_PX = 24.0  # a vision point this close to an AX control means that control


def snap_to_ax(x: float, y: float, actions: list[dict[str, Any]], max_dist: float = SNAP_PX,
               box: dict[str, float] | None = None) -> dict[str, Any] | None:
    """The AX control a vision box centre (x, y) lands on: the smallest one containing the point, else the nearest
    within max_dist. Clicking that control goes through the AX path (re-read, hit test) instead of a bare pixel.
    A control far bigger than the box (a canvas, a web area, a whole list) is not the target: never snapped to."""
    best, best_key = None, None
    limit = 4 * box["w"] * box["h"] + 2500 if box and box.get("w") and box.get("h") else 160 * 60
    for a in actions:
        r = a.get("rect")
        if a.get("kind") not in ("click", "fill") or a.get("node") is None or a.get("source") == "vision" or not r:
            continue
        if r["w"] <= 0 or r["h"] <= 0 or r["w"] * r["h"] > limit:
            continue
        dx = max(r["x"] - x, 0.0, x - (r["x"] + r["w"]))
        dy = max(r["y"] - y, 0.0, y - (r["y"] + r["h"]))
        dist = (dx * dx + dy * dy) ** 0.5
        if dist > max_dist:
            continue
        key = (dist, r["w"] * r["h"])  # inside (0) first, then the smallest
        if best_key is None or key < best_key:
            best, best_key = a, key
    return best


def _offscreen_items(nodes: list["Node"], ids: "Identity", node_map: dict[int, "Node"]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for n in nodes:
        label = ((n.value or n.title) if n.role in TEXT_ROLES else (n.name() or n.value)).strip()
        if not label or len(label) > 120 or (label, n.role) in seen or not n.frame:
            continue
        seen.add((label, n.role))  # type: ignore[arg-type]
        node_id = ids.get(n.el)
        node_map[node_id] = n
        out.append({"node": node_id, "kind": "click", "role": n.role.removeprefix("AX").lower(), "label": label[:120],
                    "rect": {"x": n.frame[0], "y": n.frame[1], "w": n.frame[2], "h": n.frame[3]}, "offscreen": True,
                    **_state(n)})
    return out


def _number_twins(acts: list[dict[str, Any]]) -> None:
    from spacedive.act.reach import number_twins

    number_twins(acts)


def sideways_scroll(root: "Node", offscreen: list["Node"]) -> list[dict[str, Any]]:
    """A row that continues past the window's left or right edge (carousel, gallery, timeline, wide table): offer to
    scroll it sideways, with the wheel over the visible part of that row."""
    if not root.frame:
        return []
    x0, y0, w, h = root.frame
    out: list[dict[str, Any]] = []
    for side, label, delta in (("right", "Scroll right (more items past the right edge)", SCROLL_PIXELS),
                               ("left", "Scroll left (more items past the left edge)", -SCROLL_PIXELS)):
        for n in offscreen:
            cx, cy = n.frame[0] + n.frame[2] / 2, n.frame[1] + n.frame[3] / 2  # type: ignore[index]
            if not (y0 <= cy <= y0 + h) or not ((cx > x0 + w) if side == "right" else (cx < x0)):
                continue
            p = n.parent
            while p is not None and (p.off or not p.frame or not p.visible):
                p = p.parent
            if p is None or p is root or not p.frame:
                at = {"x": x0 + w / 2, "y": max(y0, min(cy, y0 + h - 1))}
            else:
                f = p.frame
                at = {"x": max(x0, min(f[0] + f[2] / 2, x0 + w - 1)), "y": max(y0, min(f[1] + f[3] / 2, y0 + h - 1))}
            out.append({"id": f"scroll_{side}", "kind": "scroll", "label": label, "delta": delta, "axis": "x", "at": at})
            break
    return out


def open_dialog(root: "Node | None", extra: list["Node"]) -> str:
    """The title and text of an open sheet / dialog / alert (what blocks the window), or ''."""
    stack = [n for n in [root, *extra] if n is not None]
    while stack:
        n = stack.pop()
        if n.visible and (n.role == "AXSheet" or n.subrole in DIALOG_SUBROLES):
            words = [n.title or n.desc] + [c for c in [n.child_text(200, depth=4)] if c]
            return " · ".join(w for w in words if w)[:240] or "dialog"
        stack.extend(n.children)
    return ""


class Desktop:
    watcher = None  # class defaults: a Desktop made without __init__ (tests, tools) simply is not watched
    input_t = 0.0

    def __init__(self, apps: list[str] | None = None, display: str | None = None) -> None:
        if not AS.AXIsProcessTrusted():
            raise SystemExit("Accessibility permission missing: System Settings → Privacy & Security → Accessibility → add your terminal.")
        self.system = AS.AXUIElementCreateSystemWide()
        # Everything observed and touched stays on this monitor; windows are moved onto it first.
        self.display = display_bounds(display if display is not None else os.environ.get("AGENT_DISPLAY"))
        self.owned: set[int] = set()  # apps the agent opened or acted in; only their windows may be moved
        self.identity = Identity()
        self.pid: int | None = None
        self.apps = apps if apps is not None else actions.installed_apps()
        self.after_input: dict[str, Any] | None = None
        from spacedive.see.menus import MenuCache

        self.menus = MenuCache()
        self._enabled_ax: set[int] = set()
        self._pending: dict[str, Any] | None = None
        self.input_t = 0.0  # when our last input went out (monotonic)
        from spacedive.see import watch

        self.watcher = watch.get()  # AX notifications + a cheap periodic check (spacedive/see/watch.py); None when off

    # -------------------------------------------------------------- observe

    def _front(self) -> tuple[str, int, Any]:
        pid = actions.frontmost_pid()
        name = actions.frontmost_app() if pid else ""
        el = AS.AXUIElementCreateApplication(pid) if pid else None
        if pid and pid not in self._enabled_ax:
            # Chromium/Electron apps expose web content only when an assistive client asks.
            for attr in ("AXManualAccessibility", "AXEnhancedUserInterface"):
                try:
                    AS.AXUIElementSetAttributeValue(el, attr, True)
                except Exception:  # noqa: BLE001
                    pass
            self._enabled_ax.add(pid)
        return name, pid, el

    @staticmethod
    def _pid_of(name: str) -> int:
        for a in NSWorkspace.sharedWorkspace().runningApplications():
            if str(a.localizedName()).lower() == name.lower():
                return int(a.processIdentifier())
        return 0

    def _settle(self) -> None:
        if not self.after_input:
            return
        action, self.after_input = self.after_input, None
        kind = action["kind"]
        # Read-only waits, after execution was logged. AppKit menus/sheets animate ~100 ms.
        first = {"click": 0.08, "fill": 0.12, "key": 0.08, "scroll": 0.15, "open_app": 0.4}.get(kind, 0.05)
        if self.watcher is not None and self.input_t:
            # Watched: return when the burst of changes our input caused is over (a menu opened, a page loaded),
            # not after a fixed time. Nothing changed within `first`: the same short wait as before.
            self.watcher.settle(self.input_t, first=first, cap=SETTLE_MAX_S)
            return
        time.sleep(first)

    def observe(self, screenshot: bool = False) -> dict[str, Any]:
        settling = self.after_input is not None
        self._settle()
        if self._pending is not None:
            page, self._pending = self._pending, None
            return page
        state = self._snapshot(screenshot)
        if settling:
            # Wait for useful state: after an action, keep reading until two consecutive
            # snapshots agree (page loads, menus, sheets), capped so a live page cannot stall us.
            deadline = time.perf_counter() + SETTLE_MAX_S
            while time.perf_counter() < deadline:
                time.sleep(SETTLE_STEP_S)
                again = self._snapshot(screenshot)
                if again["marker"] == state["marker"]:
                    return again
                state = again
        return state

    def _snapshot(self, screenshot: bool = False) -> dict[str, Any]:
        name, pid, app_el = self._front()
        if pid != self.pid:
            self.identity.reset()
            self.pid = pid
        self.identity.begin()
        walker = Walker()
        root: Node | None = None
        title = ""
        extra: list[Node] = []
        if app_el is not None:
            win = _attr(app_el, "AXFocusedWindow")
            if win is not None:
                if pid in self.owned:
                    self._confine(win)
                root = walker.walk(win, 0, self.display, None)
                title = root.title if root else ""
            # Open menus (context menus, popup buttons) hang off the application, not the window.
            for child in _list(_attr(app_el, "AXChildren")):
                r = _str(_attr(child, "AXRole"))
                dialog = r == "AXWindow" and win is not None and child != win and _str(_attr(child, "AXSubrole")) in DIALOG_SUBROLES
                if r == "AXMenu" or dialog:
                    n = walker.walk(child, 0, self.display, None)
                    if n is not None:
                        extra.append(n)
            if not any(n.role == "AXMenu" for n in extra):
                extra += self._foreign_menus(pid, walker)
        scroll = self._scroll_target(walker.scroll_areas, root) if root is not None else (None, None)
        state = assemble_state(name, pid, title, root, extra, self.identity, self.apps, scroll,
                               page_key=lambda: self._page_key(pid, title, walker.text_fields), guard_of=self._guard_of,
                               truncated=walker.truncated, visited=walker.visited, offscreen=walker.offscreen)
        if root is not None and MENU_COMMANDS:
            try:
                state["menu"] = self.menus.get(pid, app_el)
            except Exception:  # noqa: BLE001  (no menu bar: the window's own controls still work)
                state["menu"] = []
        state["view"] = self.view()
        state["observed_t"] = time.monotonic()  # the watcher's clock: what changes after this read is news
        if screenshot:
            state["screenshot"] = self.screenshot(state["view"])
        return state

    def _menu_by_keys(self, action: dict[str, Any], page: dict[str, Any]) -> bool:
        """When pressing the item fails: by keyboard, in this order: the item's own shortcut, else the Help menu search
        (shift-command-/, type the item's name, down, return). Only with the decided app still in front."""
        if actions.frontmost_pid() != page.get("pid"):
            return False
        from spacedive.see.menus import shortcut_keys

        keys = shortcut_keys(str(action.get("shortcut") or ""))
        if keys is not None:
            actions.press_keys(*keys)
            return True
        name = str(action.get("title") or "").strip()
        if not name:
            return False
        actions.press("help_search")
        time.sleep(0.35)
        self.type_unicode(name)
        time.sleep(0.45)
        actions.press("arrow_down")
        actions.press("enter")
        return True

    def _foreign_menus(self, pid: int, walker: "Walker") -> list["Node"]:
        """A context menu shown by another process (a helper, the system, a web content process): the menu of the app
        that has keyboard focus while our front app has none open. Read like the app's own open menus."""
        try:
            focused = _attr(self.system, "AXFocusedApplication")
            if focused is None or AS.AXUIElementGetPid(focused, None)[1] == pid:
                return []
        except Exception:  # noqa: BLE001
            return []
        out: list[Node] = []
        for child in _list(_attr(focused, "AXChildren")):
            if _str(_attr(child, "AXRole")) == "AXMenu":
                n = walker.walk(child, 0, self.display, None)
                if n is not None and n.visible:
                    out.append(n)
        return out

    def _reveal(self, el: Any, action: dict[str, Any]) -> bool:
        """Bring a control that is out of view (below the fold, past a carousel's edge, covered by its scroller's clip)
        into view: AXScrollToVisible, else the wheel towards it. True when it moved."""
        before = _point(_attr(el, "AXPosition"))
        try:
            AS.AXUIElementPerformAction(el, "AXScrollToVisible")
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.2)
        now = _point(_attr(el, "AXPosition"))
        if now != before:
            return True
        rect = action.get("rect") or {}
        if not rect:
            return False
        view = self.view()
        cx, cy = rect["x"] + rect["w"] / 2, rect["y"] + rect["h"] / 2
        sideways = not (view["x"] <= cx < view["x"] + view["w"])
        at = {"x": max(view["x"] + 40, min(cx, view["x"] + view["w"] - 40)), "y": max(view["y"] + 40, min(cy, view["y"] + view["h"] - 40))}
        sign = 1 if (cx > view["x"] + view["w"] if sideways else cy > view["y"] + view["h"]) else -1
        self._wheel(at, sign * SCROLL_PIXELS, "x" if sideways else "y")
        time.sleep(0.2)
        return _point(_attr(el, "AXPosition")) != before

    def _wheel(self, at: dict[str, float], delta: float, axis: str = "y") -> None:
        x, y = at["x"], at["y"]
        _own_move(x, y)
        Quartz.CGWarpMouseCursorPosition((x, y))
        time.sleep(0.02)
        step = 112 if delta > 0 else -112
        for _ in range(abs(int(delta)) // 112):
            if axis == "x":
                ev = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitPixel, 2, 0, -step)
            else:
                ev = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitPixel, 1, -step)
            synth_post(ev, Q=Quartz)
            time.sleep(0.01)

    def _confine(self, win: Any) -> None:
        """Move a window onto the confined display if its centre is elsewhere (read-only otherwise)."""
        if self.display is None:
            return
        pos, size = _point(_attr(win, "AXPosition")), _size(_attr(win, "AXSize"))
        if not pos or not size:
            return
        dx, dy, dw, dh = self.display
        if _inside(self.display, pos[0] + size[0] / 2, pos[1] + size[1] / 2):
            return
        w, h = min(size[0], dw - 40), min(size[1], dh - 60)
        try:
            AS.AXUIElementSetAttributeValue(win, "AXPosition", AS.AXValueCreate(AS.kAXValueCGPointType, (dx + 20, dy + 40)))
            if (w, h) != size:
                AS.AXUIElementSetAttributeValue(win, "AXSize", AS.AXValueCreate(AS.kAXValueCGSizeType, (w, h)))
        except Exception:  # noqa: BLE001
            return
        time.sleep(0.15)

    def _scroll_target(self, areas: list[Node], root: Node | None) -> tuple[dict[str, float] | None, float | None]:
        best = max(areas, key=lambda n: n.frame[2] * n.frame[3], default=None) if areas else None  # type: ignore[index]
        node = best or root
        if node is None or node.frame is None:
            return None, None
        f = node.frame
        at = {"x": f[0] + f[2] / 2, "y": f[1] + f[3] / 2}
        position = None
        if best is not None:
            bar = _attr(best.el, "AXVerticalScrollBar")
            if bar is not None:
                v = _attr(bar, "AXValue")
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    position = float(v)
        return at, position

    def _page_key(self, pid: int, title: str, fields: list[Node]) -> list:
        return [pid, title, [[self.identity.get(n.el), n.value] for n in fields[:60]]]

    @staticmethod
    def _guard_of(n: Node) -> list:
        return [n.role, n.title, n.desc, n.value, n.enabled, n.selected]

    def _guard_now(self, el: Any) -> list | None:
        vals = _multi(el, GUARD_ATTRS)
        if vals is None:
            return None
        pos, size = _point(vals[6]), _size(vals[7])
        if not pos or not size or size[0] <= 0 or size[1] <= 0:
            return None
        enabled = _bool(vals[4])
        return [_str(vals[0]), _str(vals[1]), _str(vals[2]), _str(vals[3]), True if enabled is None else enabled, _bool(vals[5])]

    @staticmethod
    def _frame_now(el: Any) -> dict[str, float] | None:
        vals = _multi(el, ["AXPosition", "AXSize"])
        if vals is None:
            return None
        pos, size = _point(vals[0]), _size(vals[1])
        if not pos or not size:
            return None
        return {"x": pos[0], "y": pos[1], "w": size[0], "h": size[1]}

    # -------------------------------------------------------------- freshness

    def fresh(self, page: dict[str, Any], action: dict[str, Any] | None = None) -> bool:
        if action is not None and action["kind"] == "menu":
            _, pid, _ = self._front()
            return pid == page["pid"] and self.menus.element(action["menu_id"]) is not None
        if action is not None and action.get("screen_id") and page.get("fingerprint") and action["screen_id"] != page["fingerprint"]:
            return False  # the action was read on another screen than the one it is about to run on
        if action is not None and action["kind"] in ("click", "fill", "right_click", "double_click"):
            node = action.get("node")
            if type(node) is not int:
                return False
            el = self.identity.nodes.get(node)
            if el is None:
                return False
            name, pid, _ = self._front()
            if pid != page["pid"]:
                return False
            app_el = AS.AXUIElementCreateApplication(pid)
            win = _attr(app_el, "AXFocusedWindow")
            why = page_key_changed(page["page_key"], pid, win, self.identity.nodes)
            if not why and self._guard_now(el) != page["guards"].get(str(node)):
                why = f"the target changed ({page['guards'].get(str(node))} → {self._guard_now(el)})"
            if not why and not same_place(action.get("rect"), self._frame_now(el)):
                why = "the target moved"
            if why:
                print(f"  · stale: {why}"[:240], flush=True)
            return not why
        current = self.observe()
        if current["marker"] == page["marker"]:
            return True
        self._pending = current
        return False

    # -------------------------------------------------------------- execute

    def _resolve(self, action: dict[str, Any]) -> tuple[float, float]:
        node = action["node"]
        if type(node) is not int:
            raise ValueError("Invalid observed node")
        el = self.identity.nodes.get(node)
        if el is None:
            raise StaleScreen("Target is no longer observed. Observe again.")
        vals = _multi(el, ["AXEnabled", "AXPosition", "AXSize"])
        if vals is None:
            raise StaleScreen("Target disappeared. Observe again.")
        enabled = _bool(vals[0])
        pos, size = _point(vals[1]), _size(vals[2])
        if enabled is False or not pos or not size or size[0] <= 0 or size[1] <= 0:
            raise StaleScreen("Target is disabled or has no geometry. Observe again.")
        x, y = pos[0] + size[0] / 2, pos[1] + size[1] / 2
        if not _inside(self.display, x, y):
            raise StaleScreen("Target is outside the confined display. Observe again.")
        if action["kind"] == "fill":
            # Keystrokes go to the focused field whatever is drawn over it: a browser's address-bar
            # suggestion popup is a separate window of the same app that overlays the field itself.
            if _bool(_attr(el, "AXFocused")) is True or self._hit_ok(el, x, y, same_app_ok=True):
                return x, y
            raise StaleScreen("Field is covered by another application's window. Observe again.")
        if not self._hit_ok(el, x, y):
            raise StaleScreen("Target is covered by another element or window. Observe again.")
        return x, y

    def _hit_ok(self, el: Any, x: float, y: float, same_app_ok: bool = False) -> bool:
        try:
            err, hit = AS.AXUIElementCopyElementAtPosition(self.system, x, y, None)
        except Exception:  # noqa: BLE001
            return True
        if err != 0 or hit is None:
            return True  # the app does not support hit-testing; geometry already validated
        if hit == el:
            return True
        if same_app_ok:
            try:
                return AS.AXUIElementGetPid(hit, None)[1] == AS.AXUIElementGetPid(el, None)[1]
            except Exception:  # noqa: BLE001
                return True
        for start, other in ((hit, el), (el, hit)):
            cur = start
            for _ in range(20):
                cur = _attr(cur, "AXParent")
                if cur is None:
                    break
                if cur == other:
                    return True
        return False

    def act(self, action: dict[str, Any], page: dict[str, Any], text: str | None = None, force: bool = False) -> dict[str, Any]:
        if force and action["kind"] not in ("scroll", "wait"):
            raise ValueError("Only scroll and wait may skip the freshness check")
        if not force and not self.fresh(page, action):
            raise StaleScreen("Screen changed since this decision. Observe again.")
        kind = action["kind"]
        if kind == "wait":
            if self.watcher is not None:  # wake as soon as the screen changes (page loaded, dialog), at most 1.5 s
                self.watcher.wait_change(time.monotonic(), 1.5, kinds=WAIT_WAKE)
            else:
                time.sleep(0.25)
        elif kind == "scroll":
            at = action.get("at") or {}
            x, y = at.get("x"), at.get("y")
            if x is None or y is None:
                if self.display is not None:
                    dx, dy, dw, dh = self.display
                else:
                    f = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
                    dx, dy, dw, dh = f.origin.x, f.origin.y, f.size.width, f.size.height
                x, y = dx + dw / 2, dy + dh / 2
            self._wheel({"x": x, "y": y}, action["delta"], action.get("axis") or "y")
        elif kind == "key":
            if action.get("combo"):  # a shortcut the user named ("with command K"): exactly those keys
                actions.press_keys(action["combo"][0], action["combo"][1])
            else:
                actions.press(action["key"])
        elif kind == "open_app":
            running = self._pid_of(action["app"])
            actions.open_app(action["app"])
            actions.focus_app(action["app"], timeout=4.0)
            pid = self._pid_of(action["app"])
            self.owned.add(pid)
            if self.display is not None and running and action["app"].lower() in BROWSERS:
                # Leave the user's browser window alone: work in a new window, then confine it.
                win = _attr(AS.AXUIElementCreateApplication(pid), "AXFocusedWindow")
                pos, size = (_point(_attr(win, "AXPosition")), _size(_attr(win, "AXSize"))) if win is not None else (None, None)
                if pos and size and not _inside(self.display, pos[0] + size[0] / 2, pos[1] + size[1] / 2):
                    time.sleep(0.2)
                    actions.press("new")
                    deadline = time.perf_counter() + 1.0
                    while time.perf_counter() < deadline:
                        fresh = _attr(AS.AXUIElementCreateApplication(pid), "AXFocusedWindow")
                        if fresh is not None and fresh != win:
                            self._confine(fresh)
                            break
                        time.sleep(0.05)
        elif kind == "menu":
            # A menu command: AXPress on the item, even in a closed menu (no menu flashing, no hover path).
            from spacedive.see.macos_control import ax_click

            el = self.menus.element(action["menu_id"])
            if (el is None or not ax_click(el, role="AXMenuItem", pid=page["pid"])) and not self._menu_by_keys(action, page):
                raise StaleScreen("Menu item is gone or disabled. Observe again.")
            self.menus.read_at = 0.0  # enabled states change after a command
        elif kind in ("right_click", "double_click"):
            el = self.identity.nodes.get(action["node"])
            if el is None:
                raise StaleScreen("Target node is gone. Observe again.")
            self.owned.add(page["pid"])
            shown = False
            if kind == "right_click" and mouse.mode() == "ax":
                try:  # invisible mode: the element's own context menu, no pointer needed
                    shown = AS.AXUIElementPerformAction(el, "AXShowMenu") == 0
                except Exception:  # noqa: BLE001
                    shown = False
            if not shown:
                x, y = self._resolve({**action, "kind": "click"})
                self._pointer_click(x, y, button="right" if kind == "right_click" else "left", count=2 if kind == "double_click" else 1)
        elif kind in ("click", "fill"):
            # Execution base: accessibility helper (axhelper.mac.actions) AXPress / AXSetValue.
            # Not System Events keystroke (actions.py) and not HID CGEventPost as the primary path.
            from spacedive.see.macos_control import ax_click

            el = self.identity.nodes.get(action["node"])
            if el is None:
                raise StaleScreen("Target node is gone. Observe again.")
            self.owned.add(page["pid"])
            role = _str(_attr(el, "AXRole")) or action.get("role") or "AXUnknown"
            if kind == "click" and action.get("offscreen"):
                self._reveal(el, action)  # a named item out of view: scroll it in first, then click where it is now
            if kind == "click" and mouse.mode() == "mouse":
                try:
                    x, y = self._resolve(action)  # covered / disabled / off-display → StaleScreen, nothing clicked
                except StaleScreen:
                    # Clipped by its scroller (a carousel card past the edge reads as "covered"): reveal once, re-check.
                    if not self._reveal(el, action):
                        raise
                    x, y = self._resolve(action)
                via = action.get("via")
                if via:
                    # Into a submenu: along the open item's row first, then down, so the hover menu stays open.
                    mouse.glide(float(via["x"]), float(via["y"]))
                self._pointer_click(x, y)
            elif kind == "click":
                if not ax_click(el, role=role, pid=page["pid"]):
                    # Fallback geometry click only if AXPress is missing (canvas / shell).
                    x, y = self._resolve(action)
                    self._click(x, y)
            else:
                if text is None:
                    raise ValueError("TYPE_TEXT needs a value")
                if role == "AXSlider":  # Safari ignores AXValue on <input type=range>: drag, then arrow keys
                    if not self._set_slider(el, text):
                        raise RuntimeError("The slider did not reach that value")
                    self.typed_via = "slider-drag"
                else:
                    from spacedive.act import typing

                    def click_centre() -> None:  # the pixel path: only when focus is refused, or for keys (app not in front)
                        x, y = self._resolve(action)
                        self._pointer_click(x, y) if mouse.mode() == "mouse" else self._click(x, y)

                    # focus → insert at the caret → set the value → keys to the app in front (spacedive/act/typing.py)
                    self.typed_via = typing.type_into(el, text, goal=getattr(self, "goal_hint", ""), role=role, pid=page["pid"],
                                                      click=click_centre)
        else:
            raise ValueError("Unknown action kind")
        self.after_input = action if kind != "wait" else None
        self._input_sent()
        return {"executed": action["id"]}

    def _live_rect(self, node: Any) -> dict[str, float]:
        el = self.identity.nodes.get(node) if type(node) is int else None
        vals = _multi(el, ["AXPosition", "AXSize"]) if el is not None else None
        pos, size = (_point(vals[0]), _size(vals[1])) if vals else (None, None)
        if not pos or not size or size[0] <= 0 or size[1] <= 0:
            raise StaleScreen("Drag element disappeared. Observe again.")
        return {"x": pos[0], "y": pos[1], "w": size[0], "h": size[1]}

    def drag(self, action: dict[str, Any], page: dict[str, Any], sink: Any = None) -> dict[str, Any]:
        """Press on the source element, glide (eased, ≥ 12 steps) and release on the target element or point.
        Geometry is read live (not from the observation), both ends must be on the confined display."""
        from spacedive.act import drag as gesture

        if action.get("node") is None:
            # The source was read on-device (no AX element): its box, as observed on this same, still-current screen.
            if not action.get("from") or not action.get("rect"):
                raise ValueError("A drag needs a source element or point")
            if not self.fresh(page):
                raise StaleScreen("Screen changed since this decision. Observe again.")
        elif not self.fresh(page, {"kind": "click", "node": action["node"]}):
            raise StaleScreen("Screen changed since this decision. Observe again.")
        if actions.frontmost_pid() != page["pid"]:
            raise StaleScreen("Another app came to the front. Observe again.")
        src = self._live_rect(action["node"]) if action.get("node") is not None else dict(action["rect"])
        if action.get("to_node") is not None:
            end = gesture.drop_point(src, self._live_rect(action["to_node"]), action.get("mode") or "centre")
        elif action.get("to"):
            end = (float(action["to"]["x"]), float(action["to"]["y"]))
        else:
            raise ValueError("A drag needs a target element or point")
        start = gesture.centre(src) if action.get("node") is not None else (float(action["from"]["x"]), float(action["from"]["y"]))
        if not _inside(self.display, *start) or not _inside(self.display, *end):
            raise StaleScreen("Drag start or end is outside the confined display. Observe again.")
        self.owned.add(page["pid"])
        if sink is None and mouse.mode() == "mouse":
            mouse.glide(*start)  # the cursor travels to the item first, then picks it up
        gesture.perform(start, end, sink=sink)
        self.after_input = {"kind": "click"}
        self._input_sent()
        return {"executed": "drag", "from": start, "to": end}

    def pointer(self, op: str, action: dict[str, Any], page: dict[str, Any], sink: Any = None) -> dict[str, Any]:
        """A pointer gesture (spacedive/act/pointer.py) at the live centre of the action's node, else its observed rect."""
        rect = None
        if action.get("node") is not None:
            try:
                rect = self._live_rect(action["node"])
            except StaleScreen:
                rect = None
        rect = rect or action.get("rect")
        if not rect:
            raise StaleScreen("Gesture target has no position. Observe again.")
        x, y = rect["x"] + rect["w"] / 2, rect["y"] + rect["h"] / 2
        return self.pointer_at(op, x, y, page, sink=sink)

    def pointer_at(self, op: str, x: float, y: float, page: dict[str, Any], sink: Any = None) -> dict[str, Any]:
        from spacedive.act import pointer

        if not _inside(self.display, x, y):
            raise StaleScreen("Point is outside the confined display. Observe again.")
        if actions.frontmost_pid() != page["pid"]:
            raise StaleScreen("Another app came to the front. Observe again.")
        self.owned.add(page["pid"])
        pointer.gesture(op, x, y, sink=sink)
        self.after_input = {"kind": "click"}
        self._input_sent()
        return {"executed": op, "x": x, "y": y}

    def select_text(self, want: str, page: dict[str, Any], sink: Any = None) -> dict[str, Any] | None:
        """Select `want` where it is shown: the text node holding it, its bounds from AXBoundsForRange, then a
        double-click (one word) or a press-drag-release across it. None when no node exposes the text bounds."""
        if actions.frontmost_pid() != page["pid"]:
            raise StaleScreen("Another app came to the front. Observe again.")
        low = want.lower()
        best = None
        for node_id, el in list(self.identity.nodes.items()):
            if _str(_attr(el, "AXRole")) not in ("AXStaticText", "AXTextArea", "AXTextField"):
                continue
            text = _str(_attr(el, "AXValue"))
            i = text.lower().find(low) if text else -1
            if i < 0:
                continue
            rect = _range_bounds(el, i, len(want))
            if rect and _inside(self.display, rect["x"] + rect["w"] / 2, rect["y"] + rect["h"] / 2):
                if best is None or len(text) < best[1]:
                    best = (rect, len(text))
        if best is None:
            return None
        rect = best[0]
        from spacedive.act import drag as gesture
        from spacedive.act import pointer

        self.owned.add(page["pid"])
        y = rect["y"] + rect["h"] / 2
        if " " not in want.strip():
            pointer.gesture(pointer.DOUBLE, rect["x"] + rect["w"] / 2, y, sink=sink)
        else:
            gesture.perform((rect["x"] + 1, y), (rect["x"] + rect["w"] - 1, y), sink=sink, hold_s=0.05, dwell_s=0.05)
        self.after_input = {"kind": "click"}
        self._input_sent()
        return {"executed": "select", "rect": rect}

    def _set_slider(self, el: Any, text: str) -> bool:
        """Set a slider to a number the way a person does: drag the thumb there, then arrow keys for the last steps.
        (Safari ignores AXValue writes on <input type=range>; a drag and keys fire its input/change events.)"""
        from spacedive.act import drag as gesture
        from spacedive.act import pointer

        try:
            target = float(str(text).strip().rstrip("%").replace(",", "."))
        except ValueError:
            return False
        lo, hi = _num(_attr(el, "AXMinValue")), _num(_attr(el, "AXMaxValue"))
        cur = _num(_attr(el, "AXValue"))
        pos, size = _point(_attr(el, "AXPosition")), _size(_attr(el, "AXSize"))
        if None in (lo, hi, cur) or not pos or not size or hi <= lo:
            return bool(AS.AXUIElementSetAttributeValue(el, "AXValue", target) == 0)
        rect = {"x": pos[0], "y": pos[1], "w": size[0], "h": size[1]}
        start = pointer.slider_point(rect, lo, hi, cur)
        end = pointer.slider_point(rect, lo, hi, target)
        gesture.perform(start, end, hold_s=0.08, dwell_s=0.08)
        time.sleep(0.1)
        AS.AXUIElementSetAttributeValue(el, "AXFocused", True)  # the arrow keys below must reach the slider
        for _ in range(40):  # fine-tune: one arrow press = one step
            now = _num(_attr(el, "AXValue"))
            if now is None or abs(now - target) < 0.5:
                break
            actions.press("arrow_right" if now < target else "arrow_left")
            time.sleep(0.03)
        now = _num(_attr(el, "AXValue"))
        return now is not None and abs(now - target) <= max(1.0, (hi - lo) / 100)

    def click_at(self, x: float, y: float, page: dict[str, Any], count: int = 1) -> dict[str, Any]:
        """Vision fallback: click a screen point found on a screenshot. Same app and screen as decided, on the display."""
        if not _inside(self.display, x, y):
            raise StaleScreen("Point is outside the confined display. Observe again.")
        if actions.frontmost_pid() != page["pid"]:
            raise StaleScreen("Another app came to the front. Observe again.")
        self.owned.add(page["pid"])
        self._pointer_click(x, y, count=count)
        self.after_input = {"kind": "click"}
        self._input_sent()
        return {"executed": "LOOK_AND_CLICK", "x": x, "y": y}

    def _input_sent(self) -> None:
        self.input_t = time.monotonic()
        if self.watcher is not None:
            self.watcher.mark_own()

    def changed_since(self, page: dict[str, Any]) -> Any:
        """A MAJOR change the watcher saw after `page` was read (dialog, window, app, menu, page load), or None."""
        t = page.get("observed_t") if isinstance(page, dict) else None
        if self.watcher is None or not t:
            return None
        return self.watcher.major_since(t)

    def _pointer_click(self, x: float, y: float, button: str = "left", count: int = 1) -> None:
        """SPACEDIVE_CLICK=mouse: the real cursor glides there (eased) and clicks; ax: an instant event click."""
        if mouse.mode() == "mouse":
            mouse.click(x, y, button=button, count=count)
        else:
            self._click(x, y, button=button, count=count)

    # -------------------------------------------------------------- input primitives

    @staticmethod
    def _click(x: float, y: float, button: str = "left", count: int = 1) -> None:
        """An event click at (x, y). Background mode (spacedive/act/run_mode.py): the events go to the app in front only
        (CGEventPostToPid), with no move event, so the user's pointer stays where it is."""
        from spacedive.act import run_mode

        pid = actions.frontmost_pid() if run_mode.background() else 0

        def post(ev: Any) -> None:
            if pid:
                synth_post(ev, pid=pid, Q=Quartz)
            else:
                synth_post(ev, Q=Quartz)

        if not pid:
            _own_move(x, y)
            move = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventMouseMoved, (x, y), Quartz.kCGMouseButtonLeft)
            synth_post(move, Q=Quartz)
            time.sleep(0.01)
        if button == "right":
            types, btn = (Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp), Quartz.kCGMouseButtonRight
        else:
            types, btn = (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp), Quartz.kCGMouseButtonLeft
        for click in range(1, max(1, count) + 1):
            for t in types:
                ev = Quartz.CGEventCreateMouseEvent(None, t, (x, y), btn)
                Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, click)
                post(ev)
                time.sleep(0.01)

    @staticmethod
    def _chord(keycode: int, flags: int) -> None:
        for down in (True, False):
            ev = Quartz.CGEventCreateKeyboardEvent(None, keycode, down)
            Quartz.CGEventSetFlags(ev, flags)
            synth_post(ev, Q=Quartz)
            time.sleep(0.005)

    @staticmethod
    def type_unicode(text: str, chunk: int = 20) -> None:
        for line_no, line in enumerate(text.split("\n")):
            if line_no:
                for down in (True, False):
                    synth_post(Quartz.CGEventCreateKeyboardEvent(None, 36, down), Q=Quartz)
                time.sleep(0.01)
            for i in range(0, len(line), chunk):
                part = line[i:i + chunk]
                for down in (True, False):
                    ev = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
                    Quartz.CGEventKeyboardSetUnicodeString(ev, len(part), part)
                    synth_post(ev, Q=Quartz)
                time.sleep(0.008)

    def view(self) -> dict[str, float]:
        """The rectangle the inspector shows: the confined display, else the main display."""
        if self.display is not None:
            x, y, w, h = self.display
        else:
            f = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
            x, y, w, h = f.origin.x, f.origin.y, f.size.width, f.size.height
        return {"x": x, "y": y, "w": w, "h": h}

    @staticmethod
    def screenshot(view: dict[str, float] | None = None, max_side: int | None = None) -> str:
        """JPEG screenshot of the view as base64. The click policy never consumes it; the vision
        fallback (AUTODO_VISION) does, scaled down to `max_side` pixels (Spacedive takes at most 1568)."""
        import base64
        import tempfile

        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as f:
            path = Path(f.name)
        region = ["-R", f"{view['x']:.0f},{view['y']:.0f},{view['w']:.0f},{view['h']:.0f}"] if view else []
        subprocess.run(["screencapture", "-x", "-t", "jpg", *region, str(path)], check=False)
        if max_side and path.exists():
            subprocess.run(["sips", "-Z", str(int(max_side)), str(path)], check=False, capture_output=True)
        data = path.read_bytes() if path.exists() else b""
        path.unlink(missing_ok=True)
        return base64.b64encode(data).decode()

    def close(self) -> None:
        self.identity.reset()
