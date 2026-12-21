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
from spacedive.act.synth import key_event, mouse_event, set_flags, source  # explicit modifier flags, one shared source

import hashlib
import json
import math
import os
import re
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
SCROLL_TO = (0, 25, 33, 50, 67, 75, 100)  # jump targets offered when the scroll bar tells where the page is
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
    "AXVisibleChildren", "AXRoleDescription", "AXIdentifier",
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


class Refused(StaleScreen):
    """The decided step cannot run as asked (a greyed-out control, an app that is not installed). Nothing was sent;
    the reason goes back to the next decision like a changed screen does."""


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
        s = (v if v.isascii() else _visible(v)).strip()
        return s if len(s) <= limit else s[:limit] + "…"
    return ""


def _visible(s: str) -> str:
    """Drop invisible format characters (zero-width spaces, direction marks, soft hyphens, BOM) that web pages put in
    labels: "Send\u200b" must read and match as "Send". The emoji joiner stays, it is part of the emoji."""
    import unicodedata

    return "".join(c for c in s if c == "\u200d" or unicodedata.category(c) != "Cf")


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


AX_CANNOT_COMPLETE = -25204  # kAXErrorCannotComplete: the app did not answer in time (busy or hung)
SYSTEM_AX_TIMEOUT_S = 1.0    # any Accessibility read waits at most this long (macOS default: 6 s)
APP_AX_TIMEOUT_S = 0.5       # the front app's own element: a hung app must not hold up Esc or the next read


def _ax_timeout(el: Any, seconds: float) -> None:
    try:
        AS.AXUIElementSetMessagingTimeout(el, float(seconds))
    except Exception:  # noqa: BLE001
        pass


def _attr_err(el: Any, name: str) -> tuple[int, Any]:
    """(AX error, value): 0 and the value, or the error (AX_CANNOT_COMPLETE when the app does not answer)."""
    try:
        err, v = AS.AXUIElementCopyAttributeValue(el, name, None)
    except Exception:  # noqa: BLE001
        return -1, None
    return int(err), (v if err == 0 else None)


def front_window(app_el: Any) -> tuple[Any, int]:
    """The window to read and act in, and the AX error that ended the search (0 = none). The focused window; else
    the main window; else the window of the focused element; else the first window. Some apps (a document closed,
    a palette focused, Electron between windows) report no focused window while one is plainly open."""
    err, win = _attr_err(app_el, "AXFocusedWindow")
    if err == AX_CANNOT_COMPLETE:
        return win, err
    if win is not None and not _tucked_away(win):
        return win, err
    for name in ("AXMainWindow",):
        e, win = _attr_err(app_el, name)
        if e == AX_CANNOT_COMPLETE:
            return win, e
        if win is not None and not _tucked_away(win):
            return win, e
    e, focused = _attr_err(app_el, "AXFocusedUIElement")
    if e == AX_CANNOT_COMPLETE:
        return None, e
    if focused is not None:
        e, win = _attr_err(focused, "AXWindow")
        if e == AX_CANNOT_COMPLETE:
            return win, e
        if win is not None and not _tucked_away(win):
            return win, e
    e, wins = _attr_err(app_el, "AXWindows")
    if e == AX_CANNOT_COMPLETE:
        return None, e
    for w in _list(wins):
        if _str(_attr(w, "AXRole")) == "AXWindow" and not _tucked_away(w):
            return w, 0
    return None, 0


def _tucked_away(win: Any) -> bool:
    """A minimized or hidden window: nothing in it can be seen, and a pointer click there hits what is behind."""
    return _bool(_attr(win, "AXMinimized")) is True or _bool(_attr(win, "AXHidden")) is True


def only_minimized(app_el: Any) -> bool:
    """The app has windows, and every one of them is minimized (or hidden)."""
    wins = [w for w in _list(_attr(app_el, "AXWindows")) if _str(_attr(w, "AXRole")) == "AXWindow"]
    return bool(wins) and all(_tucked_away(w) for w in wins)


def unminimize_first(app_el: Any) -> bool:
    """Bring back the app's first minimized window (the way a Dock click does). True when one was restored."""
    for w in _list(_attr(app_el, "AXWindows")):
        if _bool(_attr(w, "AXMinimized")) is True:
            try:
                return AS.AXUIElementSetAttributeValue(w, "AXMinimized", False) == 0
            except Exception:  # noqa: BLE001
                return False
    return False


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
    try:
        if not (math.isfinite(float(x)) and math.isfinite(float(y))):
            return False  # NaN / infinity from a broken read is on no screen
    except (TypeError, ValueError):
        return False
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
    ident: str = ""  # AXIdentifier (a developer's id: "deleteButton", "send"), never shown, kept for the safety gate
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
        self.not_responding = False  # the app stopped answering mid-walk (kAXErrorCannotComplete): the walk ended
        self.media: list[dict[str, float]] = []  # video players, screen shares, picture-in-picture: look, never click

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
        try:
            err, raw = AS.AXUIElementCopyMultipleAttributeValues(el, ATTRS, 0, None)
        except Exception:  # noqa: BLE001
            return None
        if err == AX_CANNOT_COMPLETE:
            # The app is busy or hung: every further read would wait the full timeout. End the walk here.
            self.not_responding = self.truncated = True
            self.deadline = 0.0
            return None
        if err != 0 or raw is None:
            return None
        vals = list(raw)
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
            ident=_str(vals[16], 80) if len(vals) > 16 else "",
        )
        if node.subrole == SECURE:
            node.value = ""  # a password field's text is never read: not into a prompt, a log or a done check
        if visible and is_media(node):
            self.media.append({"x": frame[0], "y": frame[1], "w": frame[2], "h": frame[3]})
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


MEDIA_ROLES = {"AXVideo", "AXMedia", "AXMovie"}
MEDIA_WORDS = re.compile(r"\b(video|player|screen ?share|screensharing|bildschirmfreigabe|picture.in.picture|pip)\b", re.I)
MEDIA_MIN = (80.0, 60.0)  # smaller than this is a control (a play button), not a picture of something


def is_media(n: "Node") -> bool:
    """A video, a player or a shared screen: buttons seen inside it are pictures of buttons, not real ones.
    Embedded web pages (AXWebArea) are real content and never count."""
    if n.role == "AXWebArea" or not n.frame or n.frame[2] < MEDIA_MIN[0] or n.frame[3] < MEDIA_MIN[1]:
        return False
    if n.role in MEDIA_ROLES:
        return True
    if n.role in ("AXGroup", "AXImage", "AXLayoutArea", "AXUnknown", "AXScrollArea"):
        return bool(MEDIA_WORDS.search(f"{n.ident} {n.desc} {n.role_desc}"))
    return False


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


def _names(n: Node) -> dict[str, Any]:
    """Every name the element carries (title, description, help, placeholder, developer id), for the safety gate:
    an icon button labelled only by its id or help ("delete", "send") is still recognised."""
    names = list(dict.fromkeys(x for x in (n.title, n.desc, n.help, n.placeholder, n.ident) if x))
    return {"names": names} if names else {}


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
        if n.visible and not n.enabled and (n.editable or _clickable(n)) and not in_click:
            # A greyed-out control: listed and marked, so the decision knows it is there and why nothing happens;
            # acting on it is refused (Desktop.act).
            node_id = ids.get(n.el)
            nodes[node_id] = n
            label = n.name() or _in_context(n)
            acts.append({"node": node_id, "role": n.role.removeprefix("AX").lower(), "label": f"{label} (disabled)",
                         "rect": {"x": n.frame[0], "y": n.frame[1], "w": n.frame[2], "h": n.frame[3]},  # type: ignore[index]
                         "value": n.value, "kind": "fill" if n.editable else "click", "disabled": True, **_state(n),
                         **_names(n), **({"area": area} if area else {})})
        elif n.visible and n.enabled:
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
                if n.focused:
                    base["focused"] = True  # what Return or Space would act on
                base.update(_names(n))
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
    semantics = [{k: v for k, v in a.items() if k not in ("rect", "screen_id", "focused", "names")} for a in state["actions"]]
    content = {"app": state["app"], "title": state["title"], "text": state["text"], "actions": semantics}
    return hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode()).hexdigest()


def no_app_line(app: str, apps: list[str] | None = None, index: Any = None) -> str:
    """Why `app` could not be opened, in words that help: two apps match ("say the full name"), or near misses."""
    from spacedive.act import app_names

    try:
        bundles = (index or app_names._INDEX).apps()
    except Exception:  # noqa: BLE001
        bundles = []
    tied = app_names.ties(app, bundles) if bundles else []
    if tied:
        return f"“{app}” matches {' and '.join(tied[:3])}. Say the full name."
    near = app_names.suggest(app, bundles or list(apps or []))
    line = f"No app named “{app}” is installed on this Mac."
    return f"{line} Did you mean {', '.join(near)}?" if near else line


LOADING_TITLE = re.compile(r"loading|connecting|please wait|wird geladen|verbinde|bitte warten|starting", re.I)


def wait_for_window(app: str, pid: int, *, front_window_of: Any = None, reopen: Any = None,
                    sleep: Any = time.sleep, clock: Any = time.monotonic, first_s: float = 3.0,
                    again_s: float = 2.0) -> dict[str, Any]:
    """After an app came to the front: wait until it shows a real window (≥ 50 pt, not one titled "Loading…").
    None within `first_s`: reopen it once (a Dock click: unhides, un-minimizes, makes a window), then `again_s` more.
    Still none: Refused, so the next step is not decided on an empty screen."""
    if front_window_of is None:
        from spacedive.see import screen

        front_window_of = screen.front_window

    def poll(seconds: float) -> dict[str, Any] | None:
        end = clock() + seconds
        last = None
        while True:
            try:
                w = front_window_of(pid)
            except Exception:  # noqa: BLE001  (no window list: cannot tell, go on as before)
                return {"title": ""}
            if w is not None:
                last = w
                if not LOADING_TITLE.search(str(w.get("title") or "")):
                    return w
            if clock() >= end:
                return last  # still loading at the cap: a window is there, go on
            sleep(0.05)

    win = poll(first_s)
    if win is None:
        (reopen or actions.open_app)(app)
        win = poll(again_s)
    if win is None:
        raise Refused(f"{app} is open but shows no window.")
    return win


def _active_displays() -> list[tuple[tuple[float, float, float, float], bool, bool]]:
    """(rect, is main, is built-in) for each active display, mirrors left out (a mirror shares its source's rect, so
    "left" and "right" would name the same screen)."""
    _err, ids, _n = Quartz.CGGetActiveDisplayList(16, None, None)
    out = []
    for d in ids or []:
        try:
            if int(Quartz.CGDisplayMirrorsDisplay(d)) != 0:
                continue
        except Exception:  # noqa: BLE001
            pass
        b = Quartz.CGDisplayBounds(d)
        try:
            builtin = bool(Quartz.CGDisplayIsBuiltin(d))
        except Exception:  # noqa: BLE001
            builtin = False
        out.append(((b.origin.x, b.origin.y, b.size.width, b.size.height), bool(Quartz.CGDisplayIsMain(d)), builtin))
    return out


def displays_now() -> tuple:
    """The active display rects, sorted: compared before input to notice a monitor plugged, unplugged or moved."""
    try:
        return tuple(sorted(r for r, _m, _b in _active_displays()))
    except Exception:  # noqa: BLE001
        return ()


def display_bounds(which: str | None) -> tuple[float, float, float, float] | None:
    """Screen rectangle of one monitor: 'left' / 'right' / 'above' / 'below' / 'main' / 'external' / an index, or
    None for all. Mirrored displays count once."""
    if not which or which in ("all", "any"):
        return None
    rects = [(r, main) for r, main, _b in _active_displays()]
    if not rects:
        return None
    if which == "main":
        return next((r for r, main in rects if main), rects[0][0])
    if which == "external":
        ext = [r for r, _m, builtin in _active_displays() if not builtin]
        return ext[0] if ext else None
    if which == "left":
        return min((r for r, _ in rects), key=lambda r: r[0])
    if which == "right":
        return max((r for r, _ in rects), key=lambda r: r[0])
    if which == "above":
        return min((r for r, _ in rects), key=lambda r: r[1])
    if which == "below":
        return max((r for r, _ in rects), key=lambda r: r[1])
    if which.isdigit():
        ordered = sorted((r for r, _ in rects), key=lambda r: (r[0], r[1]))
        return ordered[min(int(which), len(ordered) - 1)]
    raise ValueError(f"Unknown display {which!r}: use left, right, above, below, main, external, or an index")


KEY_NAMES: dict[str, str] = {
    "enter": "Return", "escape": "Escape", "tab": "Tab", "arrow_down": "Down arrow", "arrow_up": "Up arrow",
    "backspace": "Backspace", "send_message": "Command-Return", "new_tab": "Command-T", "address_bar": "Command-L",
    "arrow_left": "Left arrow", "arrow_right": "Right arrow", "space": "Space", "copy": "Command-C",
    "paste": "Command-V", "cut": "Command-X", "undo": "Command-Z", "select_all": "Command-A", "save": "Command-S",
    "find": "Command-F", "new": "Command-N", "close_tab_or_window": "Command-W", "help_search": "Shift-Command-/",
    "open_file": "Command-O", "settings": "Command-Comma",
}


def display_for(frame: tuple[float, float, float, float] | None,
                displays: list[tuple[float, float, float, float]]) -> tuple[float, float, float, float] | None:
    """The display holding the centre of `frame` (screen points, top-left origin; a display left of or above the
    main one has negative x or y). Centre on no display: the one the window overlaps most. None: no frame/display."""
    if not frame or not displays:
        return None
    cx, cy = frame[0] + frame[2] / 2, frame[1] + frame[3] / 2
    for d in displays:
        if d[0] <= cx < d[0] + d[2] and d[1] <= cy < d[1] + d[3]:
            return d
    best = max(displays, key=lambda d: _intersect(d, frame)[2] * _intersect(d, frame)[3])
    return best if _intersect(best, frame)[2] * _intersect(best, frame)[3] > 0 else None


def screen_controls(name: str, on_screen: bool, scroll: tuple[dict[str, float] | None, float | None],
                    apps: list[str], keys: bool | None = None) -> list[dict[str, Any]]:
    """The non-element controls every screen offers: scroll (when there is room), wait, keys, other apps.
    A window that is not on the confined display offers nothing to press into: only OPEN_APP and wait."""
    acts: list[dict[str, Any]] = []
    if on_screen:
        scroll_target, position = scroll
        where = f" (the page is now {round(position * 100)} % of the way down)" if position is not None else ""
        if position is None or position < 0.999:
            acts.append({"id": "scroll_down", "kind": "scroll", "label": "Scroll down" + where, "delta": SCROLL_PIXELS, "at": scroll_target})
        if position is None or position > 0.001:
            acts.append({"id": "scroll_up", "kind": "scroll", "label": "Scroll up" + where, "delta": -SCROLL_PIXELS, "at": scroll_target})
        if position is not None:  # any spot of a long page in one step: "the middle", "a third down", "near the end"
            for pct in SCROLL_TO:
                if abs(position * 100 - pct) > 4:
                    acts.append({"id": f"scroll_to_{pct}", "kind": "scroll", "to": pct / 100, "at": scroll_target,
                                 "label": f"Jump to {pct} % of the page's length{where}"})
    acts.append({"id": "wait", "kind": "wait", "label": "Wait for the screen to update"})
    if on_screen if keys is None else keys:
        for key, desc in KEYS.items():
            # "short": the key's plain name (what a safety question shows); "help": what it does (for the decision)
            acts.append({"id": f"key:{key}", "kind": "key", "label": desc, "key": key,
                         "short": KEY_NAMES.get(key, key.replace("_", " ").capitalize()), "help": desc})
    for app in apps:
        if app != name or not on_screen:
            acts.append({"id": f"app:{app}", "kind": "open_app", "label": app, "app": app})
    return acts


def assemble_state(name: str, pid: int, title: str, root: "Node | None", extra: list["Node"], identity: "Identity",
                   apps: list[str], scroll: tuple[dict[str, float] | None, float | None], *, page_key: Any,
                   guard_of: Any, truncated: bool = False, visited: int = 0,
                   offscreen: list["Node"] | None = None, keys: bool | None = None) -> dict[str, Any]:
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
    acts += screen_controls(name, root is not None, scroll, apps, keys=keys)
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


SHIFT_FLAG = 0x20000  # kCGEventFlagMaskShift


def utf16_len(s: str) -> int:
    """Length in UTF-16 units (what a key event's character string is counted in: an emoji is 2, 👋🏽 is 4)."""
    return len(s.encode("utf-16-le")) // 2


def _joins(prev: str, ch: str) -> bool:
    """`ch` belongs to the same visible character as `prev` (accent, skin tone, emoji joiner, flag half, keycap)."""
    import unicodedata

    o, p = ord(ch), ord(prev)
    if unicodedata.combining(ch) or 0xFE00 <= o <= 0xFE0F or 0x1F3FB <= o <= 0x1F3FF or 0xE0020 <= o <= 0xE007F:
        return True
    if o in (0x200D, 0x20E3) or p == 0x200D:
        return True
    return unicodedata.category(ch) in ("Mn", "Me", "Mc")


def graphemes(text: str) -> list[str]:
    out: list[str] = []
    flag_open = False
    for ch in text:
        regional = 0x1F1E6 <= ord(ch) <= 0x1F1FF
        if out and (_joins(out[-1][-1], ch) or (regional and flag_open)):
            out[-1] += ch
            flag_open = False
        else:
            out.append(ch)
            flag_open = regional
    return out


def utf16_chunks(text: str, limit: int = 20) -> list[str]:
    """Pieces of at most `limit` UTF-16 units, cut only between visible characters (a character longer than the
    limit, a long emoji sequence, is cut between code points, never inside a surrogate pair)."""
    parts: list[str] = []
    cur, n = "", 0
    for g in graphemes(text):
        size = utf16_len(g)
        if size > limit:
            if cur:
                parts.append(cur)
                cur, n = "", 0
            for ch in g:
                w = utf16_len(ch)
                if n + w > limit:
                    parts.append(cur)
                    cur, n = "", 0
                cur, n = cur + ch, n + w
            continue
        if n + size > limit:
            parts.append(cur)
            cur, n = "", 0
        cur, n = cur + g, n + size
    if cur:
        parts.append(cur)
    return parts


def mask_secrets(data: bytes, view: dict[str, float] | None) -> bytes:
    """Password fields blacked out of a screenshot before it leaves this Mac (spacedive/see/mask.py, when present)."""
    if not data:
        return data
    try:
        from spacedive.see import mask  # type: ignore[attr-defined]
    except ImportError:
        return data
    try:
        fn = getattr(mask, "mask_jpeg", None)
        if callable(fn):
            out = fn(data, view)
            return bytes(out) if isinstance(out, (bytes, bytearray)) and out else data
    except Exception as e:  # noqa: BLE001  (the mask broke: no picture rather than one with a password in it)
        print(f"  · screenshot dropped, password mask failed: {e}", flush=True)
        return b""
    return data


class Desktop:
    watcher = None  # class defaults: a Desktop made without __init__ (tests, tools) simply is not watched
    settle_reads = 0  # reads of the window the last observe after an input took (1 = judged from the settled read)
    input_t = 0.0

    def __init__(self, apps: list[str] | None = None, display: str | None = None) -> None:
        if not AS.AXIsProcessTrusted():
            raise SystemExit("Accessibility permission missing: System Settings → Privacy & Security → Accessibility → add your terminal.")
        self.system = AS.AXUIElementCreateSystemWide()
        # A busy app (Xcode, Excel, a hung browser tab) must not freeze every read for seconds: on the system-wide
        # element this sets the default for every element; the front app's own element gets a shorter one (_front).
        _ax_timeout(self.system, SYSTEM_AX_TIMEOUT_S)
        self._front_frame: tuple[float, float, float, float] | None = None
        # Everything observed and touched stays on this monitor; windows are moved onto it first.
        self.display_which = display if display is not None else os.environ.get("AGENT_DISPLAY")
        self.display = display_bounds(self.display_which)
        self.display_key = displays_now() if self.display is not None else ()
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
        if el is not None:
            _ax_timeout(el, APP_AX_TIMEOUT_S)
        if pid and pid not in self._enabled_ax:
            # Chromium/Electron apps expose web content only when an assistive client asks; native apps are left
            # alone, and what we turn on is turned off again on exit (spacedive/see/ax_enable.py).
            from spacedive.see import ax_enable

            try:
                if ax_enable.enable(pid) != "failed":  # a refused set is asked again later
                    self._enabled_ax.add(pid)
            except Exception:  # noqa: BLE001
                self._enabled_ax.add(pid)
        return name, pid, el

    @staticmethod
    def _pid_of(name: str) -> int:
        """The running app `name` means: its own name, the name `open -a` uses, or a translated name ("Rechner")."""
        from spacedive.act import app_names

        wanted = {name.lower(), (app_names.resolve(name) or name).lower()}
        running = list(NSWorkspace.sharedWorkspace().runningApplications())
        for a in running:
            if str(a.localizedName()).lower() in wanted:
                return int(a.processIdentifier())
        for a in running:
            if app_names.same_app(str(a.localizedName()), name):
                return int(a.processIdentifier())
        return 0

    def _settle(self) -> str:
        """Wait for the screen to answer our last input. Returns "settled" when the watcher saw the change our input
        caused begin and end (the next read shows the result), else "" (nothing seen yet, or not watched)."""
        if not self.after_input:
            return ""
        action, self.after_input = self.after_input, None
        kind = action["kind"]
        # Read-only waits, after execution was logged. AppKit menus/sheets animate ~100 ms.
        first = {"click": 0.08, "fill": 0.12, "key": 0.08, "scroll": 0.15, "open_app": 0.4}.get(kind, 0.05)
        if self.watcher is not None and self.input_t:
            # Watched: return when the burst of changes our input caused is over (a menu opened, a page loaded),
            # not after a fixed time. Nothing changed within `first`: the same short wait as before.
            self.watcher.settle(self.input_t, first=first, cap=SETTLE_MAX_S)
            return "settled" if getattr(self.watcher, "last_settle", "") == "settled" else ""
        time.sleep(first)
        return ""

    def observe(self, screenshot: bool = False) -> dict[str, Any]:
        settling = self.after_input is not None
        how = self._settle()
        if self._pending is not None:
            page, self._pending = self._pending, None
            return page
        state = self._snapshot(screenshot)
        if settling and how == "settled":
            # The step is judged from the read taken right after the input settled: the watcher saw the change it
            # caused start and stop, so a second read to confirm it would only add its own time (one more walk of
            # the window plus SETTLE_STEP_S) to every step that changed something.
            self.settle_reads = 1
            return state
        if settling:
            # Wait for useful state: after an action, keep reading until two consecutive
            # snapshots agree (page loads, menus, sheets), capped so a live page cannot stall us.
            deadline = time.perf_counter() + SETTLE_MAX_S
            self.settle_reads = 1
            while time.perf_counter() < deadline:
                time.sleep(SETTLE_STEP_S)
                again = self._snapshot(screenshot)
                self.settle_reads += 1
                if again["marker"] == state["marker"]:
                    return again
                state = again
        return state

    display_which: str | None = None
    display_key: tuple = ()
    _win: Any = None

    def _refresh_display(self, now: tuple | None = None) -> None:
        """Confined to one display (AGENT_DISPLAY): a monitor plugged, unplugged or rearranged since the rect was read
        moves or removes it. Read the rect again; when that display is gone, drop the confinement and say so."""
        if not self.display_which or self.display_which in ("all", "any"):
            return
        now = displays_now() if now is None else now
        if not now or now == self.display_key:
            return
        self.display_key = now
        try:
            rect = display_bounds(self.display_which)
        except Exception:  # noqa: BLE001
            rect = None
        if rect is None:
            print(f"  · display {self.display_which!r} is gone: working on every display now", flush=True)
        self.display = rect

    def _snapshot(self, screenshot: bool = False) -> dict[str, Any]:
        self._refresh_display()
        name, pid, app_el = self._front()
        if pid != self.pid:
            self.identity.reset()
            self.pid = pid
        self.identity.begin()
        walker = Walker()
        root: Node | None = None
        title = ""
        extra: list[Node] = []
        hung = False
        win = None
        minimized = False
        if app_el is not None:
            win, err = front_window(app_el)
            hung = err == AX_CANNOT_COMPLETE
            minimized = win is None and not hung and only_minimized(app_el)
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
            if not hung and not walker.not_responding and not any(n.role == "AXMenu" for n in extra):
                extra += self._foreign_menus(pid, walker)
        scroll = self._scroll_target(walker.scroll_areas, root) if root is not None else (None, None)
        self._front_frame = root.frame if root is not None else None
        # Keys go to whatever app is in front: offered whenever one is, even with no window to read (unless the
        # task is confined to a display and nothing of this app could be read there).
        keys = bool(pid) and (root is not None or self.display is None)
        self._win = win
        window_id = self.identity.get(win) if win is not None else None  # CFEqual identity: same window, same id
        state = assemble_state(name, pid, title, root, extra, self.identity, self.apps, scroll,
                               page_key=lambda: self._page_key(pid, title, walker.text_fields), guard_of=self._guard_of,
                               truncated=walker.truncated, visited=walker.visited, offscreen=walker.offscreen, keys=keys)
        state["window_id"] = window_id
        state["window_frame"] = root.frame if root is not None else None
        state["displays"] = displays_now()
        if walker.media:
            from spacedive.brain.multimodal import MEDIA_NOTE

            state["media_regions"] = walker.media
            state["text"] = (state["text"] + "\n" + MEDIA_NOTE).strip()
        if minimized:
            state["minimized"] = True  # every window of the front app is minimized: open_app of it brings one back
        if hung or walker.not_responding:
            state["not_responding"] = True  # the app did not answer Accessibility in time: what was read is partial
        if root is not None and MENU_COMMANDS and not state.get("not_responding"):
            try:
                state["menu"] = self.menus.get(pid, app_el)
            except Exception:  # noqa: BLE001  (no menu bar: the window's own controls still work)
                state["menu"] = []
        state["view"] = self.view(self._front_frame)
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

        pid = page.get("pid")
        keys = shortcut_keys(str(action.get("shortcut") or ""))
        with actions.keys_for(pid):
            if keys is not None:
                actions.press_keys(*keys)
                return True
            name = str(action.get("title") or "").strip()
            if not name:
                return False
            actions.press("help_search")
            time.sleep(0.35)
            self.type_unicode(name)  # its target: the keys_for block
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

    def _scroll_to(self, frac: float, at: dict[str, float], tries: int = 12) -> None:
        """Bring the page to `frac` (0 top … 1 bottom) of its length: set the scroll bar when the app allows it, else
        wheel there, measuring after each turn how far one turn moved the page."""
        bar = getattr(self, "_scroll_bar", None)

        def pos() -> float | None:
            v = _attr(bar, "AXValue") if bar is not None else None
            return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None

        frac = min(1.0, max(0.0, frac))
        if bar is not None:
            try:
                AS.AXUIElementSetAttributeValue(bar, "AXValue", frac)
                time.sleep(0.15)
            except Exception:  # noqa: BLE001
                pass
        p = pos()
        per_px: float | None = None
        for _ in range(tries):
            if p is None or abs(p - frac) <= 0.02:
                return
            want = frac - p
            px = want / per_px if per_px else (SCROLL_PIXELS * 2 if want > 0 else -SCROLL_PIXELS * 2)
            px = max(-SCROLL_PIXELS * 8, min(SCROLL_PIXELS * 8, px))
            self._wheel(at, px)
            time.sleep(0.12)
            q = pos()
            if q is None or q == p:
                return  # the page does not move further (end reached, or it does not report)
            per_px = (q - p) / px
            p = q

    def _wheel(self, at: dict[str, float], delta: float, axis: str = "y") -> None:
        x, y = at["x"], at["y"]
        _own_move(x, y)
        Quartz.CGWarpMouseCursorPosition((x, y))
        time.sleep(0.02)
        step = 112 if delta > 0 else -112
        for _ in range(abs(int(delta)) // 112):
            if axis == "x":
                ev = Quartz.CGEventCreateScrollWheelEvent(source(Quartz), Quartz.kCGScrollEventUnitPixel, 2, 0, -step)
            else:
                ev = Quartz.CGEventCreateScrollWheelEvent(source(Quartz), Quartz.kCGScrollEventUnitPixel, 1, -step)
            synth_post(set_flags(ev, 0, Quartz), Q=Quartz)  # a held Control turns the wheel into screen zoom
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
            self._scroll_bar = bar  # a "jump to N %" step reads and sets it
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
            _ax_timeout(app_el, APP_AX_TIMEOUT_S)
            win, _err = front_window(app_el)
            why = page_key_changed(page["page_key"], pid, win, self.identity.nodes)
            if not why:
                why = self._other_window(page, win)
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

    def _other_window(self, page: dict[str, Any], win: Any) -> str:
        """Another window of the same app came to the front since the read (two "Untitled" documents look alike by
        title): the read window element must still be the front one."""
        want = self.identity.nodes.get(page.get("window_id")) if page.get("window_id") is not None else None
        if want is None or win is None:
            return ""
        try:
            same = bool(win == want)
        except Exception:  # noqa: BLE001
            return ""
        return "" if same else "another window of the app is in front"

    WINDOW_TOL = 2.0  # points: a window moved or resized more than this since the read is not where the decision was

    def _frame_ok(self, page: dict[str, Any]) -> bool:
        """For a click at a screen point (vision, pointer): the window is still where it was read, the same size,
        and the displays are the same. A point decided on a moved window would land beside the target."""
        old = page.get("window_frame")
        if old and page.get("pid"):
            app_el = AS.AXUIElementCreateApplication(int(page["pid"]))
            _ax_timeout(app_el, APP_AX_TIMEOUT_S)
            win, _err = front_window(app_el)
            vals = _multi(win, ["AXPosition", "AXSize"]) if win is not None else None
            pos, size = (_point(vals[0]), _size(vals[1])) if vals else (None, None)
            if pos and size:
                tol = self.WINDOW_TOL
                if abs(pos[0] - old[0]) > tol or abs(pos[1] - old[1]) > tol:
                    return False
                if abs(size[0] - old[2]) > tol or abs(size[1] - old[3]) > tol:
                    return False
        if "displays" in page and page["displays"] and displays_now() != tuple(page["displays"]):
            return False
        return True

    def _check_frame(self, page: dict[str, Any]) -> None:
        if not self._frame_ok(page):
            raise StaleScreen("The window moved or the display changed. Observe again.")

    def _point_belongs(self, x: float, y: float, pid: int) -> bool:
        """What sits at (x, y) belongs to app `pid` (or to us). A notification banner, a floating window of another
        app or a system popup there would take the click. Unsupported hit-testing counts as yes."""
        try:
            err, hit = AS.AXUIElementCopyElementAtPosition(self.system, x, y, None)
        except Exception:  # noqa: BLE001
            return True
        if err != 0 or hit is None:
            return True
        try:
            e, hit_pid = AS.AXUIElementGetPid(hit, None)
        except Exception:  # noqa: BLE001
            return True
        if e != 0 or not hit_pid:
            return True
        hit_pid = int(hit_pid)
        if hit_pid == int(pid) or hit_pid == os.getpid():
            return True
        try:  # our own overlay (the buddy app, the pointer) never blocks a click: it lets clicks through
            from AppKit import NSRunningApplication  # type: ignore

            from spacedive.see import screen

            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(hit_pid)
            owner = str(app.localizedName() or "") if app is not None else ""
            if hit_pid in screen.own_pids([{"kCGWindowOwnerName": owner, "kCGWindowOwnerPID": hit_pid}]):
                return True
        except Exception:  # noqa: BLE001
            pass
        return False

    def _point_ok(self, x: float, y: float, page: dict[str, Any]) -> None:
        """Before a click at a screen point: the window has not moved, and nothing else covers the point."""
        self._check_frame(page)
        if not self._point_belongs(x, y, page["pid"]):
            raise StaleScreen("Something else covers that spot. Observe again.")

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
        if action.get("disabled") and kind in ("click", "fill", "right_click", "double_click"):
            label = str(action.get("label") or "").removesuffix(" (disabled)")
            raise Refused(f"“{label}” is disabled (greyed out), so it cannot be used now. Do what enables it first, "
                          "or pick another control.")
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
            if action.get("to") is not None:
                self._scroll_to(float(action["to"]), {"x": x, "y": y})
            else:
                self._wheel({"x": x, "y": y}, action["delta"], action.get("axis") or "y")
        elif kind == "key":
            # Keys go to whichever app holds the keyboard: only while the app this was decided on still does.
            with actions.keys_for(page.get("pid")):
                if action.get("combo"):  # a shortcut the user named ("with command K"): exactly those keys
                    actions.press_keys(action["combo"][0], action["combo"][1])
                else:
                    actions.press(action["key"])
        elif kind == "open_app":
            app = action["app"]
            running = self._pid_of(app)
            if not running and not actions.open_app(app):
                raise Refused(no_app_line(app, getattr(self, "apps", None)))
            if not actions.focus_app(app, timeout=4.0):
                raise Refused(f"{app} did not come to the front. Look again before going on.")
            pid = self._pid_of(app) or actions.frontmost_pid()
            if pid:
                self.owned.add(pid)
                wait_for_window(app, pid)  # in front is not enough: a window must show (else Refused, said plainly)
            if self.display is not None and running and app.lower() in BROWSERS and actions.frontmost_pid() == pid:
                # Leave the user's browser window alone: work in a new window, then confine it.
                win = _attr(AS.AXUIElementCreateApplication(pid), "AXFocusedWindow")
                pos, size = (_point(_attr(win, "AXPosition")), _size(_attr(win, "AXSize"))) if win is not None else (None, None)
                if pos and size and not _inside(self.display, pos[0] + size[0] / 2, pos[1] + size[1] / 2):
                    time.sleep(0.2)
                    if actions.frontmost_pid() == pid:  # Command-N only into the browser, never another app
                        with actions.keys_for(pid):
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
            self._check_frame(page)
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
        self._point_ok(x, y, page)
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
        try:
            err, owner = AS.AXUIElementGetPid(el, None)
            owner = int(owner) if err == 0 else None
        except Exception:  # noqa: BLE001
            owner = None
        for _ in range(40):  # fine-tune: one arrow press = one step
            now = _num(_attr(el, "AXValue"))
            if now is None or abs(now - target) < 0.5:
                break
            with actions.keys_for(owner):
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
        self._point_ok(x, y, page)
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
            move = mouse_event(Quartz.kCGEventMouseMoved, (x, y), Quartz.kCGMouseButtonLeft, Q=Quartz)
            synth_post(move, Q=Quartz)
            time.sleep(0.01)
        if button == "right":
            types, btn = (Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp), Quartz.kCGMouseButtonRight
        else:
            types, btn = (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp), Quartz.kCGMouseButtonLeft
        for click in range(1, max(1, count) + 1):
            for t in types:
                ev = mouse_event(t, (x, y), btn, Q=Quartz)
                Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, click)
                post(ev)
                time.sleep(0.01)

    @staticmethod
    def _chord(keycode: int, flags: int) -> None:
        for down in (True, False):
            synth_post(key_event(keycode, down, flags, Q=Quartz), Q=Quartz)
            time.sleep(0.005)

    @staticmethod
    def type_unicode(text: str, chunk: int = 20, pid: int | None = None, front: Any = None) -> None:
        """Type text as key events carrying the characters. Lines are joined with Shift+Return (a new line in the
        field; a bare Return sends a chat message or a form early). Each event carries at most `chunk` UTF-16 units
        and never splits an emoji or an accented letter; no modifier rides along.
        `pid`: the app the text is meant for. Before every chunk and every line break it must still be in front
        (a dialog or a notification can take focus mid-text); if not, held keys are released and NotInFront is
        raised, so the rest never lands in another app. `front()` gives the front pid (tests pass a fake)."""
        pid = pid or actions.key_target()
        if pid and front is None:
            front = actions.frontmost_pid  # the live AX read (NSWorkspace's answer goes stale without a run loop)

        def still_front() -> None:
            now = front() if pid else None
            if pid and now and now != pid:
                from spacedive.act import synth
                from spacedive.act import typing as typing_mod

                synth.release_held()
                raise typing_mod.not_in_front(pid)

        text = text.replace("\r\n", "\n").replace("\r", "\n")
        for line_no, line in enumerate(text.split("\n")):
            if line_no:
                still_front()
                for down in (True, False):
                    synth_post(key_event(36, down, SHIFT_FLAG, Q=Quartz), Q=Quartz)
                time.sleep(0.01)
            for part in utf16_chunks(line, chunk):
                still_front()
                for down in (True, False):
                    ev = key_event(0, down, 0, Q=Quartz)
                    Quartz.CGEventKeyboardSetUnicodeString(ev, utf16_len(part), part)
                    synth_post(ev, Q=Quartz)
                time.sleep(0.008)

    def view(self, frame: tuple[float, float, float, float] | None = None) -> dict[str, float]:
        """The rectangle the inspector shows: the confined display, else the display that holds the front window's
        centre (the last one read when `frame` is not given), else the main display."""
        if self.display is not None:
            x, y, w, h = self.display
            return {"x": x, "y": y, "w": w, "h": h}
        frame = frame or getattr(self, "_front_frame", None)
        displays: list[tuple[float, float, float, float]] = []
        try:
            _err, ids, _n = Quartz.CGGetActiveDisplayList(16, None, None)
            for d in ids or []:
                b = Quartz.CGDisplayBounds(d)
                displays.append((b.origin.x, b.origin.y, b.size.width, b.size.height))
        except Exception:  # noqa: BLE001
            displays = []
        hit = display_for(frame, displays)
        if hit is None:
            f = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
            hit = (f.origin.x, f.origin.y, f.size.width, f.size.height)
        x, y, w, h = hit
        return {"x": x, "y": y, "w": w, "h": h}

    @staticmethod
    def screenshot(view: dict[str, float] | None = None, max_side: int | None = None) -> str:
        """JPEG screenshot of the view as base64. The click policy never consumes it; the vision
        fallback (AUTODO_VISION) does, scaled down to `max_side` pixels (Spacedive takes at most 1568)."""
        import base64
        import tempfile

        from spacedive.see.screen import capture_allowed

        if not capture_allowed():  # no Screen Recording: never run screencapture (each run makes macOS ask again)
            return ""
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as f:
            path = Path(f.name)
        region = ["-R", f"{view['x']:.0f},{view['y']:.0f},{view['w']:.0f},{view['h']:.0f}"] if view else []
        subprocess.run(["screencapture", "-x", "-t", "jpg", *region, str(path)], check=False)
        if max_side and path.exists():
            subprocess.run(["sips", "-Z", str(int(max_side)), "-s", "formatOptions", "40", str(path)], check=False, capture_output=True)
        data = path.read_bytes() if path.exists() else b""
        path.unlink(missing_ok=True)
        data = mask_secrets(data, view)
        return base64.b64encode(data).decode()

    def close(self) -> None:
        self.identity.reset()
