"""Live tools name their controls and stay safe: a target ("second row", "Send button") is matched against the
window's elements; raw pixels only near a control or on a canvas; typing, drags and scrolls stop when the user talks
over them, and a drag always lets go of the button; pause, read-only and the broker's no are obeyed; Return and Space
ask where they send, run or submit; typing names its field. Fake hands only: no screen, no input."""
from __future__ import annotations

import json
import sys

import pytest

from spacedive import broker
from spacedive.live.tools import Geometry, ToolBox, key_gate, key_label, match_target

sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent))
from test_live import FakeHands  # noqa: E402


def _risky(answer: bool) -> list:
    asked: list = []

    class Rec:
        def ask(self, req):  # noqa: ANN001
            asked.append(req.label)
            return answer

    broker.use(broker.Broker(Rec(), None, policy="risky"))
    return asked


# ---------------------------------------------------------------- L12 typing and drags stop when interrupted


def test_typing_stops_between_chunks_when_cancelled():
    tb: ToolBox

    class H(FakeHands):
        def type_text(self, text):  # noqa: ANN001
            super().type_text(text)
            tb.cancel.set()  # the user talked over it after the first chunk

    h = H()
    tb = ToolBox(h)
    out = tb.run("type_text", {"text": "a long sentence that takes a while to type", "submit": True})
    assert out["ok"] is False and out["stopped"] is True
    assert len([c for c in h.calls if c[0] == "type"]) == 1
    assert ("key", "enter") not in h.calls


def test_a_drag_that_fails_or_stops_midway_lets_go_of_the_button(monkeypatch):
    import Quartz  # type: ignore

    from spacedive.live import hands as hands_mod

    posted: list[tuple] = []
    fail = {"on": True}

    def fake_post(ev, Q=None, always=False, pid=0):  # noqa: ANN001, ANN202
        kind = Quartz.CGEventGetType(ev)
        posted.append((kind, always))
        if fail["on"] and kind == Quartz.kCGEventLeftMouseDragged and len(posted) == 5:
            raise RuntimeError("event tap gone")

    monkeypatch.setattr(hands_mod, "synth_post", fake_post)
    monkeypatch.setattr(hands_mod.time, "sleep", lambda s: None)
    h = hands_mod.MacHands.__new__(hands_mod.MacHands)
    h.should_stop = lambda: False
    with pytest.raises(RuntimeError):
        h.drag(10, 10, 200, 10)
    assert posted[-1] == (Quartz.kCGEventLeftMouseUp, True)
    posted.clear()
    fail["on"] = False
    n = {"steps": 0}

    def stop_after_three():  # noqa: ANN202
        n["steps"] += 1
        return n["steps"] > 3

    h.should_stop = stop_after_three
    h.drag(10, 10, 200, 10)
    drags = [p for p in posted if p[0] == Quartz.kCGEventLeftMouseDragged]
    assert len(drags) == 3 and posted[-1] == (Quartz.kCGEventLeftMouseUp, True)


# ---------------------------------------------------------------- L4 controls by name, raw pixels only near them


ELS = [
    {"id": "e1", "kind": "click", "role": "AXButton", "label": "Send", "cx": 900.0, "cy": 700.0, "w": 60, "h": 24},
    {"id": "e2", "kind": "fill", "role": "AXTextField", "label": "Search mail", "cx": 300.0, "cy": 40.0, "w": 200, "h": 22},
    {"id": "r1", "kind": "click", "role": "AXRow", "label": "Anna Lunch on Friday", "cx": 300.0, "cy": 120.0, "w": 400, "h": 30},
    {"id": "r2", "kind": "click", "role": "AXRow", "label": "Ben Invoice March", "cx": 300.0, "cy": 150.0, "w": 400, "h": 30},
    {"id": "r3", "kind": "click", "role": "AXRow", "label": "Cara Slides", "cx": 300.0, "cy": 180.0, "w": 400, "h": 30},
    {"id": "e3", "kind": "click", "role": "AXButton", "label": "Send Later", "cx": 980.0, "cy": 700.0, "w": 80, "h": 24},
]


@pytest.mark.parametrize("name,want", [
    ("Send button", "e1"), ("send", "e1"), ("send later", "e3"), ("search field", "e2"), ("the search box", "e2"),
    ("second row", "r2"), ("last row", "r3"), ("zweite Zeile", "r2"), ("Ben's invoice", "r2"), ("invoice", "r2"),
])
def test_targets_resolve_by_words_roles_and_ordinals(name, want):
    assert match_target(name, ELS)["id"] == want


def test_an_unknown_target_resolves_to_nothing():
    assert match_target("archive button", ELS) is None
    assert match_target("fifth row", ELS) is None


class ElHands(FakeHands):
    def __init__(self, els=ELS, late: int = 0):  # noqa: ANN001
        super().__init__(front="Mail")
        self.els, self.late, self.reads = els, late, 0

    def elements(self):  # noqa: ANN201
        self.reads += 1
        return [] if self.reads <= self.late else self.els

    def element_center(self, eid):  # noqa: ANN001, ANN201
        e = next(e for e in self.els if e["id"] == eid)
        return e["cx"], e["cy"]


def test_click_by_target_presses_the_element_and_reports_the_frame_size():
    h = ElHands()
    tb = ToolBox(h, Geometry(0, 0, 1280, 800, 1024, 640))
    out = tb.run("click", {"target": "second row", "label": "open Ben's mail"})
    assert out["ok"] and out["clicked"] == "r2" and out["frame"] == [1024, 640]
    assert ("click_element", "r2") in h.calls


def test_a_target_not_drawn_yet_is_read_again_for_up_to_a_second():
    h = ElHands(late=2)
    tb = ToolBox(h, Geometry(0, 0, 1280, 800, 1024, 640))
    assert tb.run("click", {"target": "Send Later", "label": "x"})["clicked"] == "e3"
    assert h.reads == 3
    h2 = ElHands(late=99)
    tb2 = ToolBox(h2, Geometry(0, 0, 1280, 800, 1024, 640))
    tb2.target_wait_s = 0.3
    out = tb2.run("click", {"target": "Send Later", "label": "x"})
    assert out["ok"] is False and "no control matches" in out["error"]


def test_raw_pixels_must_sit_near_a_control_unless_free_or_a_canvas():
    g = Geometry(0, 0, 1280, 800, 1280, 800)  # 1 px = 1 pt
    h = ElHands()
    tb = ToolBox(h, g)
    far = tb.run("click", {"x": 640, "y": 450, "label": "somewhere"})
    assert far["ok"] is False and "no control at that point" in far["error"] and "Send" in far["error"]
    assert tb.run("click", {"x": 935, "y": 705, "label": "Send"})["ok"]  # 5 pt right of the Send button's edge
    assert tb.run("click", {"x": 640, "y": 450, "label": "canvas", "free_point": True})["ok"]
    canvas = ToolBox(ElHands(els=ELS[:2]), g)  # a window that exposes almost nothing: a canvas or a game
    assert canvas.run("click", {"x": 640, "y": 450, "label": "cell"})["ok"]


def test_drag_and_scroll_accept_targets():
    h = ElHands()
    tb = ToolBox(h, Geometry(0, 0, 1280, 800, 1280, 800))
    out = tb.run("drag", {"from_target": "first row", "to_x": 50, "to_y": 600, "label": "move Anna's mail"})
    assert out["ok"] and ("drag", 300, 120, 50, 600) in h.calls
    assert tb.run("scroll", {"direction": "down", "target": "third row"})["ok"]


def test_the_prompt_teaches_targets_and_the_frame_size():
    from spacedive.live.tools import DECLARATIONS, SYSTEM_PROMPT

    by = {d["name"]: d for d in DECLARATIONS}
    assert "target" in by["click"]["parameters"]["properties"]
    assert {"from_target", "to_target"} <= set(by["drag"]["parameters"]["properties"])
    assert "target" in by["scroll"]["parameters"]["properties"]
    assert "target" in SYSTEM_PROMPT and "frame size" in SYSTEM_PROMPT and "free_point" in SYSTEM_PROMPT


# ---------------------------------------------------------------- safety in Live: pause, broker answers, Return


def test_pause_everything_refuses_live_tools(monkeypatch, tmp_path):
    from spacedive import safety

    f = tmp_path / "safety.json"
    f.write_text(json.dumps({"paused": True}))
    monkeypatch.setenv("SPACEDIVE_SAFETY_FILE", str(f))
    h = FakeHands()
    tb = ToolBox(h, follow_pause=True)
    try:
        out = tb.run("key", {"combo": "cmd+z"})
        assert out["ok"] is False and out["paused"] is True and not h.calls
        f.write_text(json.dumps({"paused": False}))
        assert tb.run("key", {"combo": "cmd+z"})["ok"]
    finally:
        safety._PAUSED[0] = False


def test_scroll_and_read_scripts_obey_a_no(monkeypatch):
    from spacedive import safety

    monkeypatch.setattr(safety, "blocked", lambda kind, app: ("read_only", "Calendar is read-only."))
    monkeypatch.setattr(safety, "say", lambda line: True)
    h = FakeHands()
    tb = ToolBox(h)
    assert tb.run("scroll", {"direction": "down"}).get("declined")
    assert tb.run("run_script", {"app": "Calendar", "label": "Read",
                                 "script": 'tell application "Calendar" to get name of every calendar'}).get("declined")
    assert h.calls == []


@pytest.mark.parametrize("combo,app,focused,asks", [
    ("enter", "Terminal", {}, True),
    ("enter", "Safari", {"role": "AXButton", "label": "Place order"}, True),
    ("space", "Safari", {"role": "AXButton", "label": "Delete account"}, True),
    ("space", "Safari", {"role": "AXButton", "label": "Play"}, False),
    ("enter", "Safari", {"role": "AXTextField", "label": "Search or enter website name"}, False),
    ("enter", "Safari", {"role": "AXTextField", "label": "Email"}, True),
    ("enter", "Notes", {"role": "AXTextArea", "label": "Note body"}, True),
    ("enter", "Numbers", {"role": "AXCell", "label": "B2"}, False),
    ("enter", "Slack", {}, True),
])
def test_return_and_space_ask_where_they_send_run_or_submit(combo, app, focused, asks):
    label, always = key_gate(combo, app, focused)
    assert (always or "(send)" in label) is asks


def test_mail_send_shortcut_is_labelled_send():
    assert "(send)" in key_label("cmd+shift+d", "Mail")
    assert "(send)" not in key_label("cmd+shift+d", "Finder")


def test_typing_names_the_field_and_asks_for_secrets_and_line_breaks():
    asked = _risky(False)

    class H(FakeHands):
        def focused(self):  # noqa: ANN201
            return {"role": "AXTextField", "label": "Card number"}

    h = H(front="Safari")
    tb = ToolBox(h)
    assert tb.run("type_text", {"text": "4111"}).get("declined")
    assert "Card number" in asked[-1]
    h2 = FakeHands(front="TextEdit")
    tb2 = ToolBox(h2)
    assert tb2.run("type_text", {"text": "hello\nworld"}).get("declined")
    assert "Return" in asked[-1]
    assert tb2.run("type_text", {"text": "hello world"})["ok"]  # one plain line: no question
    assert h.calls == [] and h2.calls == [("type", "hello world")]
