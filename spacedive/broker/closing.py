"""Steps that quit an app or close a window or tab: they always ask, whatever the policy or "Always allow" says.

Quitting or closing can throw away unsaved work, a half-written message or a form, and the model cannot see what the
window still holds. So these ask every time, the way a send or a delete does under the "risky" policy, and an earlier
"Always allow" does not count for them (`Broker.check`).

What counts, read from the step's words and its key spec (`closing(kind, label, detail, key, combo)`):

- key chords that hold ⌘Q or ⌘W, also with more modifiers (⌥⌘W closes every window, ⇧⌘Q logs out, ⌃⌘Q locks);
- the other platforms' close chords some Mac apps also answer to: ⌃W, ⌃Q, ⌃F4, ⌥F4;
- named keys from our own tables (`quit_app`, `close_tab_or_window`) and `chord:` specs;
- menu commands named Quit …, Close Window/Tab/All, … beenden, … schließen;
- AppleScript that quits an app or closes a window, tab or document (unless it saves first).

Chords are found in any spelling the code or a model writes: "⌥⌘W", "cmd+q", "command-W", "Ctrl W", "alt+f4",
"Befehl-Q", "Strg+W".
"""
from __future__ import annotations

import re

# Modifier spellings -> one name. German keyboards print Befehl/Wahl/Strg/Umschalt.
_MOD_WORDS = {
    "⌘": "cmd", "cmd": "cmd", "command": "cmd", "befehl": "cmd", "meta": "cmd", "super": "cmd",
    "⌃": "ctrl", "ctrl": "ctrl", "control": "ctrl", "ctl": "ctrl", "strg": "ctrl",
    "⌥": "alt", "alt": "alt", "option": "alt", "opt": "alt", "wahl": "alt",
    "⇧": "shift", "shift": "shift", "umschalt": "shift",
}
# Chords that quit or close, as sets of (modifier, key). A step whose keys hold all of one of these asks.
CLOSING_CHORDS: tuple[tuple[frozenset[str], str, str], ...] = (
    (frozenset({"cmd"}), "q", "quits the app"),
    (frozenset({"cmd"}), "w", "closes the window or tab"),
    (frozenset({"ctrl"}), "w", "closes the window or tab"),
    (frozenset({"ctrl"}), "q", "quits the app"),
    (frozenset({"ctrl"}), "f4", "closes the window or tab"),
    (frozenset({"alt"}), "f4", "closes the window"),
)
# Our own key names (spacedive/act/actions.SHORTCUTS, spacedive/see/desktop.KEYS) that quit or close.
NAMED = {"quit_app": "quits the app", "close_tab_or_window": "closes the window or tab"}

_MOD = r"(?:⌘|⌃|⌥|⇧|cmd|command|befehl|meta|super|ctrl|control|ctl|strg|alt|option|opt|wahl|shift|umschalt)"
# One or more modifiers (glyphs may touch each other and the key; words are joined by + - or a space), then the key.
_CHORD = re.compile(
    rf"(?<![\w])((?:{_MOD}\s*[+\-]?\s*)+)(f\d{{1,2}}|[a-z])(?![\w])",
    re.I,
)
_MENU = re.compile(
    r"^\s*(?:quit\b|close(?:\s+(?:window|tab|all|other\s+tabs|document|file))?\b|force\s+quit\b)"
    r"|\b(?:beenden|schließen|schliessen|fermer|quitter|chiudi|esci|cerrar|salir)\s*$"
    r"|\bclose\s+(?:window|tab|all)\b",
    re.I,
)
_SCRIPT = re.compile(
    r"(?:\bto\s+quit\b|^\s*quit\b|\bquit\s+(?:application|app)\b"
    r"|\bclose\s+(?:(?:every|front|the|first|current|active)\s+)*(?:window|tab|document|workbook|presentation)s?\b"
    r"(?![^\n]*\bsaving\s+yes\b))",
    re.I | re.M,
)


def chords_in(text: str) -> list[tuple[frozenset[str], str]]:
    """Every modifier chord written in `text`, as (modifiers, key): "press ⌥⌘W" -> [({alt, cmd}, "w")]."""
    out = []
    for m in _CHORD.finditer(text or ""):
        mods = frozenset(_MOD_WORDS[w.lower()] for w in re.findall(_MOD, m.group(1), re.I))
        if mods:
            out.append((mods, m.group(2).lower()))
    return out


def chord_closes(mods: frozenset[str] | set[str], key: str) -> str:
    """Why these keys quit or close something ("quits the app"), or ""."""
    key = (key or "").lower()
    for need, k, why in CLOSING_CHORDS:
        if key == k and need <= set(mods):
            return why
    return ""


def _from_spec(key: str, combo: object) -> str:
    """A key spec from our tables: a named shortcut, a "chord:cmd+shift+w" id or a (key, [mods]) pair."""
    k = (key or "").strip().lower()
    if k in NAMED:
        return NAMED[k]
    if isinstance(combo, (list, tuple)) and len(combo) == 2 and isinstance(combo[1], (list, tuple)):
        mods = {_MOD_WORDS.get(str(m).lower(), str(m).lower()) for m in combo[1]}
        why = chord_closes(mods, str(combo[0]))
        if why:
            return why
    if k.startswith("chord:"):
        *mods, last = k.removeprefix("chord:").split("+")
        return chord_closes({_MOD_WORDS.get(m, m) for m in mods}, last)
    return ""


def closing(kind: str, label: str = "", detail: str = "", key: str = "", combo: object = None) -> str:
    """Why this step quits an app or closes a window or tab ("quits the app"), or "" when it does neither.

    Keys are read from the step's key spec and from every chord written in its label (and, for a key step, its
    detail). Menu commands are read from their title; scripts from their text. Clicks and typing never count:
    a "Close" button in a dialog only closes the dialog."""
    kind = (kind or "").lower()
    why = _from_spec(key, combo)
    if why:
        return why
    if kind in ("key", "shortcut", "menu", "keys", "press"):
        for mods, k in chords_in(f"{label}\n{detail if kind != 'menu' else ''}"):
            why = chord_closes(mods, k)
            if why:
                return why
    if kind == "menu":
        # "File › Close Window (⌘W) (quit: confirm)": the item's own title is the last part of the path.
        title = re.sub(r"(?:\s*\([^()]*\))+\s*$", "", label or "").split("›")[-1].split(">")[-1]
        if _MENU.search(title):
            return "quits the app" if re.search(r"quit|beenden|quitter|esci|salir", title, re.I) else "closes the window or tab"
    if kind in ("script", "shell", "apple") and _SCRIPT.search(detail or ""):
        return "quits the app" if re.search(r"\bquit\b", detail or "", re.I) else "closes the window or tab"
    return ""
