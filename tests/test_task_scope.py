"""`--app NAME` keeps a screen task in one app (spacedive/act/task_scope.py, Agent._keep_in_app / _scope_why): the app is
brought to the front, other apps are not offered, a step that would switch away is refused and the model is told why,
and the task stops when the app cannot be kept in front."""
from __future__ import annotations

import sys

import pytest

from spacedive.act import agent as agent_mod
from spacedive.act import task_scope


def _screen(app: str, fp: str = "f1") -> dict:
    return {"app": app, "title": "Doc", "fingerprint": fp, "screenshot": "", "text": "",
            "actions": [{"id": "e1", "node": 1, "kind": "click", "role": "button", "label": "New Note"},
                        {"id": "wait", "kind": "wait", "label": "Wait for the screen to update"},
                        {"id": "app:Safari", "kind": "open_app", "label": "Safari", "app": "Safari"},
                        {"id": "app:Notes", "kind": "open_app", "label": "Notes", "app": "Notes"}]}


class Desk:
    def __init__(self, app: str) -> None:
        self.app, self.n, self.acted = app, 0, []

    def observe(self, screenshot=False):
        self.n += 1
        return _screen(self.app, f"f{self.n}")

    def fresh(self, screen, action=None):
        return screen.get("app") == self.app

    def act(self, action, screen, text=None, force=False):
        self.acted.append(action["id"])

    def close(self):
        pass


@pytest.fixture
def scoped(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_TASK_APP", "Notes")
    brought: list[str] = []

    def make(front: str, comes: bool = True):
        desk = Desk(front)

        def bring(app):
            brought.append(app)
            if comes:
                desk.app = app
            return comes

        monkeypatch.setattr(agent_mod, "BRING_BACK", bring)
        a = agent_mod.Agent("add milk to the list", desktop=desk)
        return a, desk, brought

    return make


def _decide(a, choice: str, operation: str = "CLICK") -> None:
    a.state["decision"] = {"choice": choice, "operation": operation, "target": choice, "confidence": 0.9,
                           "probabilities": {choice: 0.9}, "latency_ms": 0, "usage": {}, "selected_text": None, "batch": []}
    a.state["status"] = "predicted"


# ------------------------------------------------------------------ the rules


def test_scope_from_the_setting(monkeypatch):
    monkeypatch.delenv("SPACEDIVE_TASK_APP", raising=False)
    assert task_scope.app_scope() == ""
    monkeypatch.setenv("SPACEDIVE_TASK_APP", "  Google   Chrome ")
    assert task_scope.app_scope() == "Google Chrome"


@pytest.mark.parametrize("action,front,refused", [
    ({"kind": "open_app", "app": "Safari"}, "Notes", True),
    ({"kind": "open_app", "app": "notes"}, "Notes", False),       # the task's own app, any case
    ({"kind": "click", "label": "New Note"}, "Notes", False),
    ({"kind": "click", "label": "New Note"}, "Safari", True),     # another app is in front
    ({"kind": "key", "combo": ("tab", ["cmd"])}, "Notes", True),  # the app switcher
    ({"kind": "key", "combo": ("space", ["command"])}, "Notes", True),  # Spotlight
    ({"kind": "key", "combo": ("n", ["cmd"])}, "Notes", False),
    ({"kind": "key", "key": "enter"}, "Notes", False),
])
def test_refusal(action, front, refused):
    why = task_scope.refusal(action, {"app": front}, "Notes")
    assert bool(why) is refused
    if refused:
        assert "Notes" in why


def test_no_scope_refuses_nothing():
    assert task_scope.refusal({"kind": "open_app", "app": "Safari"}, {"app": "Mail"}, "") == ""


def test_other_apps_are_not_offered():
    rows = task_scope.offered(_screen("Notes")["actions"], "Notes")
    assert [r["id"] for r in rows] == ["e1", "wait", "app:Notes"]
    assert task_scope.offered(_screen("Notes")["actions"], "") == _screen("Notes")["actions"]


# ------------------------------------------------------------------ the loop


def test_the_app_is_brought_to_the_front_before_the_first_step(scoped, monkeypatch):
    a, desk, brought = scoped("Safari")
    monkeypatch.setattr(a, "_choose", lambda screen, extra: {"choice": "e1", "operation": "CLICK", "target": "e1",
                                                            "confidence": 0.9, "probabilities": {"e1": 0.9},
                                                            "latency_ms": 0, "usage": {}, "selected_text": None, "batch": []})
    a.command("predict")
    assert brought == ["Notes"] and a.state["screen"]["app"] == "Notes"
    assert getattr(a, "feedback", []) == []  # nothing to explain before the first step


def test_the_model_is_told_and_never_offered_another_app(scoped):
    a, _desk, _ = scoped("Notes")
    view = a._decision_view(a.state["screen"])
    assert any("stays in Notes" in n for n in view["feedback"])
    assert "app:Safari" not in {r["id"] for r in a.state["screen"]["actions"]}


def test_a_switch_is_refused_and_the_model_reads_why(scoped):
    a, desk, _ = scoped("Notes")
    _decide(a, "app:Safari", "OPEN_APP")
    a.command("act", {"fingerprint": a.state["screen"]["fingerprint"]})
    assert desk.acted == [] and a.state["status"] == "ready"
    assert any("Switching to Safari is refused" in n for n in a.feedback)
    assert "open_app:Safari" in a.no_effect


def test_three_refusals_stop_the_task(scoped):
    a, desk, _ = scoped("Notes")
    for i in range(task_scope.SCOPE_REFUSALS):
        a.state["screen"] = {**a.state["screen"], "fingerprint": f"r{i}"}
        _decide(a, "app:Safari", "OPEN_APP")
        a.command("act", {"fingerprint": f"r{i}"})
    assert desk.acted == [] and a.state["status"] == "blocked"
    assert a.state["last_error"].startswith("Stopped: this needs another app")
    from spacedive import main

    assert "stays in Notes" in main.stop_reason(a.state["last_error"])


def test_a_step_inside_the_app_runs(scoped):
    a, desk, _ = scoped("Notes")
    _decide(a, "e1")
    a.command("act", {"fingerprint": a.state["screen"]["fingerprint"]})
    assert desk.acted == ["e1"]


def test_an_app_that_will_not_come_forward_stops_the_task(scoped):
    a, desk, brought = scoped("Safari", comes=False)
    with pytest.raises(ValueError, match="Stopped: Notes did not come to the front"):
        a.command("predict")
    assert a.state["status"] == "blocked" and desk.acted == []


def test_another_app_taking_the_front_mid_task_is_explained(scoped, monkeypatch):
    a, desk, brought = scoped("Notes")
    a.state["history"].append({"step": 1, "action": "New Note", "kind": "click"})
    desk.app = "Safari"  # a link opened the browser
    a.state["screen"] = desk.observe()
    monkeypatch.setattr(a, "_choose", lambda screen, extra: {"choice": "DONE", "operation": "DONE", "target": None,
                                                            "confidence": 0.9, "probabilities": {"DONE": 0.9},
                                                            "latency_ms": 0, "usage": {}, "selected_text": None, "batch": []})
    a.command("predict")
    assert brought == ["Notes"] and a.state["screen"]["app"] == "Notes"
    assert any("Safari came to the front" in n for n in a.feedback)


def test_an_app_that_keeps_taking_the_front_stops_the_task(scoped):
    a, desk, _ = scoped("Notes")
    a.state["history"].append({"step": 1})
    a.scope_returns = task_scope.SCOPE_RETURNS
    desk.app = "Safari"
    a.state["screen"] = desk.observe()
    with pytest.raises(ValueError, match="keeps coming to the front"):
        a.command("predict")


def test_a_dry_run_never_switches_apps(scoped):
    a, desk, brought = scoped("Safari")
    desk.dry = True
    with pytest.raises(ValueError, match="dry run does not switch apps"):
        a.command("predict")
    assert brought == []


# ------------------------------------------------------------------ the flag


def test_the_flag_runs_the_task_in_that_app(monkeypatch):
    from spacedive import main

    seen = {}
    monkeypatch.delenv("SPACEDIVE_TASK_APP", raising=False)
    monkeypatch.setenv("SPACEDIVE_TASK_APP", "")  # restored after the test (the flag writes the variable)
    monkeypatch.setattr(sys, "argv", ["spacedive", "--app", "Notes", "add milk"])
    monkeypatch.setattr(main, "run_task", lambda goal, speaker=None, **k: seen.update(goal=goal, app=task_scope.app_scope()) or "Done.")
    monkeypatch.setattr(main, "deliver", lambda *a, **k: None)
    monkeypatch.setattr(main.fast, "on_final", lambda *a, **k: pytest.fail("an instant command could leave the app"))
    main._main()
    assert seen == {"goal": "add milk", "app": "Notes"}


def test_the_flag_needs_a_name(monkeypatch):
    from spacedive import main

    monkeypatch.setattr(sys, "argv", ["spacedive", "--app", "  ", "add milk"])
    monkeypatch.setattr(main, "run_text", lambda args: None)
    with pytest.raises(SystemExit):
        main._main()
