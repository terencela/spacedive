"""`--max-seconds N`: a screen task starts no step after N seconds (spacedive/act/task_scope.time_budget, Agent._check_time).
0 = no limit; the default is TASK_MAX_SECONDS (900)."""
from __future__ import annotations

import sys
import time

import pytest

from spacedive.act import agent as agent_mod
from spacedive.act import task_scope


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("SPACEDIVE_MAX_SECONDS", raising=False)
    monkeypatch.delenv("TASK_MAX_SECONDS", raising=False)
    monkeypatch.delenv("SPACEDIVE_TASK_APP", raising=False)


def test_default_is_fifteen_minutes():
    assert task_scope.time_budget() == 900


@pytest.mark.parametrize("task,flag,want", [
    ("120", "", 120), ("", "30", 30), ("120", "30", 30), ("", "0", 0), ("", "-5", 900), ("", "x", 900),
    ("", "999999", 900), ("abc", "", 900), ("", "2.5", 2.5),
])
def test_budget_from_the_settings(monkeypatch, task, flag, want):
    monkeypatch.setenv("TASK_MAX_SECONDS", task)
    monkeypatch.setenv("SPACEDIVE_MAX_SECONDS", flag)
    assert task_scope.time_budget() == want


class Desk:
    def __init__(self):
        self.acted = []

    def observe(self, screenshot=False):
        return {"app": "Notes", "title": "", "fingerprint": "f", "screenshot": "", "text": "",
                "actions": [{"id": "e1", "node": 1, "kind": "click", "role": "button", "label": "New Note"}]}

    def fresh(self, screen, action=None):
        return True

    def act(self, action, screen, text=None, force=False):
        self.acted.append(action["id"])

    def close(self):
        pass


def _agent(monkeypatch, seconds: str):
    monkeypatch.setenv("SPACEDIVE_MAX_SECONDS", seconds)
    desk = Desk()
    return agent_mod.Agent("write a note", desktop=desk), desk


def test_no_step_starts_after_the_limit(monkeypatch):
    a, desk = _agent(monkeypatch, "5")
    a.deadline = time.monotonic() - 0.1
    monkeypatch.setattr(a, "_choose", lambda *k: pytest.fail("no model call after the limit"))
    with pytest.raises(ValueError, match="ran past its 5-second limit"):
        a.command("predict")
    assert a.state["status"] == "blocked" and desk.acted == []


def test_a_step_decided_after_the_limit_does_not_run(monkeypatch):
    a, desk = _agent(monkeypatch, "5")
    a.state["decision"] = {"choice": "e1", "operation": "CLICK", "target": "e1", "confidence": 0.9,
                           "probabilities": {"e1": 0.9}, "latency_ms": 0, "usage": {}, "selected_text": None, "batch": []}
    a.deadline = time.monotonic() - 0.1  # the model answered late
    with pytest.raises(ValueError, match="limit"):
        a.command("act", {"fingerprint": "f"})
    assert desk.acted == []


def test_within_the_limit_the_step_runs(monkeypatch):
    a, desk = _agent(monkeypatch, "60")
    assert a.deadline is not None and a.deadline > time.monotonic() + 50
    a.state["decision"] = {"choice": "e1", "operation": "CLICK", "target": "e1", "confidence": 0.9,
                           "probabilities": {"e1": 0.9}, "latency_ms": 0, "usage": {}, "selected_text": None, "batch": []}
    a.command("act", {"fingerprint": "f"})
    assert desk.acted == ["e1"]


def test_zero_means_no_limit(monkeypatch):
    a, _ = _agent(monkeypatch, "0")
    assert a.deadline is None
    a._check_time()  # never raises


def test_agents_built_without_init_have_no_limit():
    a = agent_mod.Agent.__new__(agent_mod.Agent)
    a._check_time()


def test_the_reason_is_said():
    from spacedive import main

    assert main.stop_reason(task_scope.time_line(60)) == "Stopped: the task ran past its 60-second limit."


def test_the_flag_sets_the_limit_for_this_run(monkeypatch):
    from spacedive import main

    seen = {}
    monkeypatch.setenv("SPACEDIVE_MAX_SECONDS", "")  # restored after the test (the flag writes the variable)
    monkeypatch.setattr(sys, "argv", ["spacedive", "--max-seconds", "45", "--dry-run", "open Safari"])
    monkeypatch.setattr(main, "run_text", lambda args: seen.update(text=args.text, seconds=task_scope.time_budget()))
    main._main()
    assert seen == {"text": "open Safari", "seconds": 45}


@pytest.mark.parametrize("bad", ["-1", "86401", "nan"])
def test_the_flag_refuses_a_number_out_of_range(monkeypatch, bad):
    from spacedive import main

    monkeypatch.setattr(sys, "argv", ["spacedive", "--max-seconds", bad, "open Safari"])
    monkeypatch.setattr(main, "run_text", lambda args: None)
    with pytest.raises(SystemExit):
        main._main()
