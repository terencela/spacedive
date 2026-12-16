"""Shortcut keys through System Events: a stop lands between repeats, Escape credit only for keys that went out,
scroll to top or bottom presses only Command-arrow, and a stop during a scroll is not turned into arrow keys."""
from __future__ import annotations

import pytest

from spacedive import control
from spacedive.act import actions, synth


@pytest.fixture(autouse=True)
def _clean():
    control.CANCEL.clear()
    yield
    control.CANCEL.clear()


def test_a_stop_lands_between_repeated_keys(monkeypatch):
    sent = []

    def osa(script):
        sent.append(script.count("key code"))
        if len(sent) == 2:
            control.CANCEL.set()

    monkeypatch.setattr(actions, "_osascript", osa)
    with pytest.raises(synth.Stopped):
        actions.press_keys("code:125", [], times=40)
    assert sent == [actions.PRESS_BATCH, actions.PRESS_BATCH]


def test_escape_credit_is_given_only_for_escapes_that_go_out(monkeypatch):
    credits = []
    monkeypatch.setattr(control, "autodo_pressed_esc", lambda n=1: credits.append(n))
    monkeypatch.setattr(actions, "_osascript", lambda s: None)
    control.CANCEL.set()
    with pytest.raises(synth.Stopped):
        actions.press_keys("code:53", [])
    assert credits == []
    control.CANCEL.clear()
    actions.press_keys("code:53", [], times=2)
    assert credits == [2]


def test_scroll_to_the_top_presses_only_command_up(monkeypatch):
    scripts = []
    monkeypatch.setattr(actions, "_osascript", lambda s: scripts.append(s))
    monkeypatch.setattr(actions, "press", lambda *a, **k: pytest.fail("no arrow press first"))
    actions.scroll("top")
    assert len(scripts) == 1 and "key code 126 using {command down}" in scripts[0]


def test_a_stop_during_a_scroll_is_not_turned_into_arrow_keys(monkeypatch):
    import sys
    import types

    def stopped(ev, **k):
        raise synth.Stopped("stop")

    fake = types.SimpleNamespace(CGEventCreateScrollWheelEvent=lambda *a: {}, kCGScrollEventUnitLine=0,
                                 CGEventSetFlags=lambda ev, f: None)
    monkeypatch.setitem(sys.modules, "Quartz", fake)
    monkeypatch.setattr(actions, "synth_post", stopped)
    monkeypatch.setattr(actions, "press", lambda *a, **k: pytest.fail("no arrow keys after a stop"))
    with pytest.raises(synth.Stopped):
        actions.scroll("down")
