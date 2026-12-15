"""Regression tests for the fixes found on the real screen (mouse gym, 15 Dec 2026). No screen, no network."""
from __future__ import annotations

import pytest

from spacedive.act import agent as agent_mod
from spacedive.act import pointer
from spacedive.brain import policy


def choice(ids, selected, p=0.9):
    ids = list(ids)
    rest = (1 - p) / (len(ids) - 1) if len(ids) > 1 else 0.0
    return {"choice": selected, "confidence": p, "probabilities": {i: (p if i == selected else rest) for i in ids}}


def page(**extra):
    """A web page: two real buttons, and plain text nodes only the pointer can reach."""
    s = {
        "app": "Safari", "title": "Gym", "text": "Open me quarterly-report.pdf", "fingerprint": "f1", "pid": 1,
        "actions": [
            {"id": "e1", "kind": "click", "node": 1, "role": "button", "label": "Go back",
             "rect": {"x": 10, "y": 10, "w": 20, "h": 20}},
            {"id": "e2", "kind": "click", "node": 2, "role": "button", "label": "Reload",
             "rect": {"x": 40, "y": 10, "w": 20, "h": 20}},
            {"id": "app:Mail", "kind": "open_app", "label": "Mail", "app": "Mail"},
            {"id": "app:Finder", "kind": "open_app", "label": "Finder", "app": "Finder"},
            {"id": "app:Preview", "kind": "open_app", "label": "Preview", "app": "Preview"},
            {"id": "key:enter", "kind": "key", "label": "press enter", "key": "enter"},
        ],
        "drag_nodes": [
            {"node": 10, "kind": "drag", "role": "group", "label": "Open me", "rect": {"x": 80, "y": 216, "w": 1420, "h": 336}},
            {"node": 11, "kind": "drag", "role": "statictext", "label": "Open me", "rect": {"x": 245, "y": 374, "w": 66, "h": 19}},
            {"node": 12, "kind": "drag", "role": "statictext", "label": "quarterly-report.pdf",
             "rect": {"x": 100, "y": 300, "w": 140, "h": 20}},
        ],
    }
    s.update(extra)
    return s


# ------------------------------------------------------------------ goal reading


@pytest.mark.parametrize("goal,ops", [
    ("double-click the Open me box", [pointer.DOUBLE, pointer.CLICK_AT]),
    ("right-click the report and choose Archive", [pointer.RIGHT, pointer.CLICK_AT]),
    ("in the File menu on the page, click Export", [pointer.HOVER, pointer.CLICK_AT]),
    ("select budget.xlsx and plan.pdf together", [pointer.ADD, pointer.CLICK_AT]),
    ("doppelklick auf die Datei", [pointer.DOUBLE, pointer.CLICK_AT]),
    ("click OK", [pointer.CLICK_AT]),
])
def test_wanted_offers_gestures_only_when_asked(goal, ops):
    assert pointer.wanted(goal) == ops


def test_double_click_offered_after_a_click_that_did_nothing():
    hist = [{"kind": "click", "action": "5", "screen_changed": True}, {"kind": "click", "action": "5", "screen_changed": True}]
    assert pointer.DOUBLE in pointer.wanted("change the pears quantity to 12", hist)
    assert pointer.DOUBLE in pointer.wanted("open it", [{"kind": "click", "action": "x", "screen_changed": False}])
    assert pointer.DOUBLE not in pointer.wanted("open it", [{"kind": "click", "action": "x", "screen_changed": True}])


def test_named_gesture_is_pending_until_done():
    assert pointer.pending("double-click the box", []) == pointer.DOUBLE
    assert pointer.pending("double-click the box", [{"operation": pointer.DOUBLE}]) is None
    assert pointer.pending("click the box", []) is None


@pytest.mark.parametrize("text,want", [
    ("open the palette with command K and go to Settings", ("k", ["command"])),
    ("press cmd+shift+p", ("p", ["command", "shift"])),
    ("⌘K", ("k", ["command"])),
    ("press control option escape", ("code:53", ["control", "option"])),
    ("hit command enter", ("code:36", ["command"])),
    ("drück Befehl Komma", None),
])
def test_parse_chord(text, want):
    assert pointer.parse_chord(text) == want


def test_chords_become_press_key_targets():
    c = pointer.chords("open the command palette with command K and go to Settings")
    assert list(c) == ["chord:command+k"]
    assert c["chord:command+k"]["kind"] == "key"
    assert pointer.chord_spec("chord:command+shift+p") == ("p", ["command", "shift"])


@pytest.mark.parametrize("goal,want", [
    ("select the word elephant", "elephant"),
    ("highlight the text quick brown fox", "quick brown fox"),
    ("select the word “river” on the page", "river"),
    ("select Germany as the country", None),
    ("select budget.xlsx and plan.pdf together", None),
])
def test_select_target(goal, want):
    assert pointer.select_target(goal) == want


def test_slider_value_and_point():
    assert pointer.slider_value("set the volume slider to 70") == 70.0
    assert pointer.slider_value("set the volume to 70") is None  # no slider named: system volume route
    x, y = pointer.slider_point({"x": 100, "y": 50, "w": 400, "h": 20}, 0, 100, 70)
    assert abs(x - (100 + 10 + 0.7 * 380)) < 1e-6 and y == 60
    assert pointer.slider_point({"x": 0, "y": 0, "w": 100, "h": 10}, 0, 10, 99)[0] == 95  # clamped to the end


# ------------------------------------------------------------------ real events (recorded)


def test_gestures_post_the_right_events(monkeypatch):
    marks = []
    monkeypatch.setattr(pointer, "_mark", lambda x, y: marks.append((x, y)))
    s = pointer.RecordingSink()
    pointer.gesture(pointer.DOUBLE, 5, 6, sink=s, sleep=lambda _: None)
    assert [e for e in s.events if e[0] != "move"] == [("down", 5, 6, "left", 1), ("up", 5, 6, "left", 1),
                                                        ("down", 5, 6, "left", 2), ("up", 5, 6, "left", 2)]
    s = pointer.RecordingSink()
    pointer.gesture(pointer.RIGHT, 5, 6, sink=s, sleep=lambda _: None)
    assert [e[3] for e in s.events if e[0] != "move"] == ["right", "right"]
    s = pointer.RecordingSink()
    pointer.gesture(pointer.HOVER, 5, 6, sink=s, sleep=lambda _: None)
    assert {e[0] for e in s.events} == {"move"}
    s = pointer.RecordingSink()
    pointer.gesture(pointer.ADD, 5, 6, sink=s, sleep=lambda _: None)
    assert all(e[-1] == "cmd" for e in s.events if e[0] != "move")
    assert marks and all(m[1] == 6 for m in marks)  # every pointer move is marked as Spacedive's own (no takeover)


# ------------------------------------------------------------------ agent shaping


def test_unnamed_apps_are_not_offered_while_a_window_is_in_front():
    s = agent_mod.shape_actions(page(), "turn on email notifications")
    assert [a["app"] for a in s["actions"] if a["kind"] == "open_app"] == ["Mail"]  # "email" names Mail
    s = agent_mod.shape_actions(page(), "select budget.xlsx and plan.pdf together")
    assert not [a for a in s["actions"] if a["kind"] == "open_app"]
    s = agent_mod.shape_actions(page(), "rotate the image in Preview")
    assert [a["app"] for a in s["actions"] if a["kind"] == "open_app"] == ["Preview"]


def test_no_window_keeps_every_app():
    s = page(actions=[a for a in page()["actions"] if a["kind"] not in ("click",)])
    s = agent_mod.shape_actions(s, "turn on notifications")
    assert len([a for a in s["actions"] if a["kind"] == "open_app"]) == 3


def test_named_chord_is_offered_as_a_key():
    s = agent_mod.shape_actions(page(), "open the command palette with command K and go to Settings")
    assert any(a["id"] == "key:chord:command+k" for a in s["actions"])


def test_innermost_picks_the_element_not_the_page_group():
    s = page()
    t = agent_mod.innermost(s["drag_nodes"][0], s)
    assert t["node"] == 11


def test_same_action_three_times_blocks_even_if_the_screen_changes():
    a = agent_mod.Agent.__new__(agent_mod.Agent)
    a.state = {"status": "ready", "history": [
        {"action": "Focus smart search field", "kind": "click", "text": None, "operation": "CLICK", "screen_changed": True}] * 3}
    a._update_status()
    assert a.state["status"] == "blocked"
    a.state = {"status": "ready", "history": [
        {"action": "Scroll down", "kind": "scroll", "text": None, "operation": "SCROLL_DOWN", "screen_changed": True}] * 3}
    a._update_status()
    assert a.state["status"] == "ready"


# ------------------------------------------------------------------ policy: pointer operations


def test_policy_offers_pointer_ops_and_returns_the_target(monkeypatch):
    seen = {}

    def post(url, key, body, headers=None):
        seen["body"] = body
        q = body["questions"]
        crit = q["pointer_target"]["criteria"]
        idx = next(i for i, c in crit.items() if "quarterly" in c["element"])
        return {"answers": {"operation": choice(q["operation"]["criteria"], "RIGHT_CLICK"), "pointer_target": choice(crit, idx)}}

    monkeypatch.setattr(policy, "post_json", post)
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    d = policy.choose(page(), "right-click the quarterly report and choose Archive", [], text_model=False, vision=False, batch=False)
    assert d["operation"] == "RIGHT_CLICK" and d["pointer"]["op"] == "RIGHT_CLICK"
    assert d["pointer"]["target"]["label"] == "quarterly-report.pdf"
    ops = seen["body"]["questions"]["operation"]["criteria"]
    assert "RIGHT_CLICK" in ops and "CLICK_AT" in ops and "DOUBLE_CLICK" not in ops and "DRAG" not in ops


def test_policy_plain_click_has_no_pointer_spec(monkeypatch):
    def post(url, key, body, headers=None):
        q = body["questions"]
        return {"answers": {"operation": choice(q["operation"]["criteria"], "CLICK"),
                            "click_target": choice(q["click_target"]["criteria"], "1")}}

    monkeypatch.setattr(policy, "post_json", post)
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    d = policy.choose(page(), "go back", [], text_model=False, vision=False, batch=False)
    assert d["operation"] == "CLICK" and d["pointer"] is None and d["choice"] == "e1"


# ------------------------------------------------------------------ main: chords and compound tasks


def test_compound_screen_task_is_not_split(monkeypatch):
    from spacedive import main
    from spacedive.brain.brain import Plan

    seen = []

    class FakeBrain:
        def evaluate(self, utterance):
            return Plan(utterance, "task", 0.9, {"compound": True})

    monkeypatch.setattr(main, "execute", lambda plan, dry, speaker, **k: seen.append(plan.utterance) or "Done.")
    monkeypatch.setattr(main, "deliver", lambda *a, **k: None)
    monkeypatch.setattr(main.fast, "on_final", lambda *a, **k: None)
    main.handle(FakeBrain(), None, "delete the draft and confirm", dry=True)
    assert seen == ["delete the draft and confirm"]


# ------------------------------------------------------------------ router: knows what is in front


def test_router_prompt_carries_the_front_app(monkeypatch):
    from spacedive import router
    from spacedive.act import actions

    monkeypatch.setattr(actions, "frontmost_app", lambda: "Safari")
    monkeypatch.setattr(actions, "frontmost_pid", lambda: 0)
    ctx = router.front_context()
    assert ctx.startswith("The app in front is Safari")
    text = router.SYSTEM.format(menu="- desktop: x", names="desktop", front=ctx + "\n")
    assert "The app in front is Safari" in text and "also when a browser is in front" in text


def test_browser_toolbar_hidden_for_page_goals():
    s = page()
    for a in s["actions"][:1]:
        a["web"] = True  # "Go back" stands in for a page control here; "Reload" is the toolbar
    s["drag_nodes"][2]["web"] = True
    s["menu"] = [{"id": "m1", "title": "File › Export as PDF…"}]
    out = agent_mod.shape_actions(s, "right-click the quarterly report and choose Archive")
    assert out["menu"] == []
    labels = [a["label"] for a in out["actions"] if a["kind"] == "click"]
    assert labels == ["Go back"] and [a["label"] for a in out["drag_nodes"]] == ["quarterly-report.pdf"]
    out = agent_mod.shape_actions(page(actions=[{**page()["actions"][0], "web": True}, page()["actions"][1]]), "reload the page")
    assert [a["label"] for a in out["actions"] if a["kind"] == "click"] == ["Go back", "Reload"]


def test_window_buttons_only_for_window_goals():
    btn = {"id": "e9", "kind": "click", "node": 9, "role": "button", "subrole": "CloseButton", "label": "close button",
           "rect": {"x": 1, "y": 1, "w": 10, "h": 10}}
    s = page()
    s["actions"].append(dict(btn))
    out = agent_mod.shape_actions(s, "rotate the image 90 degrees with Edit, Transform, Rotate")
    assert not any(a.get("subrole") == "CloseButton" for a in out["actions"])
    s2 = page()
    s2["actions"].append(dict(btn))
    out = agent_mod.shape_actions(s2, "close this window")
    assert any(a.get("subrole") == "CloseButton" for a in out["actions"])


def test_page_with_only_plain_elements_still_hides_the_toolbar():
    s = page()
    s["drag_nodes"][1]["web"] = True  # the page has no buttons, only text the pointer can click
    out = agent_mod.shape_actions(s, "rotate the image 90 degrees with Edit, Transform, Rotate")
    assert not [a for a in out["actions"] if a["kind"] == "click"]
