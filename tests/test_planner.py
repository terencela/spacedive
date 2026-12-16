"""Multi-step plans (spacedive/brain/planner.py + the agent) and guide mode (spacedive/modes/guide.py). Fakes only: no model,
no screen, no mouse, no audio."""
from __future__ import annotations

import threading
import time
from unittest.mock import Mock

import pytest

from spacedive.act import agent as loop
from spacedive.brain import planner
from spacedive.see.desktop import fingerprint


def form_screen(title="New Message", extra=None, to_value=""):
    acts = [
        {"id": "f1", "kind": "fill", "label": "To:", "role": "AXTextField", "node": 1, "value": to_value,
         "rect": {"x": 10, "y": 10, "w": 200, "h": 20}},
        {"id": "f2", "kind": "fill", "label": "Subject:", "role": "AXTextField", "node": 2, "value": "",
         "rect": {"x": 10, "y": 40, "w": 200, "h": 20}},
        {"id": "c3", "kind": "click", "label": "Send", "role": "AXButton", "node": 3, "rect": {"x": 300, "y": 10, "w": 40, "h": 20}},
        {"id": "c4", "kind": "click", "label": "Settings", "role": "AXButton", "node": 4, "rect": {"x": 300, "y": 40, "w": 60, "h": 20}},
        *(extra or []),
        {"id": "wait", "kind": "wait", "label": "Wait"},
        {"id": "key:enter", "kind": "key", "label": "press enter", "key": "enter"},
        {"id": "key:tab", "kind": "key", "label": "press tab", "key": "tab"},
        {"id": "app:Notes", "kind": "open_app", "label": "Notes", "app": "Notes"},
    ]
    st = {"app": "Mail", "pid": 7, "title": title, "text": "", "actions": acts, "marker": [7, title, to_value],
          "page_key": [7, title, []], "guards": {}}
    st["fingerprint"] = fingerprint(st)
    return st


# ---------------------------------------------------------------- planner: table and parsing


def test_table_numbers_elements_like_jev_and_lists_keys_and_apps():
    lines, index = planner.table(form_screen())
    assert lines[0].startswith('#1 AXTextField "To:"') and "(type)" in lines[0]
    assert any(line.startswith('#3 AXButton "Send"') and "(press)" in line for line in lines)
    assert "keys: enter, tab" in lines and "apps: Notes" in lines
    assert index["#3"]["CLICK"]["id"] == "c3" and index["key:enter"]["PRESS_KEY"]["id"] == "key:enter"


def test_parse_reads_the_lines_and_stops_at_the_first_bad_one():
    _, index = planner.table(form_screen())
    steps = planner.parse('type #1 "anna@example.com"\ntype #2 "Hi"\npress #3\npress #99\nkey enter', index)
    assert [(s["op"], s["action"]["id"], s["text"]) for s in steps] == [
        ("TYPE_TEXT", "f1", "anna@example.com"), ("TYPE_TEXT", "f2", "Hi"), ("CLICK", "c3", None)]
    assert planner.parse("1. key tab\n2. open Notes\n3. done", index)[-1] == {"op": "DONE"}
    assert planner.parse("Sure! Here is the plan:\npress #3", index) == []  # prose first: no plan (fail closed)
    assert planner.parse('type #3 "x"', index) == []  # a button is not a field


def test_estimate_steps_marks_form_goals_as_long():
    assert planner.estimate_steps("Check out: name Lea Meier, email lea@x.ch, ZIP 8004, city Zürich, express shipping") >= 5
    assert planner.estimate_steps("Save the settings") < 5


def test_plan_call_goes_to_the_plan_purpose_with_the_table():
    seen = {}

    def chat(system, user, **kw):
        seen.update(kw, user=user)
        return 'press #4\npress #3', {"cost": 0.0001}, "google/gemini-3.5-flash"

    out = planner.plan("open settings", form_screen(), [], chat=chat)
    assert seen["purpose"] == "plan" and seen["model"] == planner.MODEL and '#4 AXButton "Settings"' in seen["user"]
    assert [s["action"]["id"] for s in out["steps"]] == ["c4", "c3"] and out["usage"] == {"cost": 0.0001}


def test_plan_errors_mean_no_plan():
    out = planner.plan("x", form_screen(), [], chat=Mock(side_effect=RuntimeError("down")))
    assert out["steps"] == [] and "down" in out["error"]


# ---------------------------------------------------------------- agent: runs the plan, checks each step


@pytest.fixture
def agent(monkeypatch):
    a = loop.Agent.__new__(loop.Agent)
    a.screenshots = False
    a.pending_text = None
    a.on_step = None
    a.text_model = True
    a.stale_streak = 0
    a.blocked_grace = 0
    a.last_decision = None
    a.failures = ("", 0)
    a.record_dir = None
    a.cancel = threading.Event()
    a.drag_tried = True
    a.vision_tries = 0
    a.vision_seen = set()
    a.locate = None
    screens = [form_screen()]
    a.desktop = Mock(fresh=Mock(return_value=True))
    a.desktop.observe = Mock(side_effect=lambda **k: screens[-1])
    a.screens = screens
    a.state = {"screen": screens[0], "decision": None, "goal": 'Write to anna@example.com, subject "Hi", then send it',
               "history": [], "decisions": [], "status": "ready", "started_at": time.perf_counter(), "record": False,
               "text_calls": []}
    monkeypatch.setattr(planner, "available", lambda: True)
    monkeypatch.setenv("SPACEDIVE_PLAN", "always")
    return a


def tick(a):
    a.command("predict")
    return a.command("act", {"fingerprint": a.state["screen"]["fingerprint"]})


def fake_plan(lines):
    def make(goal, screen, history, **kw):
        _, index = planner.table(screen)
        return {"steps": planner.parse(lines, index), "model": "fake", "usage": {"cost": 0.0002}, "latency_ms": 3, "raw": lines,
                "error": None}
    return make


def test_long_task_is_planned_first_and_steps_run_without_jev(agent, monkeypatch):
    monkeypatch.setattr(planner, "plan", fake_plan('type #1 "anna@example.com"\ntype #2 "Hi"\npress #3'))
    jev = Mock(side_effect=AssertionError("no Spacedive call while the plan holds"))
    monkeypatch.setattr(loop, "choose", jev)
    for _ in range(3):
        tick(agent)
    sent = [(c.args[0]["id"], c.kwargs.get("text")) for c in agent.desktop.act.call_args_list]
    assert sent == [("f1", "anna@example.com"), ("f2", "Hi"), ("c3", None)]
    assert [d["model"] for d in agent.state["decisions"]] == ["plan"] * 3
    assert agent.state["text_calls"][0]["model"] == "plan:fake" and agent.plan_calls == 1


def test_each_planned_step_goes_through_the_broker(agent, monkeypatch):
    from spacedive import broker

    monkeypatch.setattr(planner, "plan", fake_plan("press #3"))
    asked = []
    broker.use(Mock(check=lambda kind, label, **kw: asked.append(label) or False))
    tick(agent)
    assert asked == ["Send"] and agent.state["status"] == "blocked" and not agent.desktop.act.called


def test_another_window_drops_the_plan_and_jev_goes_on(agent, monkeypatch):
    monkeypatch.setattr(planner, "plan", fake_plan('type #1 "anna@example.com"\npress #3'))
    tick(agent)
    agent.screens.append(form_screen(title="Other window"))
    agent.state["screen"] = agent.screens[-1]
    monkeypatch.setattr(loop, "choose", lambda *a, **k: {"choice": "c4", "operation": "CLICK", "target": "4", "confidence": 0.9,
                                                         "probabilities": {"c4": 0.9}, "latency_ms": 5, "usage": {},
                                                         "selected_text": None, "batch": []})
    tick(agent)
    assert agent.desktop.act.call_args.args[0]["id"] == "c4"
    assert agent.state["plan_stops"] == ["another window"]


def test_a_missing_element_drops_the_plan(agent, monkeypatch):
    monkeypatch.setattr(planner, "plan", fake_plan('press #4\npress #3'))
    tick(agent)
    gone = form_screen()
    gone["actions"] = [a for a in gone["actions"] if a["id"] != "c3"]
    gone["fingerprint"] = fingerprint(gone)
    agent.screens.append(gone)
    agent.state["screen"] = gone
    monkeypatch.setattr(loop, "choose", lambda *a, **k: {"choice": "DONE", "operation": "DONE", "target": None, "confidence": 0.9,
                                                         "probabilities": {"DONE": 0.9}, "latency_ms": 5, "usage": {},
                                                         "selected_text": None, "batch": []})
    tick(agent)
    # The planned press changed nothing on this fake screen, so the first DONE looks again (spacedive/act/effect.py).
    assert agent.state["status"] == "ready"
    tick(agent)
    assert agent.state["plan_stops"] == ["element gone"] and agent.state["status"] == "done"


def test_a_password_field_only_gets_text_from_the_goal(agent, monkeypatch):
    pw = {"id": "f9", "kind": "fill", "label": "Password", "role": "AXTextField", "subrole": "SecureTextField", "node": 9, "value": "",
          "rect": {"x": 0, "y": 90, "w": 100, "h": 20}}
    s = form_screen(extra=[pw])
    agent.screens[:] = [s]
    agent.state["screen"] = s
    monkeypatch.setattr(planner, "plan", fake_plan('type #5 "hunter2"'))
    assert agent._make_plan(s, "test") is None
    assert agent.state["plan_stops"] == ["a password only comes from what the user said"]


def test_unsure_jev_asks_the_planner_once_per_screen(agent, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_PLAN", "auto")
    agent.state["goal"] = "send it"
    calls = []

    def make(goal, screen, history, **kw):
        calls.append(kw.get("reason"))
        return fake_plan("press #3")(goal, screen, history)

    monkeypatch.setattr(planner, "plan", make)
    monkeypatch.setattr(loop, "choose", lambda *a, **k: {"choice": "c4", "operation": "CLICK", "target": "4", "confidence": 0.3,
                                                         "probabilities": {"c4": 0.3}, "latency_ms": 5, "usage": {},
                                                         "selected_text": None, "batch": []})
    tick(agent)
    assert calls == ["the next step is unsure"] and agent.desktop.act.call_args.args[0]["id"] == "c3"
    assert any(d.get("replaced_by_plan") for d in agent.state["decisions"])
    assert agent._plan_unsure({"operation": "CLICK", "choice": "c4", "confidence": 0.3, "probabilities": {"c4": 0.3}},
                              agent.state["screen"]) is (agent.state["screen"]["fingerprint"] not in agent.plan_seen)
    assert not agent._plan_unsure({"operation": "DONE", "choice": "DONE", "confidence": 0.1, "probabilities": {}}, form_screen("x"))


def test_plan_off_never_calls_the_planner(agent, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_PLAN", "off")
    monkeypatch.setattr(planner, "plan", Mock(side_effect=AssertionError("planner called")))
    monkeypatch.setattr(loop, "choose", lambda *a, **k: {"choice": "c4", "operation": "CLICK", "target": "4", "confidence": 0.1,
                                                         "probabilities": {"c4": 0.1}, "latency_ms": 5, "usage": {},
                                                         "selected_text": None, "batch": []})
    tick(agent)
    assert agent.desktop.act.call_args.args[0]["id"] == "c4"
