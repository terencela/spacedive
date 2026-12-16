"""The screen read and the step run on the real desktop, with a fake Accessibility module: a hung app, an app with no
focused window, greyed-out controls, invisible characters in labels, the display a window is on, an app that is not
installed. Nothing reaches the screen."""
from __future__ import annotations

import pytest

from spacedive.act import actions
from spacedive.see import desktop as d


def node(role="AXButton", title="", enabled=True, focused=False, frame=(10, 10, 80, 20), el=None, **kw):
    n = d.Node(el=el if el is not None else object(), role=role, subrole="", title=title, desc=kw.pop("desc", ""),
               value=kw.pop("value", ""), placeholder=kw.pop("placeholder", ""), help=kw.pop("help", ""), role_desc="",
               enabled=enabled, focused=focused, selected=None, frame=frame, visible=True, depth=1, **kw)
    return n


def window(*kids):
    w = node("AXWindow", "Doc", frame=(0, 0, 800, 600))
    for k in kids:
        k.parent = w
        w.children.append(k)
    return w


class FakeAS:
    """Elements are dicts of attribute -> value; a value "HUNG" answers kAXErrorCannotComplete."""

    def __init__(self):
        self.timeouts = {}

    def AXUIElementCopyAttributeValue(self, el, name, _):
        v = el.get(name) if isinstance(el, dict) else None
        if v == "HUNG":
            return d.AX_CANNOT_COMPLETE, None
        return (0, v) if v is not None else (-25212, None)

    def AXUIElementCopyMultipleAttributeValues(self, el, attrs, opts, _):
        if el.get("hung"):
            return d.AX_CANNOT_COMPLETE, None
        return 0, [el.get(a) for a in attrs]

    def AXUIElementSetMessagingTimeout(self, el, s):
        self.timeouts[id(el)] = s
        return 0

    def AXUIElementCreateApplication(self, pid):
        return {"pid": pid}

    def AXUIElementCreateSystemWide(self):
        return {"system": True}


@pytest.fixture
def fake_as(monkeypatch):
    f = FakeAS()
    monkeypatch.setattr(d, "AS", f)
    return f


# ------------------------------------------------------------------ 6: a hung app


def test_the_front_app_and_every_read_get_a_short_timeout(fake_as, monkeypatch):
    monkeypatch.setattr(d.AS, "AXIsProcessTrusted", lambda: True, raising=False)
    from spacedive.see import watch

    monkeypatch.setattr(watch, "get", lambda: None)
    desk = d.Desktop(apps=[], display="all")
    assert fake_as.timeouts[id(desk.system)] == d.SYSTEM_AX_TIMEOUT_S == 1.0
    monkeypatch.setattr(actions, "frontmost_pid", lambda: 42)
    monkeypatch.setattr(actions, "frontmost_app", lambda: "Xcode")
    _name, _pid, el = desk._front()
    assert fake_as.timeouts[id(el)] == d.APP_AX_TIMEOUT_S == 0.5


def test_a_read_the_app_cannot_answer_ends_the_walk_and_says_so(fake_as):
    w = d.Walker()
    assert w.walk({"hung": True}, 0, None, None) is None
    assert w.not_responding and w.truncated
    assert w.walk({"AXRole": "AXButton"}, 0, None, None) is None  # nothing more is read after it


def test_a_hung_window_lookup_is_reported_not_retried(fake_as):
    win, err = d.front_window({"AXFocusedWindow": "HUNG", "AXMainWindow": {"AXRole": "AXWindow"}})
    assert win is None and err == d.AX_CANNOT_COMPLETE


# ------------------------------------------------------------------ 7: no focused window


def test_the_window_is_found_without_a_focused_window(fake_as):
    main = {"AXRole": "AXWindow", "name": "main"}
    assert d.front_window({"AXFocusedWindow": None, "AXMainWindow": main}) == (main, 0)
    of_focus = {"AXRole": "AXWindow", "name": "focus"}
    assert d.front_window({"AXFocusedUIElement": {"AXWindow": of_focus}}) == (of_focus, 0)
    first = {"AXRole": "AXWindow", "name": "first"}
    assert d.front_window({"AXWindows": [{"AXRole": "AXSheet"}, first]}) == (first, 0)
    assert d.front_window({}) == (None, 0)


def test_keys_are_offered_whenever_an_app_is_in_front():
    acts = d.screen_controls("Finder", False, (None, None), [], keys=True)
    keys = [a for a in acts if a["kind"] == "key"]
    assert keys and {"enter", "escape"} <= {a["key"] for a in keys}
    assert not [a for a in d.screen_controls("Finder", False, (None, None), []) if a["kind"] == "key"]  # default stays


def test_key_actions_carry_a_short_name_and_their_help():
    enter = next(a for a in d.screen_controls("Notes", True, (None, None), []) if a.get("key") == "enter")
    assert enter["short"] == "Return" and enter["help"] == d.KEYS["enter"] and enter["label"] == d.KEYS["enter"]


# ------------------------------------------------------------------ 8: disabled controls


def test_a_greyed_out_button_is_listed_marked_and_refused():
    ids = d.Identity()
    send = node(title="Send", enabled=False)
    acts, _words, _nodes = d.build_table(window(send, node(title="Cancel")), [], ids)
    row = next(a for a in acts if a["label"].startswith("Send"))
    assert row["label"] == "Send (disabled)" and row["disabled"] is True and row["kind"] == "click"
    assert not next(a for a in acts if a["label"] == "Cancel").get("disabled")
    desk = d.Desktop.__new__(d.Desktop)
    desk.fresh = lambda page, action=None: True
    with pytest.raises(d.Refused, match="disabled"):
        desk.act({**row, "id": "e1"}, {"pid": 1})
    assert issubclass(d.Refused, d.StaleScreen)  # handled like a changed screen: the reason goes to the next decision


def test_focus_and_every_name_are_on_the_row_but_not_in_the_fingerprint():
    ids = d.Identity()
    trash = node(title="", desc="", help="Move to trash", ident="deleteButton", focused=True)
    acts, _w, _n = d.build_table(window(trash), [], ids)
    row = acts[0]
    assert row["focused"] is True and row["names"] == ["Move to trash", "deleteButton"]
    state = {"app": "Mail", "title": "t", "text": "", "actions": [row]}
    assert d.fingerprint(state) == d.fingerprint({**state, "actions": [{k: v for k, v in row.items()
                                                                         if k not in ("focused", "names")}]})


# ------------------------------------------------------------------ 13: invisible characters


def test_zero_width_and_direction_marks_are_dropped_from_labels():
    assert d._str("Send​") == "Send"
    assert d._str("‎Inbox‏ (3)﻿") == "Inbox (3)"
    assert d._str("soft­hyphen") == "softhyphen"
    assert d._str("👨‍👩‍👧") == "👨‍👩‍👧"  # the emoji joiner stays


# ------------------------------------------------------------------ 10: the display a window is on


def test_the_view_is_the_display_holding_the_window_centre():
    main, left, above = (0, 0, 1440, 900), (-1920, 0, 1920, 1080), (0, -1080, 1920, 1080)
    displays = [main, left, above]
    assert d.display_for((-1500, 100, 800, 600), displays) == left
    assert d.display_for((200, -900, 600, 400), displays) == above
    assert d.display_for((100, 100, 400, 300), displays) == main
    assert d.display_for((-300, 100, 500, 300), displays) == left  # centre at -50: the left display
    assert d.display_for(None, displays) is None and d.display_for((0, 0, 10, 10), []) is None


# ------------------------------------------------------------------ 12: opening an app


def test_an_app_that_is_not_installed_is_not_opened(monkeypatch):
    from spacedive.act import app_names

    ran = []
    monkeypatch.setattr(app_names, "resolve", lambda name: None)
    monkeypatch.setattr(actions, "app_exists", lambda name: False)
    monkeypatch.setattr(actions.subprocess, "Popen", lambda argv, **k: ran.append(argv))
    assert actions.open_app("Flurble") is False and ran == []
    monkeypatch.setattr(actions, "frontmost_app", lambda: "Finder")
    assert actions.focus_app("Flurble", timeout=0.2) is False and ran == []
    monkeypatch.setattr(actions, "app_exists", lambda name: True)
    assert actions.open_app("Flurble") is True and ran == [["open", "-a", "Flurble"]]


def test_opening_an_unknown_app_in_a_task_says_so(monkeypatch):
    desk = d.Desktop.__new__(d.Desktop)
    desk.fresh = lambda page, action=None: True
    desk.owned, desk.display = set(), None
    monkeypatch.setattr(d.Desktop, "_pid_of", staticmethod(lambda name: 0))
    monkeypatch.setattr(actions, "open_app", lambda name: False)
    with pytest.raises(d.Refused, match="No app named “Flurble”"):
        desk.act({"id": "app:Flurble", "kind": "open_app", "app": "Flurble"}, {"pid": 1})
    monkeypatch.setattr(actions, "open_app", lambda name: True)
    monkeypatch.setattr(actions, "focus_app", lambda name, timeout=2.0: False)
    with pytest.raises(d.Refused, match="did not come to the front"):
        desk.act({"id": "app:Notes", "kind": "open_app", "app": "Notes"}, {"pid": 1})
    assert desk.owned == set()  # never pid 0
