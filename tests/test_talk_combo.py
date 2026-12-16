"""Hold ⌃Space to talk, beside the § key (spacedive/voice/hotkey.py), and its fallback where macOS uses ⌃Space."""
from __future__ import annotations

import pytest

from spacedive.voice import hotkey as h

ONE = [{"InputSourceKind": "Keyboard Layout", "KeyboardLayout Name": "Swiss German"},
       {"InputSourceKind": "Non Keyboard Input Method", "Bundle ID": "com.apple.CharacterPaletteIM"},
       {"InputSourceKind": "Non Keyboard Input Method", "Bundle ID": "com.apple.PressAndHold"}]
TWO = ONE + [{"InputSourceKind": "Keyboard Layout", "KeyboardLayout Name": "U.S."}]
CTRL, SHIFT = h.FLAG_CONTROL, h.FLAG_SHIFT


def entry(enabled: bool, key: int = 49, flags: int = 262144) -> dict:
    return {"enabled": int(enabled), "value": {"parameters": [32, key, flags], "type": "standard"}}


# ------------------------------------------------------------------ which chord

def test_one_keyboard_keeps_control_space():
    assert h.combo_key("auto", prefs=(None, ONE)).mods == CTRL


def test_several_keyboards_move_to_control_shift_space():
    key = h.combo_key("auto", prefs=(None, TWO))  # never touched: the macOS default ⌃Space switch is on
    assert key.mods == CTRL | SHIFT and key.name == "ctrl_shift_space"
    assert h.chord_label(49, key.mods) == "⌃⇧Space"


def test_switch_turned_off_or_moved_keeps_control_space():
    off = {"60": entry(False), "61": entry(False, flags=786432)}
    assert h.combo_key("auto", prefs=(off, TWO)).mods == CTRL
    moved = {"60": entry(True, flags=0x100000)}  # previous source moved to ⌘Space
    assert h.combo_key("auto", prefs=(moved, TWO)).mods == CTRL


def test_unreadable_prefs_keep_the_default():
    assert h.combo_key("auto", prefs=(None, None)).mods == CTRL
    broken = {"60": {"enabled": 1, "value": "nonsense"}}
    assert (49, CTRL) in h.detect_layout_clash(prefs=(broken, TWO)).switch_chords  # unreadable: assume macOS has it


def test_only_keyboards_count():
    assert h.detect_layout_clash(prefs=(None, ONE)).keyboards == 1
    assert h.detect_layout_clash(prefs=(None, TWO)).keyboards == 2
    assert h.detect_layout_clash(prefs=(None, None)).keyboards == 0


def test_chosen_chord_is_kept_and_explained():
    key = h.combo_key("ctrl_space", prefs=(None, TWO))
    assert key.mods == CTRL
    note = h.combo_note("ctrl_space", prefs=(None, TWO))
    assert note.startswith("Your Mac switches keyboards with ⌃Space") and "⌃⇧Space" in note
    assert h.combo_note("ctrl_space", prefs=(None, ONE)) == ""
    assert h.combo_note("auto", prefs=(None, TWO)) == "Your Mac switches keyboards with ⌃Space, so Spacedive listens on ⌃⇧Space."
    assert h.combo_note("auto", prefs=(None, ONE)) == ""


def test_off_and_duplicates():
    assert h.combo_key("off", prefs=(None, ONE)) is None
    same = h.talk_key("key:49:262144")  # the main talk key was recorded as ⌃Space already
    assert h.combo_key("auto", prefs=(None, ONE), main=same) is None
    assert h.combo_key("auto", prefs=(None, ONE), main=h.talk_key("section")) is not None


def test_never_the_text_box_shortcut():
    for v in h.COMBO_CHOICES[:-1]:
        key = h.combo_key(v, prefs=(None, TWO))
        assert not key.mods & h.FLAG_COMMAND  # ⌘⇧Space stays the text box


def test_labels(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_TALK_COMBO", "ctrl_space")
    monkeypatch.delenv("SPACEDIVE_TALK_KEY", raising=False)
    assert h.talk_label() == "⌃Space"
    monkeypatch.setenv("SPACEDIVE_TALK_COMBO", "off")
    assert h.talk_label() == "§"


# ------------------------------------------------------------------ the listener's decisions

@pytest.fixture
def tap(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_TALK_COMBO", "ctrl_space")
    monkeypatch.delenv("SPACEDIVE_TALK_KEY", raising=False)
    events: list[str] = []
    t = h.F8HoldListener(lambda: events.append("press"), lambda: events.append("release"))
    t._dispatch = lambda fn, at=None: fn()  # synchronous for the test
    t.events = events
    return t


def test_control_space_hold_talks_and_swallows(tap):
    assert tap.handle("down", 49, CTRL) is False
    assert tap.handle("down", 49, CTRL) is False  # auto-repeat
    assert tap.handle("up", 49, CTRL) is False
    assert tap.events == ["press", "release"]


def test_letting_go_of_control_first_types_no_spaces(tap):
    tap.handle("down", 49, CTRL)
    assert tap.handle("down", 49, 0) is False  # repeat after ⌃ came up: still ours
    assert tap.handle("up", 49, 0) is False
    assert tap.events == ["press", "release"]


def test_plain_space_and_other_chords_keep_typing(tap):
    assert tap.handle("down", 49, 0) is True
    assert tap.handle("up", 49, 0) is True
    assert tap.handle("down", 49, h.FLAG_COMMAND | SHIFT) is True  # ⌘⇧Space: the text box's own hot key
    assert tap.handle("up", 49, h.FLAG_COMMAND | SHIFT) is True
    assert tap.handle("down", 49, CTRL | SHIFT) is True  # ⌃⇧Space is not the chosen chord
    assert tap.events == []


def test_section_key_still_talks(tap):
    code = next(iter(tap.key.keycodes))
    assert tap.handle("down", code, 0) is False
    assert tap.handle("up", code, 0) is False
    assert tap.events == ["press", "release"]


def test_one_hold_at_a_time(tap):
    code = next(iter(tap.key.keycodes))
    tap.handle("down", code, 0)
    assert tap.handle("down", 49, CTRL) is False  # ⌃Space during a § hold: no second press
    assert tap.handle("up", 49, CTRL) is False  # its own up is swallowed, but does not end the § hold
    assert tap.events == ["press"]
    tap.handle("up", code, 0)
    assert tap.events == ["press", "release"]


def test_stray_key_up_passes(tap):
    assert tap.handle("up", 49, CTRL) is True  # never saw its down: not ours


def test_off_listens_to_section_only(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_TALK_COMBO", "off")
    monkeypatch.delenv("SPACEDIVE_TALK_KEY", raising=False)
    t = h.F8HoldListener(lambda: None, lambda: None)
    assert 49 not in t.keycodes and len(t.keys) == 1


def test_settings_field_and_panel_label(monkeypatch):
    from spacedive import settings
    from spacedive.pointer import feed

    assert settings.FIELDS["talk_combo"].default == "auto"
    assert settings.valid("talk_combo", "ctrl_shift_space") and not settings.valid("talk_combo", "cmd_space")
    assert feed.talk_combo_label("ctrl_space") == "⌃Space"
    assert feed.talk_combo_label("auto", prefs=(None, TWO)) == "⌃⇧Space"
    assert feed.talk_combo_label("off") == ""
