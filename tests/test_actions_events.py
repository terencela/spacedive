"""Typed text and shortcuts as key events: whole emoji, Shift+Return between lines, explicit modifier flags, shortcut
letters on the layout in use. Fake Quartz only: nothing reaches the screen."""
from __future__ import annotations

import types

import pytest

from spacedive import control
from spacedive.act import keymap, synth
from spacedive.see import desktop
from spacedive.act import mouse as _mouse

REAL_MOUSE_SINK = _mouse.QuartzSink  # conftest swaps the module's sink for a recorder; this one posts to FakeQ


class FakeQ:
    kCGHIDEventTap = 0
    kCGEventSourceUserData = 42
    kCGKeyboardEventKeycode = 9
    kCGMouseEventClickState = 1
    kCGEventMouseMoved, kCGEventLeftMouseDown, kCGEventLeftMouseUp = 5, 1, 2
    kCGEventRightMouseDown, kCGEventRightMouseUp, kCGEventLeftMouseDragged = 3, 4, 6
    kCGMouseButtonLeft, kCGMouseButtonRight = 0, 1
    kCGEventFlagMaskCommand = 0x100000
    kCGScrollEventUnitPixel = 0

    def __init__(self):
        self.posted = []
        self.sources = []

    def CGEventSourceCreate(self, state):
        self.sources.append(state)
        return "src"

    def CGEventSourceSetLocalEventsSuppressionInterval(self, src, s):
        self.quiet = s

    def CGEventCreateKeyboardEvent(self, src, code, down):
        return {"type": synth.KEY_DOWN if down else synth.KEY_UP, "code": code, "src": src}

    def CGEventCreateMouseEvent(self, src, kind, at, btn):
        return {"type": kind, "at": at, "btn": btn, "src": src}

    def CGEventSetFlags(self, ev, flags):
        ev["flags"] = flags

    def CGEventKeyboardSetUnicodeString(self, ev, n, s):
        ev["n"], ev["text"] = n, s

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

    def CGEventPostToPid(self, pid, ev):
        ev["pid"] = pid
        self.posted.append(ev)


@pytest.fixture(autouse=True)
def _clean():
    synth.reset()
    control.CANCEL.clear()
    yield
    synth.reset()


@pytest.fixture
def q(monkeypatch):
    fake = FakeQ()
    monkeypatch.setattr(desktop, "Quartz", fake)
    monkeypatch.setattr(desktop.time, "sleep", lambda s: None)
    return fake


def typed(q):
    return [e for e in q.posted if "text" in e and e["type"] == synth.KEY_DOWN]


def test_an_emoji_with_a_skin_tone_is_typed_whole(q):
    desktop.Desktop.type_unicode("Hi 👋🏽 ok")
    downs = typed(q)
    assert "".join(e["text"] for e in downs) == "Hi 👋🏽 ok"
    assert all(e["n"] == desktop.utf16_len(e["text"]) for e in downs)  # counted in UTF-16 units, not code points
    assert desktop.utf16_len("Hi 👋🏽 ok") == 10


def test_long_text_is_cut_only_between_visible_characters():
    text = "ab" + "👨‍👩‍👧" * 3 + "🇨🇭" * 4 + "é" * 30
    parts = desktop.utf16_chunks(text, 20)
    assert "".join(parts) == text
    assert all(desktop.utf16_len(p) <= 20 for p in parts)
    for p in parts:  # no part starts with a joiner, a skin tone, a lone flag half or an accent mark
        assert not desktop._joins("x", p[0]) and p.encode("utf-16-le").decode("utf-16-le") == p
    assert "🇨🇭" in "".join(parts) and all(p.count("\U0001F1E8") == p.count("\U0001F1ED") for p in parts)


def test_lines_are_joined_with_shift_return_never_a_bare_return(q):
    desktop.Desktop.type_unicode("first\r\nsecond\nthird")
    returns = [e for e in q.posted if e.get("code") == 36]
    assert len(returns) == 4 and all(e["flags"] == desktop.SHIFT_FLAG for e in returns)
    assert "".join(e["text"] for e in typed(q)) == "firstsecondthird"


def test_every_typed_key_event_says_no_modifier_is_held(q):
    desktop.Desktop.type_unicode("hello")
    assert q.posted and all(e["flags"] == 0 for e in q.posted)
    assert all(e["src"] == "src" for e in q.posted)  # one source, built with suppression 0
    assert q.quiet == 0.0


def test_clicks_and_glides_carry_explicit_flags(q, monkeypatch):
    from spacedive.act import mouse, pointer
    from spacedive.act import drag

    monkeypatch.setattr(desktop, "_own_move", lambda x, y: None)
    from spacedive.act import run_mode

    monkeypatch.setattr(run_mode, "background", lambda: False)
    desktop.Desktop._click(10, 20)
    import sys

    monkeypatch.setitem(sys.modules, "Quartz", q)
    REAL_MOUSE_SINK().post("down", 1, 2)
    drag.QuartzSink().post("drag", 3, 4)
    pointer.QuartzSink().post("down", 5, 6, cmd=True)
    pointer.QuartzSink().post("up", 5, 6)
    flags = [e["flags"] for e in q.posted]
    assert flags == [0, 0, 0, 0, 0, FakeQ.kCGEventFlagMaskCommand, 0]


def test_held_keys_come_up_in_the_app_they_went_down_in():
    q = FakeQ()
    synth.post(q.CGEventCreateKeyboardEvent(None, 7, True), pid=321, Q=q)
    synth.post(q.CGEventCreateKeyboardEvent(None, 8, True), Q=q)
    q.posted.clear()
    synth.release_held(q)
    assert {(e["code"], e.get("pid")) for e in q.posted} == {(7, 321), (8, None)}


# ------------------------------------------------------------------ keyboard layouts

US_ROW = {0: "a", 6: "z", 12: "q", 13: "w", 16: "y", 1: "s"}
QWERTZ = {**US_ROW, 6: "y", 16: "z"}  # Swiss / German: Z and Y swap places
AZERTY = {**US_ROW, 0: "q", 12: "a", 13: "z", 6: "w"}  # French: A↔Q, Z↔W


def probe_of(rows):
    return lambda code, flags: (rows.get(code, "") if flags == 0 else "")


def test_build_table_keeps_the_plain_layer_first():
    rows = lambda code, flags: {(0, 0): "a", (1, keymap.SHIFT): "a", (2, keymap.OPTION): "@"}.get((code, flags), "")
    t = keymap.build_table(rows)
    assert t["a"] == (0, 0) and t["@"] == (2, keymap.OPTION)


@pytest.mark.parametrize("rows,undo,select_all", [(US_ROW, 6, 0), (QWERTZ, 16, 0), (AZERTY, 13, 12)])
def test_shortcut_letters_follow_the_layout(rows, undo, select_all):
    km = keymap.Keymap(reader=lambda: keymap.build_table(probe_of(rows)), ident=lambda: "x")
    assert km.shortcut_code("z", 6, keymap.COMMAND) == undo
    assert km.shortcut_code("a", 0, keymap.COMMAND) == select_all  # AZERTY: never ⌘Q
    assert km.shortcut_code("w", 13, 0) == 13  # a key alone keeps its place (games: W A S D)
    assert km.shortcut_code("w", 13, keymap.SHIFT) == 13


def test_the_table_is_read_again_when_the_layout_changes():
    layout = {"id": "us"}
    clock = {"t": 0.0}
    km = keymap.Keymap(reader=lambda: keymap.build_table(probe_of(US_ROW if layout["id"] == "us" else QWERTZ)),
                       ident=lambda: layout["id"], clock=lambda: clock["t"])
    assert km.shortcut_code("z", 6, keymap.COMMAND) == 6
    layout["id"] = "swiss"
    clock["t"] = 1.0
    assert km.shortcut_code("z", 6, keymap.COMMAND) == 16


def test_no_layout_reading_falls_back_to_us_places():
    def broken():
        raise OSError("no Carbon")

    km = keymap.Keymap(reader=broken, ident=lambda: "")
    assert km.shortcut_code("z", 6, keymap.COMMAND) == 6 and km.shortcut_code("a", 0, keymap.CONTROL) == 0


def test_fast_key_shortcuts_use_the_layout(monkeypatch):
    km = keymap.Keymap(reader=lambda: keymap.build_table(probe_of(QWERTZ)), ident=lambda: "swiss")
    monkeypatch.setattr(keymap, "KEYMAP", km)
    from spacedive.fast import keys

    sink = keys.QuartzSink.__new__(keys.QuartzSink)
    sink.Q, sink.post, sink.source = FakeQ(), False, None
    sent = []
    sink.Q.CGEventCreateKeyboardEvent = lambda src, code, down: sent.append(code) or {"code": code}
    sink._send(keys.key("cmd+z"), True)
    sink._send(keys.key("z"), True)  # a game key: the US place
    assert sent == [16, 6]
