"""Key chords that end the person's session: lock the screen, log out, force quit. Spacedive never presses them
on its own: a screen task, a Live call or a spoken shortcut is refused without a question (the person presses them,
or says "lock the screen", which is its own command). `session_chord(keys)` names the chord, or "".
"""
from __future__ import annotations

from typing import Any

_ALIAS = {"cmd": "command", "⌘": "command", "ctrl": "control", "⌃": "control", "alt": "option", "opt": "option",
          "⌥": "option", "⇧": "shift"}
_ESC = ("code:53", "escape", "esc")
LOCK, LOG_OUT, FORCE_QUIT = "lock the screen", "log out", "force quit"


def _mods(mods: Any) -> frozenset[str]:
    return frozenset(_ALIAS.get(str(m).strip().lower(), str(m).strip().lower()) for m in (mods or ()))


def session_chord(keys: tuple | list | None) -> str:
    """What the key step would do to the session ("lock the screen", "log out", "force quit"), or ""."""
    if not keys:
        return ""
    name, combo = (tuple(keys) + ("", None))[:2]
    if str(name or "") == "lock_screen":
        return LOCK
    if str(name or "").startswith("chord:"):
        from spacedive.act.pointer import chord_spec

        combo = chord_spec(str(name))
    if not combo or len(combo) < 2:
        return ""
    key, mods = str(combo[0] or "").strip().lower(), _mods(combo[1])
    if key == "q" and {"command", "control"} <= mods:
        return LOCK
    if key == "q" and {"command", "shift"} <= mods:
        return LOG_OUT
    if key in _ESC and {"command", "option"} <= mods:
        return FORCE_QUIT
    return ""


def line(what: str) -> str:
    from spacedive import lang

    if what == LOCK:
        return lang.t("Diese Tasten würden den Bildschirm sperren. Die drückst nur du.",
                      "Those keys would lock the screen. Only you press them.")
    if what == LOG_OUT:
        return lang.t("Diese Tasten würden dich abmelden. Die drückst nur du.",
                      "Those keys would log you out. Only you press them.")
    return lang.t("Diese Tasten würden Apps sofort beenden. Die drückst nur du.",
                  "Those keys would force quit apps. Only you press them.")
