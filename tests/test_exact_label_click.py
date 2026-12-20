"""A speed win: "click Downloads" when exactly one control on the screen has that name is clicked as the first step
without a model call (spacedive/act/agent.exact_label, Agent._direct_click). Two controls of that name, a partial name, or
a longer request still go to the model, and the click still passes the safety check."""
from __future__ import annotations

import pytest

from spacedive.act import agent as agent_mod
from spacedive.act.agent import exact_label


def _row(i: int, label: str, kind: str = "click", **kw) -> dict:
    return {"id": f"e{i}", "node": i, "kind": kind, "role": "button", "label": label, **kw}


SCREEN = [_row(1, "Downloads"), _row(2, "Documents"), _row(3, "Save"), _row(4, "Search", kind="fill"),
          _row(5, "Focus Search"), _row(6, "Send"), _row(7, "Send"), _row(8, "Settings (disabled)")]


@pytest.mark.parametrize("goal,want", [
    ("click Downloads", "e1"), ("Click on the Downloads.", "e1"), ("please hit the Save button", "e3"),
    ("could you click Documents?", "e2"), ("klick auf Save", "e3"), ("tap documents", "e2"),
])
def test_one_control_with_that_name_is_picked(goal, want):
    row = exact_label(goal, SCREEN)
    assert row is not None and row["id"] == want


@pytest.mark.parametrize("goal", [
    "click Send",                         # two controls named Send: the model decides
    "click Search",                       # only a field and its "Focus" twin: not an exact click target
    "click Settings",                     # disabled
    "click Down",                         # a partial name
    "click Downloads and then Documents", # two steps
    "click the second Send",              # an ordinal
    "open Downloads",                     # not a click request
    "click Downloads if it is there",
    "click Archive",                      # not on the screen
])
def test_everything_else_goes_to_the_model(goal):
    assert exact_label(goal, SCREEN) is None


def _agent(goal: str, history=None):
    a = agent_mod.Agent.__new__(agent_mod.Agent)
    a.state = {"goal": goal, "history": history or []}
    a.click_tried = False
    return a


def test_direct_click_decides_once_and_only_as_the_first_step():
    a = _agent("click Downloads")
    d = a._direct_click({"actions": SCREEN})
    assert d["choice"] == "e1" and d["operation"] == "CLICK" and d["model"] == "code:label"
    assert a._direct_click({"actions": SCREEN}) is None  # once per goal
    b = _agent("click Downloads", history=[{"action": "x"}])
    assert b._direct_click({"actions": SCREEN}) is None
