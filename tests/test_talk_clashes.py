"""Who else uses a talk key (spacedive/voice/clashes.py) and what Settings shows (hotkey.talk_notes); a talk key changed in
Settings is used without a restart; right ⌘ / right ⌃ can be held. Fakes only: no real preferences, no Carbon."""
from __future__ import annotations

import json

import pytest

from spacedive.voice import clashes as c
from spacedive.voice import hotkey as h

CTRL, OPT, SHIFT, CMD = c.CONTROL, c.OPTION, c.SHIFT, c.COMMAND
TWO = [{"InputSourceKind": "Keyboard Layout"}, {"InputSourceKind": "Keyboard Layout"}]
ONE = TWO[:1]


def entry(enabled: bool, key: int = 49, flags: int = CTRL) -> dict:
    return {"enabled": int(enabled), "value": {"parameters": [32, key, flags], "type": "standard"}}


# ------------------------------------------------------------------ macOS's own shortcuts

def test_factory_spotlight_and_keyboard_switch_only_with_two_keyboards():
    one = c.macos_owners(None, keyboards=1)
    assert any(o.key.same(c.Key(49, CMD)) and o.what == "opens Spotlight" for o in one)
    assert not any(o.key.same(c.Key(49, CTRL)) for o in one)
    assert any(o.key.same(c.Key(49, CTRL)) for o in c.macos_owners(None, keyboards=2))


def test_turned_off_and_moved_shortcuts():
    off = c.macos_owners({"64": entry(False, flags=CMD), "60": entry(False)}, keyboards=2)
    assert not any(o.key.same(c.Key(49, CMD)) or o.key.same(c.Key(49, CTRL)) for o in off)
    moved = c.macos_owners({"64": entry(True, key=1, flags=CMD | OPT)}, keyboards=1)
    assert any(o.key.same(c.Key(1, CMD | OPT)) and o.what == "opens Spotlight" for o in moved)
    assert c.macos_owners({"64": entry(True, key=65535, flags=0)}, keyboards=1)  # "none" entries are skipped, rest stay


def test_fn_key_use():
    assert any(o.key.same(c.Key(63, held=True)) and "Dictation" in o.what for o in c.macos_owners({}, 1, fn_usage=3))
    assert not any(o.key.held for o in c.macos_owners({}, 1, fn_usage=0))


# ------------------------------------------------------------------ app preference formats

def test_formats():
    assert c.electron_key("Alt+Space") == c.Key(49, OPT)
    assert c.electron_key("CommandOrControl+Shift+K") == c.Key(40, CMD | SHIFT)
    assert c.electron_key("Alt+Nonsense") is None
    assert c.carbon_key(49, 2048) == c.Key(49, OPT)  # ChatGPT's KeyboardShortcuts value
    assert c.carbon_key(18, 2560) == c.Key(18, OPT | SHIFT)
    assert c.word_key("Command-49") == c.Key(49, CMD)  # Raycast
    assert c.keycode_list_key("63") == c.Key(63, held=True)  # fn held
    assert c.keycode_list_key("49+63") == c.Key(49, c.FN)  # fn+Space is not Space
    assert c.keycode_list_key("55+59+9") == c.Key(9, CMD | CTRL)


def grok(tmp_path, settings: dict | None) -> c.Reader:
    if settings is not None:
        d = tmp_path / "Library/Application Support/Grok Bot"
        d.mkdir(parents=True)
        (d / "spotlight-settings.json").write_text(json.dumps({"version": 1, **settings}))
    return c.Reader(home=tmp_path, defaults=lambda domain, key: None)


def only(name: str):  # noqa: ANN201
    return [a for a in c.APPS if a.name == name]


def test_grok_from_its_file(tmp_path):
    owners = c.app_owners(grok(tmp_path, {"isEnabled": True, "shortcut": "Control+Space"}), lambda a: True, only("Grok"))
    assert [(o.who, o.key) for o in owners] == [("Grok", c.Key(49, CTRL))]
    assert c.line(c.Key(49, CTRL), owners) == "Grok also uses ⌃Space. Pick another key or change it in Grok."


def test_grok_turned_off_missing_or_not_installed(tmp_path):
    off = grok(tmp_path, {"isEnabled": False, "shortcut": "Alt+Space"})
    assert c.app_owners(off, lambda a: True, only("Grok")) == []
    fresh = c.Reader(home=tmp_path / "nobody", defaults=lambda d, k: None)
    assert [o.key for o in c.app_owners(fresh, lambda a: True, only("Grok"))] == [c.Key(49, OPT)]  # its factory key
    assert c.app_owners(fresh, lambda a: False, only("Grok")) == []  # not on this Mac: nothing claimed


def test_chatgpt_and_raycast_from_defaults(tmp_path):
    vals = {("com.openai.chat", "KeyboardShortcuts_toggleLauncher"): '{"carbonKeyCode":49,"carbonModifiers":4096}',
            ("com.raycast.macos", "raycastGlobalHotkey"): "Command-49"}
    r = c.Reader(home=tmp_path, defaults=lambda d, k: vals.get((d, k)))
    got = {o.who: o.key for o in c.app_owners(r, lambda a: a.name in ("ChatGPT", "Raycast"))}
    assert got == {"ChatGPT": c.Key(49, CTRL), "Raycast": c.Key(49, CMD)}
    off = c.Reader(home=tmp_path, defaults=lambda d, k: "0")
    assert c.app_owners(off, lambda a: True, only("ChatGPT")) == []




def test_a_broken_file_never_breaks_settings(tmp_path):
    d = tmp_path / "Library/Application Support/Grok Bot"
    d.mkdir(parents=True)
    (d / "spotlight-settings.json").write_text("{not json")
    r = c.Reader(home=tmp_path, defaults=lambda a, b: None)
    assert [o.key for o in c.app_owners(r, lambda a: True, only("Grok"))] == [c.Key(49, OPT)]


# ------------------------------------------------------------------ the lines

def test_lines():
    k = c.Key(49, OPT)
    two = [c.Owner("Grok", k), c.Owner("ChatGPT", k)]
    assert c.line(k, two) == "Grok and ChatGPT also use ⌥Space. Pick another key or change it there."
    mac = [c.Owner("macOS", c.Key(49, CMD), "opens Spotlight", c.SYSTEM_SHORTCUTS)]
    assert c.line(c.Key(49, CMD), mac).startswith("macOS also uses ⌘Space: it opens Spotlight.")
    assert c.line(k, []) == ""


def test_any_other_app_through_the_carbon_question():
    scan = c.Scan(macos=[], apps=[], probe=lambda key: key == c.Key(49, CTRL | OPT))
    owners = scan.owners(c.Key(49, CTRL | OPT))
    assert c.line(c.Key(49, CTRL | OPT), owners) == "Another app also uses ⌃⌥Space. Pick another key."
    assert scan.owners(c.Key(49, CTRL)) == []


def test_the_carbon_question_skips_plain_and_held_keys():
    assert c.held_by_another_app(c.Key(10)) is None
    assert c.held_by_another_app(c.Key(61, held=True)) is None


# ------------------------------------------------------------------ Settings: the line and the one-click fix

def scan_with(*owners: c.Owner, probe=None) -> c.Scan:  # noqa: ANN001
    return c.Scan(macos=[], apps=list(owners), probe=probe)


def test_chord_used_by_grok_offers_control_shift_space(monkeypatch):
    monkeypatch.setattr(h, "keyboard_layout", lambda: "ISO")  # the key left of 1 is § on this (Swiss) keyboard
    notes = h.talk_notes({"talk_key": "section", "talk_combo": "ctrl_space"},
                         scan=scan_with(c.Owner("Grok", c.Key(49, CTRL))), prefs=(None, ONE))
    assert notes["talk_combo"]["line"] == "Grok also uses ⌃Space. Pick another key or change it in Grok."
    assert notes["talk_combo"]["fix"] == {"value": "ctrl_shift_space", "label": "⌃⇧Space"}
    assert notes["talk_key"] == {"label": "§", "line": "", "fix": None}


def test_both_chords_taken_offers_off():
    scan = scan_with(c.Owner("Grok", c.Key(49, CTRL)), c.Owner("Raycast", c.Key(49, CTRL | SHIFT)))
    notes = h.talk_notes({"talk_key": "section", "talk_combo": "ctrl_space"}, scan=scan, prefs=(None, ONE))
    assert notes["talk_combo"]["fix"] == {"value": "off", "label": "Off"}


def test_recorded_option_space_offers_the_section_key():
    notes = h.talk_notes({"talk_key": f"key:49:{OPT}", "talk_combo": "off"},
                         scan=scan_with(c.Owner("Grok", c.Key(49, OPT)), c.Owner("ChatGPT", c.Key(49, OPT))),
                         prefs=(None, ONE))
    assert notes["talk_key"]["label"] == "⌥Space"
    assert "Grok and ChatGPT also use ⌥Space" in notes["talk_key"]["line"]
    assert notes["talk_key"]["fix"] == {"value": "section", "label": h.key_label("section")}




def test_no_clash_no_line():
    notes = h.talk_notes({"talk_key": "section", "talk_combo": "ctrl_space"}, scan=scan_with(), prefs=(None, ONE))
    assert notes["talk_combo"] == {"label": "⌃Space", "line": "", "fix": None}


def test_keyboard_switch_line_still_offers_a_fix():
    notes = h.talk_notes({"talk_key": "section", "talk_combo": "ctrl_space"}, scan=scan_with(), prefs=(None, TWO))
    assert notes["talk_combo"]["line"].startswith("Your Mac switches keyboards with ⌃Space")
    assert notes["talk_combo"]["fix"]["value"] == "ctrl_shift_space"


def test_automatic_steps_aside_for_an_app(monkeypatch):
    monkeypatch.setattr(c, "app_owners", lambda *a, **k: [c.Owner("Grok", c.Key(49, CTRL))])
    key = h.combo_key("auto")
    assert key.name == "ctrl_shift_space"
    monkeypatch.setattr(h, "detect_layout_clash", lambda *a, **k: h.LayoutClash((49, CTRL), 1, frozenset()))
    assert h.combo_note("auto") == "Grok uses ⌃Space, so Spacedive listens on ⌃⇧Space."
    monkeypatch.setattr(c, "app_owners", lambda *a, **k: [])
    assert h.combo_key("auto").name == "ctrl_space"


def test_labels():
    assert h.key_label("key:54") == "Right ⌘"
    assert h.key_label("key:62") == "Right ⌃"
    assert h.key_label("key:80") == "F19"
    assert h.key_label(f"key:49:{OPT}") == "⌥Space"
    assert h.key_label(f"key:40:{CMD | SHIFT}") == "⇧⌘K"


# ------------------------------------------------------------------ the listener

@pytest.fixture
def listener(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_TALK_COMBO", "off")
    monkeypatch.delenv("SPACEDIVE_TALK_KEY", raising=False)
    events: list[str] = []
    t = h.F8HoldListener(lambda: events.append("press"), lambda: events.append("release"))
    t._dispatch = lambda fn, at=None: fn()
    t.events = events
    return t


def test_a_new_talk_key_is_used_without_a_restart(listener, monkeypatch):
    from spacedive import settings

    stamp = {"v": (1, 1)}
    monkeypatch.setattr(h, "_settings_stamp", lambda: stamp["v"])
    monkeypatch.setattr(settings, "current", lambda env=None: {"talk_key": f"key:49:{OPT}", "talk_combo": "off"})
    listener._stamp = (1, 1)
    assert listener.reload_if_changed() is False  # file unchanged
    stamp["v"] = (2, 1)
    assert listener.reload_if_changed() is True
    assert listener.handle("down", 49, OPT) is False and listener.events == ["press"]  # ⌥Space talks and is swallowed
    assert listener.handle("up", 49, OPT) is False and listener.events == ["press", "release"]
    assert listener.handle("down", 49, 0) is True  # plain Space still types
    stamp["v"] = (3, 1)
    assert listener.reload_if_changed() is False  # same values: nothing to do


def test_a_hold_on_the_old_key_still_ends(listener, monkeypatch):
    code = next(iter(listener.key.keycodes))
    assert listener.handle("down", code, 0) is False
    listener.use("right_option", "off")  # changed in Settings mid-hold
    assert listener.handle("up", code, 0) is False and listener.events == ["press", "release"]


@pytest.mark.parametrize("value,code,flag,mine,twin", [("key:54", 54, CMD, 0x10, 0x08), ("key:62", 62, CTRL, 0x2000, 0x01)])
def test_right_command_and_control_can_be_held(monkeypatch, value, code, flag, mine, twin):
    monkeypatch.setenv("SPACEDIVE_TALK_COMBO", "off")
    monkeypatch.setenv("SPACEDIVE_TALK_KEY", value)
    events: list[str] = []
    t = h.F8HoldListener(lambda: events.append("press"), lambda: events.append("release"))
    t._dispatch = lambda fn, at=None: fn()
    assert t.key.is_modifier
    assert t.handle("flags", code, flag | twin) is True and events == []  # the left key alone: not ours
    assert t.handle("flags", code, flag | mine) is True and events == ["press"]  # flags always pass through
    t.handle("flags", code, flag | twin)  # right let go while left still held
    assert events == ["press", "release"]
