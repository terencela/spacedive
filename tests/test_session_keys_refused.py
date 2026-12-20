"""Lock, log-out and force-quit chords are never pressed by Spacedive: refused without a question, even when the
approver would say yes. Other shortcuts are untouched. The explicit "lock the screen" command is its own route."""
from __future__ import annotations

import pytest

from spacedive import broker, safety
from spacedive.broker.session_keys import FORCE_QUIT, LOCK, LOG_OUT, session_chord


@pytest.mark.parametrize("keys,want", [
    (("lock_screen", None), LOCK),
    (("chord:control+command+q", None), LOCK),
    (("", ("q", ["command", "control"])), LOCK),
    (("", ("q", ["command", "shift"])), LOG_OUT),
    (("", ("q", ["command", "shift", "option"])), LOG_OUT),
    (("", ("code:53", ["command", "option"])), FORCE_QUIT),
    (("", ("escape", ["cmd", "alt"])), FORCE_QUIT),
    (("quit_app", None), ""),
    (("", ("q", ["command"])), ""),
    (("", ("k", ["command"])), ""),
    (("enter", None), ""),
    (None, ""),
])
def test_session_chord(keys, want):
    assert session_chord(keys) == want


def test_the_broker_refuses_them_without_asking(monkeypatch):
    said = []
    monkeypatch.setattr(safety, "say", lambda line: said.append(line) or True)
    asked = []

    class Yes:
        def ask(self, req):
            asked.append(req)
            return True

    b = broker.Broker(Yes(), None)
    b.policy = "risky"
    assert b.check("key", "⌃⌘Q", app="Safari", keys=("", ("q", ["command", "control"]))) is False
    assert b.check("key", "⌥⌘Esc", app="Finder", keys=("", ("code:53", ["command", "option"]))) is False
    assert asked == []
    assert said == ["Those keys would lock the screen. Only you press them.",
                    "Those keys would force quit apps. Only you press them."]
    assert b.check("key", "⌘K", app="Slack", keys=("", ("k", ["command"]))) is True
