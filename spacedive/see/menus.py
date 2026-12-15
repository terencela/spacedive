"""The front app's menu bar as choices: every command (File › New Folder ⇧⌘N …), read once per app and cached.

Closed menus are readable and pressable through Accessibility without opening them, so a menu command is one
AXPress on its item (no menu flashing, no hover path). The policy offers only the ~30 items that match the goal
best (``rank``), each with its key equivalent, so the model also learns the app's shortcuts.
"""
from __future__ import annotations

import os
import re
import time
from typing import Any

MAX_ITEMS = 700
TTL_S = float(os.environ.get("SPACEDIVE_MENU_TTL", "45"))
OFFER = int(os.environ.get("SPACEDIVE_MENU_OFFER", "30"))
# kAXMenuItemModifiers bits: none = ⌘ only; 1 shift, 2 option, 4 control, 8 no command
_MOD_BITS = ((4, "⌃"), (2, "⌥"), (1, "⇧"))
_GLYPHS = {8: "⌫", 117: "⌦", 36: "↩", 53: "⎋", 48: "⇥", 49: "Space", 126: "↑", 125: "↓", 123: "←", 124: "→"}

# words people say → words menus use
SYNONYMS = {
    "delete": ["trash", "remove", "delete", "clear"], "remove": ["delete", "trash", "remove"], "trash": ["trash", "delete"],
    "new": ["new", "create", "add"], "create": ["new", "create"], "make": ["new", "create"], "add": ["add", "new", "insert"],
    "rename": ["rename", "name"], "copy": ["copy", "duplicate"], "duplicate": ["duplicate", "copy"], "paste": ["paste"],
    "search": ["find", "search"], "find": ["find", "search"], "save": ["save", "export"], "export": ["export", "share", "save"],
    "sort": ["sort", "arrange"], "undo": ["undo"], "redo": ["redo"], "bold": ["bold", "format"], "italic": ["italic"],
    "reply": ["reply"], "forward": ["forward"], "flag": ["flag"], "move": ["move"], "open": ["open"], "close": ["close"],
    "print": ["print"], "zoom": ["zoom"], "folder": ["folder"], "checklist": ["checklist", "list"], "list": ["list", "checklist"],
    "pin": ["pin"], "archive": ["archive"], "play": ["play"], "pause": ["pause", "play"], "next": ["next"], "shuffle": ["shuffle"],
    "repeat": ["repeat"], "filter": ["filter"], "crop": ["crop"], "trim": ["trim"], "insert": ["insert"], "select": ["select"],
    "run": ["run", "start"], "terminal": ["terminal"], "replace": ["replace", "find"], "tab": ["tab"], "window": ["window"],
    "settings": ["settings", "preferences"], "preferences": ["preferences", "settings"],
    # Office words → the menu words Word, PowerPoint and Excel use (Format › Font…, Insert › Page Numbers…)
    "font": ["font"], "size": ["font", "size"], "point": ["font", "size"], "bigger": ["font", "size"],
    "color": ["font", "color"], "colour": ["font", "color"], "red": ["font", "color"], "blue": ["font", "color"],
    "green": ["font", "color", "background"], "yellow": ["highlight", "fill"], "underline": ["underline", "font"],
    "center": ["center", "align", "paragraph"], "centre": ["center", "align", "paragraph"], "justify": ["justify", "paragraph"],
    "align": ["align", "paragraph"], "spacing": ["spacing", "paragraph"], "indent": ["indent", "paragraph"],
    "bulleted": ["bullets", "numbering"], "bullet": ["bullets", "numbering"], "numbered": ["numbering", "bullets"],
    "heading": ["style", "heading"], "style": ["style"], "header": ["header"], "footer": ["footer"],
    "page": ["page"], "numbers": ["number"], "break": ["break"], "columns": ["columns"], "contents": ["contents", "index"],
    "table": ["table"], "picture": ["picture", "photo"], "link": ["hyperlink", "link"], "comment": ["comment"],
    "track": ["track", "changes"], "count": ["count", "statistics"], "pdf": ["pdf", "export", "save"],
    "slide": ["slide"], "layout": ["layout"], "theme": ["theme", "design"], "design": ["design", "theme"],
    "background": ["background"], "transition": ["transition"], "animation": ["animation"], "slideshow": ["slide show", "play"],
    "hide": ["hide"], "notes": ["notes"], "shape": ["shape"], "chart": ["chart"], "sheet": ["sheet"],
    "freeze": ["freeze"], "merge": ["merge"], "wrap": ["wrap"], "border": ["border"], "borders": ["border"],
    "currency": ["currency", "format", "cells"], "percent": ["percent", "format", "cells"], "dates": ["date", "format"],
    "conditional": ["conditional"], "csv": ["save", "export"], "row": ["rows", "row"], "column": ["columns", "column"],
    "wider": ["width", "column"], "sum": ["sum", "autosum"], "average": ["average", "function"],
    "löschen": ["trash", "delete", "papierkorb", "löschen"], "neu": ["new", "neu"], "suchen": ["find", "suchen"],
    "speichern": ["save", "speichern"], "umbenennen": ["rename", "umbenennen"],
}
COMMON = ("undo", "copy", "paste", "select all", "find", "save", "new")


def shortcut_text(char: str | None, mods: int | None, glyph: int | None = None) -> str:
    if not char and not glyph:
        return ""
    key = (char or "").upper() if char else _GLYPHS.get(int(glyph or 0), "")
    if not key:
        return ""
    m = int(mods or 0)
    out = "".join(g for bit, g in _MOD_BITS if m & bit)
    if not m & 8:
        out += "⌘"
    return out + key


_GLYPH_CODES = {"⌫": "code:51", "⌦": "code:117", "↩": "code:36", "⎋": "code:53", "⇥": "code:48", "Space": "code:49",
                "↑": "code:126", "↓": "code:125", "←": "code:123", "→": "code:124"}
_MOD_NAMES = {"⌃": "control", "⌥": "option", "⇧": "shift", "⌘": "command"}


def shortcut_keys(text: str) -> tuple[str, list[str]] | None:
    """"⇧⌘N" → ("n", ["shift", "command"]) for actions.press_keys; None when there is no usable key."""
    text = (text or "").strip()
    mods: list[str] = []
    while text and text[0] in _MOD_NAMES:
        mods.append(_MOD_NAMES[text[0]])
        text = text[1:]
    if not text or not mods:
        return None
    if text in _GLYPH_CODES:
        return _GLYPH_CODES[text], mods
    return (text.lower(), mods) if len(text) == 1 else None


def risky_shortcut(shortcut: str, path: str = "") -> str:
    """Broker words for menu commands that delete or quit (⌘⌫, ⌘Q, Move to Trash, Quit …)."""
    if "⌫" in shortcut or re.search(r"\b(trash|papierkorb|delete|löschen)\b", path, re.I):
        return " (delete)"
    if shortcut == "⌘Q" or re.search(r"\b(quit|beenden)\b", path, re.I):
        return " (quit: confirm)"
    return ""


def _words(s: str) -> list[str]:
    return [w for w in re.findall(r"[\wäöüß]+", (s or "").lower()) if len(w) > 1]


def rank(goal: str, items: list[dict[str, Any]], n: int = OFFER) -> list[dict[str, Any]]:
    """The n menu items that match the goal best (word stems + synonyms), then common commands."""
    want: set[str] = set()
    for w in _words(goal):
        want.add(w[:5])
        for syn in SYNONYMS.get(w, []):
            want.add(syn[:5])
    scored = []
    for i, it in enumerate(items):
        if not it.get("enabled", True):
            continue
        title_words = [w[:5] for w in _words(it.get("title", ""))]
        path_words = [w[:5] for w in _words(it.get("path", ""))]
        score = 2 * sum(w in want for w in title_words) + sum(w in want for w in path_words[:-len(title_words) or None])
        common = it.get("title", "").lower().rstrip("…. ") in COMMON
        if score or common:
            scored.append((score, -i, it))
    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return [it for _, _, it in scored[:n]]


def label(it: dict[str, Any]) -> str:
    sc = it.get("shortcut") or ""
    return it["path"] + (f" ({sc})" if sc else "")


# ------------------------------------------------------------------ the real menu bar


class MenuCache:
    """Menu items of one app, read through AX and kept for TTL_S (menus rarely change); elements kept for AXPress."""

    def __init__(self) -> None:
        self.pid: int | None = None
        self.read_at = 0.0
        self.items: list[dict[str, Any]] = []
        self.els: dict[str, Any] = {}

    def get(self, pid: int, app_el: Any) -> list[dict[str, Any]]:
        if pid == self.pid and time.monotonic() - self.read_at < TTL_S:
            return self.items
        self.pid, self.read_at = pid, time.monotonic()
        self.items, self.els = read(app_el)
        return self.items

    def element(self, item_id: str) -> Any:
        return self.els.get(item_id)


def _rect(el: Any) -> dict[str, float] | None:
    """Where the menu's title sits in the menu bar (the buddy flies there before a menu command)."""
    from spacedive.see.desktop import _attr, _point, _size

    pos, size = _point(_attr(el, "AXPosition")), _size(_attr(el, "AXSize"))
    return {"x": pos[0], "y": pos[1], "w": size[0], "h": size[1]} if pos and size else None


def read(app_el: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    from spacedive.see.desktop import _attr, _bool, _list, _str

    items: list[dict[str, Any]] = []
    els: dict[str, Any] = {}
    bar = _attr(app_el, "AXMenuBar") if app_el is not None else None
    if bar is None:
        return items, els

    def walk(menu: Any, path: str, depth: int, rect: dict[str, float] | None = None) -> None:
        for it in _list(_attr(menu, "AXChildren")):
            if len(items) >= MAX_ITEMS:
                return
            title = _str(_attr(it, "AXTitle"))
            if not title:
                continue
            sub = next((c for c in _list(_attr(it, "AXChildren")) if _str(_attr(c, "AXRole")) == "AXMenu"), None)
            p = f"{path} › {title}"
            if sub is not None and depth < 3:
                walk(sub, p, depth + 1, rect)
                continue
            iid = f"menu:{len(items) + 1}"
            sc = shortcut_text(_str(_attr(it, "AXMenuItemCmdChar")) or None, _attr(it, "AXMenuItemCmdModifiers"),
                               _attr(it, "AXMenuItemCmdGlyph"))
            items.append({"id": iid, "path": p, "title": title, "shortcut": sc, "enabled": _bool(_attr(it, "AXEnabled")) is not False,
                          **({"rect": rect} if rect else {})})
            els[iid] = it

    for top in _list(_attr(bar, "AXChildren"))[1:]:  # [0] is the Apple menu
        name = _str(_attr(top, "AXTitle"))
        menu = next((c for c in _list(_attr(top, "AXChildren")) if _str(_attr(c, "AXRole")) == "AXMenu"), None)
        if name and menu is not None:
            walk(menu, name, 1, _rect(top))
    return items, els
