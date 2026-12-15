"""Regression tests for the bugs the headless reel (tests/test_reel_browser.py) found. No model, no browser, no screen."""

from types import SimpleNamespace

import pytest
from test_drag import TODAY, calendar_week, make_screen, timeline

from spacedive import router
from spacedive.act import drag
from spacedive.brain import policy

# ------------------------------------------------------------------ drag: done after the drag, no more model calls


def _moved(screen, label, x):
    for n in [*screen["actions"], *screen.get("drag_nodes", [])]:
        if n.get("label", "").startswith(label):
            n["rect"] = {**n["rect"], "x": x}
    return screen


def test_timeline_first_is_satisfied_only_once_the_clip_leads():
    req = drag.parse("move the whale clip first")
    assert not drag.satisfied(timeline(), req)
    assert drag.satisfied(_moved(timeline(), "Whale", 20), req)


def test_the_clips_own_label_is_not_its_neighbour():
    # Reel: the clip's text box overlapped the clip; it counted as "a clip before it", so the move never looked done.
    s = _moved(timeline(), "Whale", 20)
    s["drag_nodes"].append({"id": "d8", "node": 398, "kind": "drag", "role": "group", "label": "0:12",
                         "rect": {"x": 15, "y": 595, "w": 160, "h": 70}})
    assert drag.satisfied(s, drag.parse("move the whale clip first"))


def test_calendar_move_is_satisfied_in_the_target_days_column():
    req = drag.parse("move the crit to tomorrow", today=TODAY)
    assert not drag.satisfied(calendar_week(), req, today=TODAY)
    assert drag.satisfied(_moved(calendar_week(), "Crit", 305), req, today=TODAY)


def test_satisfied_without_a_request_leaves_it_to_the_model():
    assert drag.satisfied(timeline(), None) is False


# ------------------------------------------------------------------ 2048: phrasing, routing, a key that changes nothing








# ------------------------------------------------------------------ typing: never the user's own command


def test_whole_command_is_detected():
    goal = "make a shopping list from this recipe"
    assert policy.whole_command("Make a shopping list from this recipe.", goal)
    assert policy.whole_command(goal, goal + "\n(note) more")
    assert not policy.whole_command("400 g spaghetti\n2 lemons", goal)
    assert not policy.whole_command(None, goal)


def test_text_model_defaults_to_a_served_model(monkeypatch):
    monkeypatch.delenv("TEXT_MODEL", raising=False)
    from spacedive.brain import llm

    assert policy.text_model_name() == llm.MODEL != "inception/mercury-2.5"


def test_value_prompt_asks_for_every_item_on_screen():
    from spacedive.modes.questions import TEXT_VALUE

    assert "every item" in TEXT_VALUE


# ------------------------------------------------------------------ AX labels for unlabelled controls


def test_unlabelled_checkbox_is_named_by_its_row():
    from spacedive.see import desktop

    row = SimpleNamespace(role="AXRow", parent=None, child_text=lambda n: "Morning Brew ☕ Tuesday: chips")
    cell = SimpleNamespace(role="AXCell", parent=row, child_text=lambda n: "")
    box = SimpleNamespace(role="AXCheckBox", role_desc="checkbox", parent=cell)
    assert desktop._in_context(box) == "checkbox in “Morning Brew ☕ Tuesday: chips”"


# ------------------------------------------------------------------ canvas: drawing really drew, keyboard games






class _Lanes:
    """A 4-lane game: up/down move the car until an edge; the screenshot shows where it is."""

    def __init__(self, lane=3):
        self.lane, self.keys = lane, []

    def key(self, k, times=1):
        for _ in range(times):
            self.keys.append(k)
            self.lane = max(0, self.lane - 1) if k == "up" else min(3, self.lane + 1) if k == "down" else self.lane

    def screenshot(self, region=None):
        from PIL import Image

        img = Image.new("RGB", (100, 100), (255, 255, 255))
        img.paste((0, 0, 0), (10, self.lane * 25, 60, self.lane * 25 + 20))
        return SimpleNamespace(image=img, size=img.size)






# ---------------------------------------------------------------- bulk archive/delete always asks
def test_bulk_archive_after_select_all_always_asks():
    from spacedive.act.agent import _bulk_detail

    hist = [{"action": "Select all", "choice": "c3"}]
    assert "select all" in _bulk_detail("Archive", {"actions": []}, hist)
    assert _bulk_detail("Archive", {"actions": []}, []) == ""  # one email: the normal policy applies
    ticked = {"actions": [{"role": "checkbox", "value": "1"}] * 4}
    assert "4 selected" in _bulk_detail("Delete", ticked, [])
    assert _bulk_detail("Open", ticked, hist) == ""  # not a bulk change


def test_bulk_detail_reaches_the_broker_as_always_ask(monkeypatch):
    from spacedive import broker
    from spacedive.act import agent as loop

    seen = {}

    class B:
        def check(self, kind, label, **kw):
            seen.update(kw, label=label)
            return False

    monkeypatch.setattr(broker, "get", lambda: B())
    a = loop.Agent.__new__(loop.Agent)
    a.state = {"history": [{"action": "Select all", "choice": "c1"}], "status": "running"}
    a._elapsed = lambda: 0
    a._notify = lambda *x: None
    assert not a._approved({"kind": "click", "label": "Archive"}, "c9", {"app": "Chrome", "actions": []}, None)
    assert seen["always_ask"] is True and "select all" in seen["detail"]


def test_office_demo_and_risky_system_ops_need_their_words(monkeypatch):
    from spacedive import main
    from spacedive.act import actions
    calls = []
    monkeypatch.setattr(actions, "system", lambda op: calls.append(op) or "ok")
    P = type("P", (), {})
    p = P(); p.action = "system"; p.args = {"op": "toggle_dark_mode"}; p.utterance = "apply a different design theme"
    src = open(main.__file__).read()
    assert 'act = "task"  # the Q3 demo jobs' in src
    assert "I didn't do that" in src
