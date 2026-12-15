"""Corrections while it works: speech during a running task changes that task. Fakes only: no screen, no API."""

import threading
import time
from unittest.mock import Mock

import pytest

from spacedive import amend
from spacedive.act import agent as loop
from spacedive.brain import policy
from spacedive.see.desktop import fingerprint


@pytest.fixture(autouse=True)
def _clean():
    amend.reset()
    yield
    amend.reset()


def compose(to="", subject=""):
    acts = [
        {"id": "e1", "kind": "fill", "label": "To", "role": "textfield", "value": to, "node": 10, "rect": {"x": 0, "y": 0, "w": 300, "h": 20}},
        {"id": "e2", "kind": "fill", "label": "Subject", "role": "textfield", "value": subject, "node": 11, "rect": {"x": 0, "y": 30, "w": 300, "h": 20}},
        {"id": "e3", "kind": "fill", "label": "Message body", "role": "textarea", "value": "", "node": 12, "rect": {"x": 0, "y": 60, "w": 300, "h": 200}},
        {"id": "wait", "kind": "wait", "label": "Wait"},
    ]
    st = {"app": "Mail", "pid": 3, "title": "New Message", "text": "", "actions": acts, "marker": [3, "New Message", [to, subject]],
          "page_key": [3, "New Message", []], "guards": {}, "view": {"x": 0, "y": 0, "w": 1000, "h": 700}}
    st["fingerprint"] = fingerprint(st)
    return st


def make_agent(goal, screens):
    a = loop.Agent.__new__(loop.Agent)
    a.screenshots = False
    a.pending_text = None
    a.on_step = None
    a.text_model = False
    a.stale_streak = 0
    a.blocked_grace = 0
    a.last_decision = None
    a.failures = ("", 0)
    a.record_dir = None
    a.cancel = threading.Event()
    a.vision_tries = 0
    a.vision_seen = set()
    a.locate = Mock()
    a.drag_tried = False
    a.desktop = Mock(fresh=Mock(return_value=True), observe=Mock(side_effect=list(screens[1:])))
    a.state = {"screen": screens[0], "decision": None, "goal": goal, "history": [], "decisions": [], "status": "ready",
               "started_at": time.perf_counter(), "record": False, "text_calls": [], "elapsed_ms": 0}
    assert amend.attach(a)
    return a


def decision(choice, operation, text=None, target="1"):
    return {"choice": choice, "operation": operation, "target": target, "confidence": 1.0, "probabilities": {choice: 1.0},
            "latency_ms": 5, "usage": {}, "selected_text": text, "batch": [], "drag": None}


def test_running_task_takes_corrections_into_its_goal(monkeypatch):
    """"draft a new email" → (working) → "write it to Andrew" → the next decision sees it and fills To: Andrew."""
    goals = []

    def fake_choose(screen, goal, history, text_model=None):
        goals.append(goal)
        cands = policy.text_candidates(goal)
        if "Andrew" in goal and not screen["actions"][0]["value"]:
            assert "Andrew" in cands.values()  # the recipient is a span of the goal: selected, never generated
            return decision("e1", "TYPE_TEXT", text="Andrew")
        if "Skydive" in goal and not screen["actions"][1]["value"]:
            assert "Skydive" in cands.values()
            return decision("e2", "TYPE_TEXT", text="Skydive", target="2")
        return decision("DONE", "DONE", target=None)

    monkeypatch.setattr(loop, "choose", fake_choose)
    a = make_agent("draft a new email", [compose(), compose("Andrew"), compose("Andrew", "Skydive")])
    assert amend.running() is a
    assert amend.intercept("write it to Andrew") == "amended"
    a.command("tick")
    assert a.desktop.act.call_args[1]["text"] == "Andrew" and a.desktop.act.call_args[0][0]["label"] == "To"
    assert amend.intercept("make the subject Skydive") == "amended"
    a.command("tick")
    assert a.desktop.act.call_args[1]["text"] == "Skydive"
    a.command("tick")
    assert a.state["status"] == "done"
    assert a.state["amendments"] == ["write it to Andrew", "make the subject Skydive"]
    assert a.state["base_goal"] == "draft a new email"
    assert goals[0].startswith("draft a new email\nChanges the user said") and goals[1].endswith("- make the subject Skydive")


def test_a_cached_decision_is_dropped_when_the_goal_changes(monkeypatch):
    model = Mock(return_value=decision("DONE", "DONE", target=None))
    monkeypatch.setattr(loop, "choose", model)
    screen = compose()
    a = make_agent("draft a new email", [screen])
    a.last_decision = {"fingerprint": screen["fingerprint"], "history_len": 0, "decision": decision("DONE", "DONE", target=None)}
    amend.offer("write it to Andrew")
    a.command("predict")
    assert model.called and "write it to Andrew" in model.call_args[0][1]


def test_done_waits_for_a_correction_that_just_arrived(monkeypatch):
    monkeypatch.setattr(loop, "choose", Mock(return_value=decision("DONE", "DONE", target=None)))
    screen = compose()
    a = make_agent("draft a new email", [screen, screen])
    a.command("predict")
    amend.offer("write it to Andrew")  # spoken while the DONE decision was on its way
    a.command("act", {"fingerprint": screen["fingerprint"]})
    assert a.state["status"] == "ready"
    a.command("predict")
    assert "write it to Andrew" in a.state["goal"]


def test_stop_and_same_sentence_and_no_task():
    assert amend.intercept("write it to Andrew") is None  # nothing running: a normal new command
    a = make_agent("draft a new email", [compose()])
    stop = Mock()
    assert amend.intercept("Draft a new email.") == "same"  # a late final of the running sentence
    assert amend.same_task("draft a new email")
    for said in ("stop", "Stopp!", "ok stop it", "abbrechen", "hör auf", "cancel that", "never mind"):
        assert amend.intercept(said, stop=stop) == "stopped"
    assert stop.call_count == 7
    assert not amend.is_stop("stop the timer at five") and not amend.is_stop("write it to Stoppani")
    a.state["status"] = "done"
    assert amend.running() is None and amend.intercept("write it to Andrew") is None


def test_background_jobs_do_not_take_corrections():
    a = loop.Agent.__new__(loop.Agent)
    a.state = {"goal": "x", "status": "ready"}
    attached = []
    t = threading.Thread(target=lambda: attached.append(amend.attach(a)), name="job-abc")
    t.start(); t.join()
    assert attached == [False] and amend.running() is None


def test_follow_up_right_after_a_task_carries_the_previous_goal(monkeypatch):
    a = make_agent("draft a new email", [compose()])
    amend.offer("make the subject Skydive")
    amend.apply(a)
    amend.detach(a)
    assert amend.running() is None
    assert amend.followup("open safari") is None  # not a follow-up sentence
    assert amend.followup("write it to Andrew") == "draft a new email. make the subject Skydive. Then: write it to Andrew"
    assert amend.followup("write it to Andrew") is None  # used once
    b = make_agent("draft a new email", [compose()])
    amend.detach(b)
    monkeypatch.setenv("AUTODO_AMEND_GRACE_S", "5")
    assert amend.followup("schreib es an Anna", now=time.monotonic() + 30) is None  # too late
    assert amend.followup("schreib es an Anna") is not None


def test_off_switch(monkeypatch):
    monkeypatch.setenv("AUTODO_AMEND", "off")
    a = loop.Agent.__new__(loop.Agent)
    a.state = {"goal": "x", "status": "ready"}
    assert not amend.attach(a) and amend.intercept("write it to Andrew") is None


def test_agent_close_detaches():
    a = make_agent("draft a new email", [compose()])
    a.close()
    assert amend.running() is None
