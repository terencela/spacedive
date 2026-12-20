"""Keys go only to the app they are meant for: macOS hands every key event to the app that holds the keyboard, so a
key press, a shortcut and typed text go out only while the target app does (after the same short grace typing gets).
Otherwise held keys are released, NotInFront says why, and nothing is sent. Fakes only: no key event leaves."""
from __future__ import annotations

import pytest

from spacedive.act import actions
from spacedive.act import typing as typ


@pytest.fixture
def sent(monkeypatch):
    out: list[str] = []
    monkeypatch.setattr(actions, "_osascript", lambda script: out.append(script))
    monkeypatch.setattr(typ, "FRONT_GRACE_S", 0.05)
    released = []
    from spacedive.act import synth

    monkeypatch.setattr(synth, "release_held", lambda *a, **k: released.append(1))
    monkeypatch.setattr(synth, "stop_requested", lambda: False)
    out_released = released
    return {"scripts": out, "released": out_released}


def front_is(pid):
    return lambda: pid


def test_a_key_goes_out_when_the_target_holds_the_keyboard(sent):
    actions.press("enter", pid=7, front=front_is(7))
    assert len(sent["scripts"]) == 1 and "key code 36" in sent["scripts"][0]


def test_a_key_is_held_back_when_another_app_holds_the_keyboard(sent, monkeypatch):
    monkeypatch.setattr(typ, "app_label", lambda pid: "Mail")
    with pytest.raises(typ.NotInFront, match="Keys stopped: Mail is not in front"):
        actions.press("enter", pid=7, front=front_is(99))
    assert sent["scripts"] == [] and sent["released"] == [1]


def test_shortcuts_and_typed_text_too(sent):
    with pytest.raises(typ.NotInFront):
        actions.press_keys("k", ["command"], pid=7, front=front_is(99))
    with pytest.raises(typ.NotInFront, match="Typing stopped"):
        actions.type_text("hello", pid=7, front=front_is(99))
    assert sent["scripts"] == []


def test_the_target_may_arrive_within_the_grace(sent):
    seq = iter([99, 99, 7, 7, 7, 7])
    actions.press("tab", pid=7, front=lambda: next(seq))
    assert len(sent["scripts"]) == 1


def test_every_batch_is_checked(sent, monkeypatch):
    seq = iter([7, 7, 99] + [99] * 50)
    monkeypatch.setattr(actions, "frontmost_pid", lambda: next(seq))
    with pytest.raises(typ.NotInFront):
        actions.press("arrow_down", times=actions.PRESS_BATCH * 3, pid=7)
    assert len(sent["scripts"]) == 2  # two batches went out, the third did not


def test_the_keys_for_block_names_the_target(sent, monkeypatch):
    monkeypatch.setattr(actions, "frontmost_pid", lambda: 99)
    with actions.keys_for(7):
        assert actions.key_target() == 7
        with pytest.raises(typ.NotInFront):
            actions.press("escape")
    assert actions.key_target() is None
    actions.press("escape")  # no target named: as before
    assert len(sent["scripts"]) == 1


def test_no_target_unknown_front_or_our_own_app_is_not_checked(sent):
    import os

    actions.press("enter", front=front_is(99))                  # no target
    actions.press("enter", pid=7, front=front_is(0))            # the front app could not be read
    actions.press("enter", pid=os.getpid(), front=front_is(99))  # our own window
    assert len(sent["scripts"]) == 3


def test_the_agent_key_step_names_the_app_it_was_decided_on(monkeypatch):
    from spacedive.see.desktop import Desktop

    seen = []
    monkeypatch.setattr(actions, "press", lambda key, times=1: seen.append((key, actions.key_target())))
    monkeypatch.setattr(actions, "press_keys", lambda k, m, times=1: seen.append((k, actions.key_target())))
    d = Desktop.__new__(Desktop)
    d.fresh = lambda page, action=None: True
    d.watcher = None
    d.display = None
    for action in ({"kind": "key", "key": "enter"}, {"kind": "key", "combo": ["k", ["command"]]}):
        try:
            d.act(action, {"pid": 4242, "fingerprint": "x"})
        except Exception:  # noqa: BLE001  (the observe after the step needs a real screen)
            pass
    assert seen[:2] == [("enter", 4242), ("k", 4242)]


def test_main_shortcut_goes_to_the_app_in_front_when_it_was_said(monkeypatch):
    from spacedive import main

    seen = []
    monkeypatch.setattr(main.actions, "frontmost_pid", lambda: 555)
    monkeypatch.setattr(main.actions, "press", lambda k: seen.append((k, main.actions.key_target())))
    monkeypatch.setattr(main.actions, "press_keys", lambda k, m: seen.append((k, main.actions.key_target())))
    monkeypatch.setattr(main.actions, "type_text", lambda t: seen.append((t, main.actions.key_target())))
    monkeypatch.setattr(main, "instant_allowed", lambda *a, **k: True)
    main.execute(main.Plan("press command k", "shortcut", 1.0, {"combo": ("k", ["command"]), "label": "⌘K"}), commanded=True)
    main.execute(main.Plan("type hi", "type_text", 1.0, {"text": "hi", "submit": True}), commanded=True)
    assert seen == [("k", 555), ("hi", 555), ("enter", 555)]
