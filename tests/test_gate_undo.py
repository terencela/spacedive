"""Undo presses ⌘Z only with the right app in front, and never reaches into an earlier task (spacedive/safety.py)."""
from __future__ import annotations

import pytest

from spacedive import safety


@pytest.fixture(autouse=True)
def _clean():
    safety._UNDO.clear()
    yield
    safety._UNDO.clear()


def test_no_command_z_when_the_app_does_not_come_to_the_front():
    safety.remember_undo("Notes", "hello", "t1")
    told = []
    line = safety.undo_last(front=lambda: "Safari", activate=lambda a: True, wait=lambda s: None,
                            press=lambda: pytest.fail("⌘Z in the wrong app"), send=lambda **m: True, tell=told.append)
    assert line == told[0] == "Couldn't bring Notes to the front, so nothing was undone."
    assert safety.last_undo() is not None  # kept for another try


def test_undo_does_not_reach_into_an_earlier_task():
    safety.remember_undo("Notes", "old text", "t1")
    safety.task_goal("write a new note")
    told = []
    assert safety.undo_last(front=lambda: "Notes", press=lambda: pytest.fail("earlier task"), tell=told.append,
                            send=lambda **m: True) == "Nothing to undo."


def test_a_new_task_id_drops_the_older_steps():
    safety.remember_undo("Notes", "one", "t1")
    safety.remember_undo("TextEdit", "two", "t2")
    pressed = []
    safety.undo_last(front=lambda: "TextEdit", press=lambda: pressed.append(1), send=lambda **m: True,
                     tell=lambda s: None)
    assert pressed == [1] and safety.last_undo() is None
