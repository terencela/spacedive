"""`spacedive --max-steps N "…"`: a screen task stops after N actions (spacedive/act/agent.py `step_budget`, spacedive/main.py)."""
from __future__ import annotations

import sys

import pytest

from spacedive.act import agent


def test_default_budget(monkeypatch):
    monkeypatch.delenv("SPACEDIVE_MAX_STEPS", raising=False)
    assert agent.step_budget() == agent.MAX_STEPS


@pytest.mark.parametrize("raw,want", [("5", 5), ("1", 1), ("120", 120), ("0", None), ("-3", None), ("x", None),
                                      ("999", None), ("", None)])
def test_budget_from_the_setting(monkeypatch, raw, want):
    monkeypatch.setenv("SPACEDIVE_MAX_STEPS", raw)
    assert agent.step_budget() == (want if want is not None else agent.MAX_STEPS)


def test_the_agent_stops_at_its_own_budget():
    a = agent.Agent.__new__(agent.Agent)
    assert a._budget() == agent.MAX_STEPS  # built without __init__: the default
    a.max_steps = 3
    assert a._budget() == 3


def test_the_loop_uses_the_budget_not_the_constant():
    import inspect

    src = inspect.getsource(agent.Agent.command)
    assert 'len(state["history"]) >= self._budget()' in src
    assert "MAX_STEPS" not in src.replace("self._budget()", "")


def test_the_flag_sets_the_budget_for_this_run(monkeypatch):
    from spacedive import main

    seen = {}
    monkeypatch.setenv("SPACEDIVE_MAX_STEPS", "")  # restored after the test (the flag writes the variable)
    monkeypatch.setattr(sys, "argv", ["spacedive", "--max-steps", "7", "--dry-run", "open Safari"])
    monkeypatch.setattr(main, "run_text", lambda args: seen.update(text=args.text, steps=agent.step_budget()))
    main._main()
    assert seen == {"text": "open Safari", "steps": 7}


@pytest.mark.parametrize("bad", ["0", "201"])
def test_the_flag_refuses_a_number_out_of_range(monkeypatch, bad):
    from spacedive import main

    monkeypatch.setattr(sys, "argv", ["spacedive", "--max-steps", bad, "open Safari"])
    monkeypatch.setattr(main, "run_text", lambda args: None)
    with pytest.raises(SystemExit):
        main._main()
