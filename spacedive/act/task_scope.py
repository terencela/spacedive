"""Limits one screen task carries with it: a time limit (`--max-seconds`) and one app it stays in (`--app`).

Both are read from the environment, so the flag works for this process and the helpers it starts, and an MCP call
can set them for its own task:

    SPACEDIVE_MAX_SECONDS   seconds a task may run; no new step starts after that. 0 = no time limit.
                            Unset: TASK_MAX_SECONDS, else 900.
    SPACEDIVE_TASK_APP      the app every step must act in. Unset or empty: whichever app is in front.

The agent loop (spacedive/act/agent.py) asks `over_time` before each step and `refusal` before each action. A step that
would switch to another app, or act while another app is in front, is not run: the loop brings the task's app back
and tells the model why, so it picks a step inside that app.
"""
from __future__ import annotations

import os
from typing import Any

DEFAULT_SECONDS = 900.0
MAX_SECONDS_CEILING = 86400.0  # a day: --max-seconds can raise the limit for one long task, never to "forever" by accident
SCOPE_REFUSALS = 3  # refused steps in a row before the task stops: the model keeps wanting another app
SCOPE_RETURNS = 3  # times the task's app is brought back after something else took the front, before the task stops

# Shortcuts that leave the app in front: the app switcher, Spotlight, Mission Control, show desktop, the Dock.
_SWITCH_COMBOS = {
    ("tab", ("command",)), ("tab", ("command", "shift")), ("space", ("command",)), ("space", ("command", "option")),
    ("up", ("control",)), ("down", ("control",)), ("left", ("control",)), ("right", ("control",)),
    ("f3", ()), ("f11", ()), ("d", ("command", "option")),
}
_MODS = {"cmd": "command", "⌘": "command", "opt": "option", "alt": "option", "⌥": "option", "ctrl": "control",
         "⌃": "control", "shift": "shift", "⇧": "shift", "command": "command", "option": "option", "control": "control"}
_KEYS = {"arrow_up": "up", "arrow_down": "down", "arrow_left": "left", "arrow_right": "right"}


def _number(raw: str, default: float) -> float:
    try:
        n = float(raw)
    except ValueError:
        return default
    return n if 0 <= n <= MAX_SECONDS_CEILING else default


def time_budget() -> float:
    """Seconds one task may run (0 = no limit): SPACEDIVE_MAX_SECONDS, else TASK_MAX_SECONDS, else 900. A value that
    is not a number from 0 to a day keeps the default."""
    base = _number((os.environ.get("TASK_MAX_SECONDS") or "").strip(), DEFAULT_SECONDS)
    raw = (os.environ.get("SPACEDIVE_MAX_SECONDS") or "").strip()
    return _number(raw, base) if raw else base


def check_seconds(value: float) -> str:
    """"" when `value` is a valid --max-seconds, else the line that says why not."""
    if not 0 <= value <= MAX_SECONDS_CEILING:
        return f"--max-seconds takes a number from 0 (no limit) to {int(MAX_SECONDS_CEILING)}"
    return ""


def app_scope() -> str:
    """The app this task stays in ("" = whichever app is in front)."""
    return " ".join((os.environ.get("SPACEDIVE_TASK_APP") or "").split())


def same(front: str, app: str) -> bool:
    """Is the app in front (`front`, maybe its localized name) the task's app?"""
    a, b = (front or "").strip(), (app or "").strip()
    if not a or not b:
        return False
    if a.casefold() == b.casefold() or a.casefold().removesuffix(".app") == b.casefold().removesuffix(".app"):
        return True
    try:
        from spacedive.act import app_names

        return app_names.same_app(a, b)
    except Exception:  # noqa: BLE001  (no index: the plain comparison stands)
        return False


def time_line(seconds: float) -> str:
    return f"Stopped: the task ran past its {seconds:g}-second limit."


def stay_note(app: str) -> str:
    """What the model is told on every decision of a scoped task."""
    return (f"This task stays in {app}. Every step must act in {app}; opening or switching to another app is refused. "
            f"If the task cannot be done inside {app}, answer BLOCKED.")


def _combo(action: dict[str, Any]) -> tuple[str, tuple[str, ...]] | None:
    combo = action.get("combo")
    if not combo:
        return None
    key, mods = combo[0], combo[1] if len(combo) > 1 else ()
    key = _KEYS.get(str(key).lower(), str(key).lower())
    return key, tuple(sorted(_MODS.get(str(m).lower(), str(m).lower()) for m in (mods or ())))


def refusal(action: dict[str, Any] | None, screen: dict[str, Any], app: str) -> str:
    """Why this step may not run in a task that stays in `app`, or "" when it may."""
    if not app or not isinstance(action, dict):
        return ""
    front = str(screen.get("app") or "")
    if front and not same(front, app):
        return f"{front} is in front, and this task stays in {app}."
    if action.get("kind") == "open_app":
        other = str(action.get("app") or action.get("label") or "")
        if other and not same(other, app):
            return f"Switching to {other} is refused: this task stays in {app}."
    got = _combo(action)
    if got is not None and any(got[0] == k and got[1] == tuple(sorted(m)) for k, m in _SWITCH_COMBOS):
        return f"That shortcut leaves {app}: this task stays in {app}."
    return ""


def offered(actions: list[dict[str, Any]], app: str) -> list[dict[str, Any]]:
    """The screen's actions without the ones that switch to another app (a scoped task never offers them)."""
    if not app:
        return actions
    return [a for a in actions if not (a.get("kind") == "open_app" and not same(str(a.get("app") or a.get("label") or ""), app))]
