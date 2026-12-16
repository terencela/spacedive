"""The desktop agent asks the model again when its answer could not be read (nothing ran yet), at most twice, then
stops with a plain reason; two steps taking turns without changing anything stop the task (spacedive/act/agent.py)."""
from __future__ import annotations

import json
import threading

import pytest

from spacedive import local
from spacedive.act import agent as agent_mod

DONE = {"choice": "DONE", "operation": "DONE"}


def _agent():
    a = agent_mod.Agent.__new__(agent_mod.Agent)
    a.cancel = threading.Event()
    a.state = {"goal": "do it", "history": [], "status": "ready"}
    a.text_model = None
    a.feedback = []
    a._decision_view = lambda screen: {**screen, "feedback": list(a.feedback)}
    return a


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    monkeypatch.setattr(agent_mod, "CHOICE_RETRY_WAIT_S", (0.0, 0.0))
    monkeypatch.setattr(local, "enabled", lambda: False, raising=False)


def _choose_seq(monkeypatch, seq):
    calls = []

    def fake(view, goal, history, **kw):
        calls.append(view)
        item = seq[len(calls) - 1]
        if isinstance(item, BaseException):
            raise item
        return item

    monkeypatch.setattr(agent_mod, "choose", fake)
    return calls


@pytest.mark.parametrize("err", [ValueError("Invalid TypeSafe response; no action executed."),
                                 json.JSONDecodeError("x", "doc", 0),
                                 RuntimeError("Local model server returned HTTP 500: XML syntax error on line 1"),
                                 local.LocalDecisionError("The local model gave no valid choice; stopped")])
def test_invalid_choice_retried_once_then_succeeds(monkeypatch, err):
    a = _agent()
    calls = _choose_seq(monkeypatch, [err, DONE])
    assert a._choose({"fingerprint": "f"}, {}) == DONE
    assert len(calls) == 2
    assert agent_mod.CHOICE_RETRY_NOTE in calls[1]["feedback"]
    assert agent_mod.CHOICE_RETRY_NOTE not in a.feedback  # the note goes once an answer could be read


def test_three_unreadable_answers_stop_with_reason(monkeypatch):
    a = _agent()
    calls = _choose_seq(monkeypatch, [ValueError("Invalid TypeSafe response")] * 3)
    with pytest.raises(agent_mod.TaskStopped, match="could not be read"):
        a._choose({}, {})
    assert len(calls) == 3


def test_other_errors_are_not_retried(monkeypatch):
    a = _agent()
    for err in (RuntimeError("Model connection failed; no action executed."),
                local.LocalDecisionError("Local mode cannot answer a 'x' question (y); nothing was executed."),
                ValueError("Reached the model-call budget")):
        calls = _choose_seq(monkeypatch, [err, DONE])
        with pytest.raises(type(err)):
            a._choose({}, {})
        assert len(calls) == 1


def test_no_retry_after_stop(monkeypatch):
    a = _agent()
    a.cancel.set()
    calls = _choose_seq(monkeypatch, [ValueError("Invalid TypeSafe response"), DONE])
    with pytest.raises(ValueError):
        a._choose({}, {})
    assert len(calls) == 1


def _step(action, changed=False, kind="click"):
    return {"action": action, "kind": kind, "text": None, "operation": "CLICK", "screen_changed": changed}


def test_oscillation_stops():
    a = _agent()
    a.state["history"] = [_step("Open"), _step("Close"), _step("Open"), _step("Close")]
    a._update_status()
    assert a.state["status"] == "blocked" and a.state["last_error"] == agent_mod.SEESAW_REASON


@pytest.mark.parametrize("hist", [
    [_step("Open"), _step("Close", True), _step("Open"), _step("Close")],  # the screen changed: not a loop yet
    [_step("A"), _step("B"), _step("C"), _step("B")],
    [_step("Open"), _step("Close"), _step("Open")],
    [_step("Open"), _step("Close"), _step("Open", kind="wait"), _step("Close")],
])
def test_no_oscillation(hist):
    assert agent_mod.seesaw(hist) is False
