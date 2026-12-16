"""Answering a question is not a takeover; System Events typing hides only keys, never the person's mouse."""
from __future__ import annotations

import time

from spacedive import control


def _fresh(monkeypatch):
    monkeypatch.setattr(control, "_ASKING", [0])
    monkeypatch.setattr(control, "_ASK_ENDED", [-1e9])
    monkeypatch.setattr(control, "_OWN_INPUT_UNTIL", [0.0])
    control.set_typing(False)


def test_click_on_the_ask_card_does_not_stop_the_task(monkeypatch):
    _fresh(monkeypatch)
    d = control.Takeover("quick")
    with control.asking():
        assert control.quiet()
        assert d.feed("click", ours=False, t=1.0) is False  # Approve / Cancel on the card
        assert d.feed("key", ours=False, t=1.1) is False  # the talk key that answers
        for i in range(10):  # the hand travelling to the card
            assert d.feed("move", ours=False, t=1.2 + i * 0.01, at=(100 + i * 40, 100)) is False
    assert control.quiet()  # the hand moves back for a moment after the answer
    monkeypatch.setattr(control, "_ASK_ENDED", [time.monotonic() - control.ASK_TAIL_S - 0.1])
    assert not control.quiet()
    assert d.feed("click", ours=False, t=9.0) is True  # afterwards a click is a takeover again


def test_asking_nests(monkeypatch):
    _fresh(monkeypatch)
    with control.asking():
        with control.asking():
            pass
        assert control._ASKING[0] == 1
    assert control._ASKING[0] == 0


def test_typing_in_the_pill_is_not_a_takeover(monkeypatch):
    _fresh(monkeypatch)
    d = control.Takeover("quick")
    control.set_typing(True)
    try:
        assert d.feed("key", ours=False, t=1.0) is False
        assert d.feed("click", ours=False, t=1.1) is False
    finally:
        control.set_typing(False)
    assert d.feed("key", ours=False, t=2.0) is True


def test_system_events_window_hides_keys_only(monkeypatch):
    _fresh(monkeypatch)
    control.expect_own_input(5.0)
    other = 4242  # System Events' pid, not ours
    se = lambda: other
    assert control.own_event("key", tagged=False, sender=other, se_pid=se) is True
    assert control.own_event("click", tagged=False, sender=other, se_pid=se) is False
    assert control.own_event("scroll", tagged=False, sender=other, se_pid=se) is False
    assert control.own_event("move", tagged=False, sender=other) is False
    d = control.Takeover("quick")
    assert d.feed("key", control.own_event("key", False, other, se_pid=se), t=1.0) is False
    assert d.feed("click", control.own_event("click", False, other), t=1.1) is True


def test_tagged_or_own_process_events_are_ours(monkeypatch):
    import os

    _fresh(monkeypatch)
    assert control.own_event("click", tagged=True, sender=1)
    assert control.own_event("click", tagged=False, sender=os.getpid())
    assert not control.own_event("key", tagged=False, sender=1)  # no System Events window open
