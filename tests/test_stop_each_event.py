"""Stop is checked right before every input event goes out, not only between steps (spacedive/act/synth.post,
spacedive/act/actions._osascript, spacedive/see/macos_control.ax_click / ax_set_value)."""
from __future__ import annotations

import threading
import types

import pytest

from spacedive import control
from spacedive.act import synth


class Q:
    """A fake Quartz: events are dicts, posts are recorded."""
    kCGHIDEventTap = 0
    kCGEventSourceUserData = 42
    kCGKeyboardEventKeycode = 9

    def __init__(self, on_post=None):
        self.posted = []
        self.on_post = on_post

    def CGEventSetIntegerValueField(self, ev, field, value):
        ev.setdefault("fields", {})[field] = value

    def CGEventGetIntegerValueField(self, ev, field):
        return ev.get("code", 0)

    def CGEventGetType(self, ev):
        return ev["type"]

    def CGEventGetLocation(self, ev):
        return types.SimpleNamespace(x=0.0, y=0.0)

    def CGEventPost(self, tap, ev):
        self.posted.append(ev)
        if self.on_post:
            self.on_post(len(self.posted))

    def CGEventPostToPid(self, pid, ev):
        self.CGEventPost(0, ev)


def key(code, down=True):
    return {"type": synth.KEY_DOWN if down else synth.KEY_UP, "code": code}


@pytest.fixture(autouse=True)
def _clean():
    synth.reset()
    control.CANCEL.clear()
    yield
    control.CANCEL.clear()
    synth.reset()


def test_nothing_goes_out_after_a_stop():
    q = Q()
    control.CANCEL.set()
    with pytest.raises(synth.Stopped):
        synth.post(key(0), Q=q)
    assert q.posted == []


def test_a_stop_lands_between_two_characters():
    """A word typed as key events: Stop pressed after the third event, the fourth never goes out."""
    q = Q(on_post=lambda n: control.CANCEL.set() if n == 3 else None)
    sent = 0
    with pytest.raises(synth.Stopped):
        for code in (4, 14, 37, 37, 31):  # "hello"
            synth.post(key(code), Q=q)
            sent += 1
            synth.post(key(code, down=False), Q=q)
    # h down, h up, e down; Stop; e's up still goes out (nothing stays pressed), the next letter never does
    assert [(e["code"], e["type"]) for e in q.posted] == [(4, synth.KEY_DOWN), (4, synth.KEY_UP), (14, synth.KEY_DOWN),
                                                          (14, synth.KEY_UP)]
    assert sent == 2 and synth.held()["keys"] == []


def test_the_up_of_a_held_key_still_goes_out():
    q = Q()
    synth.post(key(56), Q=q)  # shift down
    control.CANCEL.set()
    synth.post(key(56, down=False), Q=q)  # its up is allowed: nothing stays pressed
    with pytest.raises(synth.Stopped):
        synth.post(key(56, down=False), Q=q)  # an up of something not held is new input
    assert len(q.posted) == 2


def test_a_held_button_up_still_goes_out():
    q = Q()
    synth.post({"type": synth.LEFT_DOWN, "at": (1, 1)}, Q=q)
    control.CANCEL.set()
    synth.post({"type": synth.LEFT_UP, "at": (1, 1)}, Q=q)
    assert synth.held()["buttons"] == {}


def test_an_older_command_cannot_send_after_a_newer_one_started():
    q = Q()
    out = {}
    ready, go = threading.Event(), threading.Event()

    def old_task():
        gen = control.begin_task(control.new_task())
        ready.set()
        go.wait(2)
        try:
            synth.post(key(0), Q=q)
            out["sent"] = True
        except synth.Stopped:
            out["sent"] = False
        finally:
            control.end_task(gen)

    t = threading.Thread(target=old_task)
    t.start()
    ready.wait(2)
    control.new_task()  # a newer command on another thread: the old one's generation is over
    go.set()
    t.join(2)
    assert out == {"sent": False} and q.posted == []


def test_the_panels_undo_still_goes_out_after_a_stop():
    q = Q()
    control.CANCEL.set()
    synth.post(key(6), Q=q, always=True)
    assert len(q.posted) == 1


def test_system_events_keystrokes_check_too(monkeypatch):
    from spacedive.act import actions

    ran = []
    monkeypatch.setattr(actions.subprocess, "run", lambda *a, **k: ran.append(a) or types.SimpleNamespace(returncode=0, stdout="", stderr=""))
    control.CANCEL.set()
    with pytest.raises(synth.Stopped):
        actions.type_text("hello")
    assert ran == []
    control.CANCEL.clear()
    actions._osascript("return 1")  # not input: runs as before
    assert ran


def test_ax_press_checks_too():
    from spacedive.see import macos_control

    control.CANCEL.set()
    with pytest.raises(synth.Stopped):
        macos_control.ax_click(object())
    with pytest.raises(synth.Stopped):
        macos_control.ax_set_value(object(), "x")
