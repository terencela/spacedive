"""Keyboard shortcuts the user names in a command: "open the palette with command K", "press cmd+shift+p",
"⌘K", "hit control c", "drück Strg+K". They are pressed exactly as said, in the app in front.

``find`` returns the first named shortcut (or None); ``only_keys`` says whether the command is nothing but
that shortcut ("press command K"), so the caller can press it at once instead of running the screen loop.
Keys use the actions.SHORTCUTS format: a character, or "code:N" for named keys; modifiers are
command / shift / option / control.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

MODS = {
    "command": "command", "cmd": "command", "⌘": "command", "befehl": "command", "befehlstaste": "command",
    "commande": "command", "comando": "command",
    "shift": "shift", "⇧": "shift", "umschalt": "shift", "umschalttaste": "shift",
    "option": "option", "opt": "option", "alt": "option", "⌥": "option", "wahltaste": "option",
    "control": "control", "ctrl": "control", "ctl": "control", "⌃": "control", "strg": "control", "steuerung": "control",
}
# Words that are a modifier with no doubt. "option", "shift", "control" and "alt" are also ordinary words
# ("pick option 2", "shift 3 to Friday"): those count only after a press verb, in a +/- combo, or next to another modifier.
SURE = {"command", "cmd", "⌘", "befehl", "befehlstaste", "commande", "comando", "ctrl", "strg", "⌃", "⌥", "⇧"}
NAMED = {
    "enter": "code:36", "return": "code:36", "eingabe": "code:36", "tab": "code:48", "space": "code:49",
    "spacebar": "code:49", "leertaste": "code:49", "escape": "code:53", "esc": "code:53", "delete": "code:51",
    "backspace": "code:51", "up": "code:126", "down": "code:125", "left": "code:123", "right": "code:124",
    "comma": ",", "period": ".", "dot": ".", "slash": "/", "backslash": "\\", "semicolon": ";", "minus": "-",
    "plus": "=", "equals": "=", "f1": "code:122", "f2": "code:120", "f3": "code:99", "f4": "code:118", "f5": "code:96",
    "f6": "code:97", "f7": "code:98", "f8": "code:100", "f9": "code:101", "f10": "code:109", "f11": "code:103",
    "f12": "code:111",
}
_SYMBOL = {"command": "⌘", "shift": "⇧", "option": "⌥", "control": "⌃"}
_ORDER = ("control", "option", "shift", "command")
_MOD_RX = "|".join(sorted((re.escape(m) for m in MODS), key=len, reverse=True))
_KEY_RX = "|".join(sorted(NAMED, key=len, reverse=True))
_RX = re.compile(
    rf"(?P<mods>(?:(?<![\w])(?:{_MOD_RX})(?:\s*(?:[+\-]|and|und)?\s*))+)"
    rf"(?P<key>(?:{_KEY_RX})(?![\w])|[a-z0-9](?![\w])|[,./;\\=\-\[\]`'])",
    re.I,
)
_VERB = re.compile(r"\b(?:press|hit|use|with|using|tap|type|shortcut|keys?|drück\w*|drueck\w*|mit|taste|tastenkürzel|"
                   r"appuie\w*|avec|premi|con|pulsa)\s*$", re.I)
_FILLER = re.compile(r"\b(?:please|bitte|now|jetzt|press|hit|use|using|tap|with|the|keyboard|shortcut|keys?|combo|"
                     r"drück\w*|drueck\w*|mit|die|der|das|tastenkürzel|tastenkombination|taste|and|und|then|dann|"
                     r"once|again|for\s+me)\b|[.,!?:;]", re.I)


@dataclass(frozen=True)
class Combo:
    key: str               # actions.SHORTCUTS format: "k" or "code:36"
    mods: tuple[str, ...]  # command / shift / option / control
    start: int
    end: int

    @property
    def label(self) -> str:
        """⌘K, ⇧⌘P, ⌃C, ⌘↩ — how a Mac menu writes it."""
        names = {"code:36": "↩", "code:48": "⇥", "code:49": "Space", "code:53": "⎋", "code:51": "⌫", "code:126": "↑",
                 "code:125": "↓", "code:123": "←", "code:124": "→"}
        k = names.get(self.key) or (next((n.upper() for n, c in NAMED.items() if c == self.key and n.startswith("f")), None)
                                    if self.key.startswith("code:") else self.key.upper())
        return "".join(_SYMBOL[m] for m in _ORDER if m in self.mods) + (k or self.key)

    @property
    def spec(self) -> str:
        """cmd+shift+p: a stable id for the action table."""
        short = {"command": "cmd", "shift": "shift", "option": "alt", "control": "ctrl"}
        return "+".join([*(short[m] for m in _ORDER if m in self.mods), self.key])


def find(text: str) -> Combo | None:
    """The first keyboard shortcut named in `text`, or None. Needs at least one modifier: plain keys
    ("press enter") are already in every key list."""
    for m in _RX.finditer(text or ""):
        words = [w for w in re.split(r"[\s+\-]+|(?<=[⌘⌥⇧⌃])|(?=[⌘⌥⇧⌃])", m.group("mods").lower()) if w and w not in ("and", "und")]
        mods = [MODS[w] for w in words if w in MODS]
        if not mods:
            continue
        joined = bool(re.search(r"[+\-]|[⌘⌥⇧⌃]", m.group(0)))
        sure = any(w in SURE for w in words) or len(set(mods)) > 1 or joined or bool(_VERB.search(text[:m.start()]))
        if not sure:
            continue
        raw = m.group("key").lower()
        key = NAMED.get(raw, raw)
        return Combo(key, tuple(dict.fromkeys(mods)), m.start(), m.end())
    return None


def only_keys(text: str, combo: Combo | None = None) -> bool:
    """True when the command is nothing but the shortcut ("press command K", "⌘K bitte")."""
    combo = combo or find(text)
    if combo is None:
        return False
    rest = (text[:combo.start] + " " + text[combo.end:])
    return not _FILLER.sub(" ", rest).strip()


def action(combo: Combo) -> dict:
    """The key action for the agent's table: pressed in the front app exactly as the user named it."""
    return {"id": f"key:{combo.spec}", "kind": "key", "key": combo.spec, "combo": (combo.key, list(combo.mods)),
            "label": f"press {combo.label}: the shortcut the user named"}
