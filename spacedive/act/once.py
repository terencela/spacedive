"""Each action runs once: a retry, a reconnect or a repeated message never repeats a click or a keystroke.

Every action that reaches the hands carries an id: the desktop loop gives each decision one (`Agent`), a live model
gives each tool call one (`spacedive/live/session.py`). Before input goes out, the id is taken from a `Ledger`; an id seen
before is a repeat (the same decision reused after a failed read, a tool call the server sent again after a session
resumed, the same message twice) and runs nothing. For a tool call the first answer is kept and given again, so the
model still hears how its call went.

Repeats that are meant (press the down arrow twice) are two decisions or two calls, so two ids: they both run.
The ledger is bounded: the oldest ids are forgotten first.
"""
from __future__ import annotations

import itertools
import threading
from collections import OrderedDict
from typing import Any

_SEQ = itertools.count(1)


def new_id(prefix: str = "a") -> str:
    """A fresh action id, unique in this process."""
    return f"{prefix}{next(_SEQ)}"


class Ledger:
    def __init__(self, capacity: int = 1024) -> None:
        self.capacity = max(1, capacity)
        self._seen: "OrderedDict[str, Any]" = OrderedDict()
        self._lock = threading.Lock()
        self.repeats = 0  # ids offered again and refused

    def take(self, action_id: str) -> bool:
        """True the first time `action_id` is offered (it may run now); False for every repeat."""
        with self._lock:
            if action_id in self._seen:
                self.repeats += 1
                return False
            self._seen[action_id] = None
            while len(self._seen) > self.capacity:
                self._seen.popitem(last=False)
            return True

    def seen(self, action_id: str) -> bool:
        with self._lock:
            return action_id in self._seen

    def keep(self, action_id: str, result: Any) -> None:
        """Remember what the action answered, for a repeat of it."""
        with self._lock:
            if action_id in self._seen:
                self._seen[action_id] = result

    def answer(self, action_id: str) -> Any:
        """What the action answered the first time (None while it is still running or when nothing was kept)."""
        with self._lock:
            return self._seen.get(action_id)

    def release(self, action_id: str) -> None:
        """The action was turned down before any input went out (a stale screen): it may run when offered again."""
        with self._lock:
            self._seen.pop(action_id, None)

    def reset(self) -> None:
        with self._lock:
            self._seen.clear()
