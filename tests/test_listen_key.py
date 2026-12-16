"""The talk key (spacedive/voice/hotkey.py): press and release arrive in order, a lost key up is found on the keyboard,
right Option lets go while left Option is held, a listen-only tap says what to switch on, Esc is never a talk key.
Fakes only: no event tap, no real key state, no Quartz."""
from __future__ import annotations

import sys
import threading
import time
import types

import pytest

from spacedive.voice import hotkey as h


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_TALK_COMBO", "off")
    monkeypatch.delenv("SPACEDIVE_TALK_KEY", raising=False)
    return monkeypatch


def make(on_press, on_release):  # noqa: ANN001, ANN201
    t = h.F8HoldListener(on_press, on_release)
    t.code = next(iter(t.key.keycodes))
    return t


def test_a_quick_tap_releases_after_the_press_finished(keys):
    """The press starts the microphone slowly; the release must not run before it (it would find nothing to end
    and leave the microphone open)."""
    log: list[str] = []
    done = threading.Event()

    def press():  # noqa: ANN202
        log.append("press start")
        time.sleep(0.2)
        log.append("press end")

    def release():  # noqa: ANN202
        log.append("release")
        done.set()

    t = make(press, release)
    t.handle("down", t.code, 0)
    t.handle("up", t.code, 0)
    assert done.wait(2)
    assert log == ["press start", "press end", "release"]


def test_a_failing_press_does_not_stop_the_next_keys(keys):
    seen = []
    done = threading.Event()

    def press():  # noqa: ANN202
        raise RuntimeError("microphone busy")

    t = make(press, lambda: (seen.append("release"), done.set()))
    t.handle("down", t.code, 0)
    t.handle("up", t.code, 0)
    assert done.wait(2) and seen == ["release"]


def sync(t):  # noqa: ANN001, ANN201
    events = []
    t.on_press, t.on_release = (lambda: events.append("press")), (lambda: events.append("release"))
    t._dispatch = lambda fn, at=None: fn()
    return events


def test_a_lost_key_up_is_read_from_the_keyboard(keys):
    t = make(None, None)
    events = sync(t)
    physical = {"down": True}
    t.key_state = lambda code: physical["down"]
    t.handle("down", t.code, 0)
    assert not t.check_key(now=time.monotonic() + 2)  # still held: nothing
    physical["down"] = False  # the finger is off, the key up event never came
    assert t.check_key(now=time.monotonic() + 2)
    assert events == ["press", "release"] and not t.down
    assert t.handle("up", t.code, 0) is False and events == ["press", "release"]  # the late real key up: no second release
    t.handle("down", t.code, 0)  # the next press starts a new hold, it is not taken for a repeat
    assert events == ["press", "release", "press"]


def test_a_fresh_press_is_not_released_by_the_watchdog(keys):
    t = make(None, None)
    events = sync(t)
    t.key_state = lambda code: False  # the keyboard has not caught up yet
    t.handle("down", t.code, 0)
    assert not t.check_key(now=time.monotonic()) and events == ["press"]


def test_an_unreadable_keyboard_changes_nothing(keys):
    t = make(None, None)
    events = sync(t)
    t.key_state = lambda code: None
    t.handle("down", t.code, 0)
    assert not t.check_key(now=time.monotonic() + 5) and t.down and events == ["press"]
    assert t.physically_held() is None


def test_a_new_press_after_a_lost_key_up_starts_a_new_hold(keys):
    t = make(None, None)
    events = sync(t)
    t.handle("down", t.code, 0)
    assert t.handle("down", t.code, 0, repeat=True) is False and events == ["press"]  # auto-repeat
    assert t.handle("down", t.code, 0, repeat=False) is False
    assert events == ["press", "release", "press"]


def test_key_held_answers_only_for_a_key_hold(keys):
    t = make(None, None)
    sync(t)
    t.key_state = lambda code: True
    h._LIVE.append(t)
    try:
        assert h.key_held() is None  # no hold (a click on the pill's mic)
        t.handle("down", t.code, 0)
        assert h.key_held() is True
        t.key_state = lambda code: False
        assert h.key_held() is False
    finally:
        t.close()
    assert h.key_held() is None


def test_right_option_lets_go_while_left_option_is_held(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_TALK_COMBO", "off")
    monkeypatch.setenv("SPACEDIVE_TALK_KEY", "right_option")
    t = h.F8HoldListener(None, None)
    events = sync(t)
    opt, left, right = h.FLAG_OPTION, h.LEFT_OPTION_BIT, h.RIGHT_OPTION_BIT
    t.handle("flags", 61, opt | left | right)  # left already down, right goes down
    assert events == ["press"]
    t.handle("flags", 61, opt | left)  # right up, left still down: the shared Option flag is still set
    assert events == ["press", "release"]


def test_right_option_without_device_bits_still_counts(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_TALK_COMBO", "off")
    monkeypatch.setenv("SPACEDIVE_TALK_KEY", "right_option")
    t = h.F8HoldListener(None, None)
    events = sync(t)
    t.handle("flags", 61, h.FLAG_OPTION)  # some keyboards send only the shared flag
    t.handle("flags", 61, 0)
    assert events == ["press", "release"]


def test_esc_is_never_a_talk_key():
    for v in ("key:53", "key:53:262144", "key:53:1572864"):
        assert h.talk_key(v, layout="ISO").name == "section"
    assert h.talk_key("key:122", layout="ISO").keycodes == frozenset({122})  # F1 is fine


def fake_quartz(created: list[str]):  # noqa: ANN201
    """Quartz stand-in: only a listen-only tap can be made (Input Monitoring on, Accessibility off)."""
    q = types.SimpleNamespace(
        kCGEventKeyDown=10, kCGEventKeyUp=11, kCGEventFlagsChanged=12, kCGSessionEventTap=1, kCGHIDEventTap=0,
        kCGHeadInsertEventTap=0, kCGEventTapOptionDefault=0, kCGEventTapOptionListenOnly=1,
        kCGEventTapDisabledByTimeout=-2, kCGEventTapDisabledByUserInput=-1, kCFRunLoopCommonModes="common")

    def create(where, place, option, mask, cb, refcon):  # noqa: ANN001, ANN202
        created.append("listen-only" if option == 1 else "default")
        return "tap" if option == 1 else None

    q.CGEventTapCreate = create
    q.CFMachPortCreateRunLoopSource = lambda *a: "src"
    q.CFRunLoopAddSource = lambda *a: None
    q.CFRunLoopGetCurrent = lambda: "loop"
    q.CGEventTapEnable = lambda *a: None
    q.CGEventTapIsEnabled = lambda tap: True
    q.CFRunLoopRun = lambda: None
    return q


def test_a_listen_only_tap_says_what_to_turn_on_and_drops_the_chord(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_TALK_COMBO", "ctrl_space")
    monkeypatch.delenv("SPACEDIVE_TALK_KEY", raising=False)
    created: list[str] = []
    monkeypatch.setitem(sys.modules, "Quartz", fake_quartz(created))
    t = h.F8HoldListener(lambda: None, lambda: None)
    assert 49 in t.keycodes  # ⌃Space is armed before the tap is made
    try:
        t._run()
        assert t.tap_mode == "ListenOnly" and created[-1] == "listen-only"
        assert 49 not in t.keycodes and len(t.keys) == 1  # ⌃Space would also type a space in the app in front
        assert "Privacy & Security > Accessibility" in t.note
    finally:
        t.close()


def test_the_main_talk_key_gets_the_keyboard_switch_check():
    two = [{"InputSourceKind": "Keyboard Layout"}, {"InputSourceKind": "Keyboard Layout"}]
    one = two[:1]
    chord = f"key:49:{h.FLAG_CONTROL}"
    assert "switches keyboards with ⌃Space" in h.talk_key_note(chord, prefs=(None, two))
    assert h.talk_key_note(chord, prefs=(None, one)) == ""
    assert h.talk_key_note("section", prefs=(None, two)) == ""
    assert h.talk_key_note(f"key:49:{h.FLAG_CONTROL | h.FLAG_SHIFT}", prefs=(None, two)) == ""
