"""Did that click or Return change anything on the screen? If not, the model hears it, so it does not call it done.

A click that lands next to its button, or a Return that a web form ignores, leaves the screen as it was. A model
that only sees "clicked" goes on as if it worked and often reports the task done. So after a click (single, double,
right, a menu command) or a Return (also ⌘Return, "type and send"), the loop compares the screen before and after:

- the desktop loop has both readings already (its fingerprints) and adds `note(...)` to what the next decision reads;
  a DONE right after such a step is not taken at once (spacedive/act/agent.py);
- live mode compares a cheap mark of the screen (the digest of the frame it streams) for up to `WAIT_S`, and the tool
  result says `"screen_changed": false` with the same note.

Typing, scrolling and waiting are not judged here: typing into a field changes the field, and a scroll at the end of
a page rightly changes nothing.
"""
from __future__ import annotations

import time
from typing import Any, Callable

WAIT_S = 0.8  # a reaction slower than this (a page loading) is seen by the next look at the screen
POLL_S = 0.1
JUDGED_KINDS = frozenset({"click", "double_click", "right_click", "menu"})
RETURN_KEYS = frozenset({"enter", "return", "send_message", "cmd+enter", "cmd+return", "ctrl+enter", "keypad_enter"})


def _stopped() -> bool:
    try:
        from spacedive import control

        return control.cancelled()
    except Exception:  # noqa: BLE001
        return False


def judged(kind: str, key: str = "") -> bool:
    """Is a step of this kind (and key) one whose missing effect means something went wrong?"""
    return kind in JUDGED_KINDS or (kind == "key" and str(key or "").lower() in RETURN_KEYS)


def note(kind: str, label: str = "", key: str = "") -> str:
    """What the model is told when the step changed nothing."""
    what = str(label or "").strip()[:60]
    if kind == "key":
        return (f"Pressing {key or 'Return'} changed nothing on the screen{f' (in {what})' if what else ''}: the form "
                "or message was probably not sent. Click the Send, Search or Submit button instead, or put the cursor "
                "in the field first. Do not report the task done because of this step.")
    return (f"The {'menu command' if kind == 'menu' else 'click'}{f' on {what}' if what else ''} changed nothing on "
            "the screen. The target may be off, disabled or not the right control: look again and try another way. "
            "Do not report the task done because of this step.")


def watch(mark: Callable[[], Any], before: Any, *, wait_s: float | None = None, poll_s: float = POLL_S,
          clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
          stopped: Callable[[], bool] | None = None) -> bool | None:
    """True as soon as `mark()` differs from `before`; False when it stayed the same for `wait_s`; None when the screen
    cannot be read or the task was stopped while waiting (then nothing is claimed)."""
    if before is None:
        return None
    stopped = stopped or _stopped
    end = clock() + (WAIT_S if wait_s is None else wait_s)
    while True:
        if stopped():
            return None
        try:
            now = mark()
        except Exception:  # noqa: BLE001
            return None
        if now is None:
            return None
        if now != before:
            return True
        if clock() >= end:
            return False
        sleep(poll_s)
