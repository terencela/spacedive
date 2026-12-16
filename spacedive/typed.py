"""Typed commands: the pill's text field (apps/mac/buddy/Bubble.swift).

Open it with the shortcut (⌘⇧Space by default, `SPACEDIVE_TYPE_KEY`), by clicking the working bar, or with menu bar →
"Type a command…". Enter sends {"event":"typed","text":…}; that text takes the same path as a spoken final
transcript (main.run_option_space on_final): with no task running it is a new command, while a task runs it is a
correction ("no, the second one", "stop, do X instead", "also add Y") or "stop" (spacedive/amend). Voice and text mix
freely: hold the talk key any time, also while the field is open.

The field takes the keyboard only after a click or the shortcut. While it has it the buddy says
{"event":"typing","on":true}, so Esc there only closes the field (control.typing()).
"""
from __future__ import annotations

import threading
from typing import Any, Callable

MAX_CHARS = 500


def clean(text: Any) -> str:
    return " ".join(str(text or "").split())[:MAX_CHARS]


def handler(submit: Callable[[str], Any]) -> Callable[[dict], None]:
    """A buddy event handler: "typed" → submit(text) on its own thread (never on the buddy's reader thread),
    "typing" → control.set_typing."""
    from spacedive import control

    def on_event(ev: dict) -> None:
        name = ev.get("event")
        if name == "typing":
            control.set_typing(bool(ev.get("on")))
        elif name == "typed":
            control.set_typing(False)
            text = clean(ev.get("text"))
            if text:
                threading.Thread(target=submit, args=(text,), daemon=True, name="typed-command").start()

    return on_event
