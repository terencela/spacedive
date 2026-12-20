"""A spoken fix of a wrong click ("no, not that one", "nein, das andere") turns the last step's target down for the rest
of the task: amend.apply puts its label and element id in state["rejected"]; the decision view carries it to
policy.choose; the planner neither lists it nor keeps a plan step on it."""
from __future__ import annotations

import threading

import pytest

from spacedive import amend
from spacedive.act import agent as agent_mod
from spacedive.brain import planner


@pytest.fixture(autouse=True)
def _clean():
    amend.reset()
    yield
    amend.reset()


def _row(i: int, label: str, kind: str = "click") -> dict:
    return {"id": f"e{i}", "node": i, "kind": kind, "role": "AXButton", "label": label}


SCREEN = {"app": "Mail", "title": "Inbox", "pid": 7, "fingerprint": "f1", "text": "",
          "actions": [_row(1, "Invoice March"), _row(2, "Invoice April"), _row(3, "Reply")]}


def _agent(goal: str, history: list[dict]) -> agent_mod.Agent:
    a = agent_mod.Agent.__new__(agent_mod.Agent)
    a.state = {"goal": goal, "history": history, "status": "ready"}
    a.cancel = threading.Event()
    a.last_decision = a.pending_text = None
    a.no_effect = set()
    a.feedback = []
    a.seen = {}
    a.plan = None
    return a


LAST = [{"kind": "click", "action": "Invoice March", "choice": "e1", "target": "e1", "operation": "CLICK", "from_fp": "f0"}]


@pytest.mark.parametrize("said", ["no, not that one", "No, the other invoice", "nein, nicht das", "wrong one", "falsch"])
def test_a_fix_turns_down_the_last_target(said):
    a = _agent("open the invoice", list(LAST))
    assert amend.attach(a)
    assert amend.offer(said, a)
    assert amend.kind(said) == "fix"
    amend.apply(a)
    assert {"Invoice March", "e1"} <= set(a.state["rejected"])


@pytest.mark.parametrize("said", ["also print it", "stop, open Safari instead", "make it bold"])
def test_other_changes_turn_nothing_down(said):
    a = _agent("open the invoice", list(LAST))
    assert amend.attach(a)
    assert amend.offer(said, a)
    amend.apply(a)
    assert not a.state.get("rejected")


def test_keys_and_app_opens_are_never_the_rejected_target():
    hist = [*LAST, {"kind": "key", "action": "Return", "operation": "PRESS_KEY"},
            {"kind": "open_app", "action": "Mail", "operation": "OPEN_APP"}]
    assert set(amend.rejected_target(hist)) == {"Invoice March", "e1"}


def test_the_decision_view_carries_it_and_choose_skips_it(monkeypatch):
    from spacedive.brain import policy

    a = _agent("open the invoice", list(LAST))
    amend.attach(a)
    amend.offer("no, not that one", a)
    amend.apply(a)
    view = a._decision_view(SCREEN)
    assert set(view["rejected"]) >= {"Invoice March", "e1"}
    kept = [x["label"] for x in SCREEN["actions"] if not policy._rejected(x, set(view["rejected"]))]
    assert kept == ["Invoice April", "Reply"]


def test_the_planner_does_not_list_a_turned_down_control():
    lines, index_map = planner.table({**SCREEN, "rejected": ["Invoice March"]})
    text = "\n".join(lines)
    assert "Invoice March" not in text and "Invoice April" in text
    assert all(ops.get("CLICK", {}).get("label") != "Invoice March" for ops in index_map.values())


def test_a_plan_step_on_a_turned_down_control_drops_the_plan():
    a = _agent("open the invoice", list(LAST))
    a.state["rejected"] = ["e1", "Invoice March"]
    dropped = []
    a._drop_plan = lambda why: (dropped.append(why), setattr(a, "plan", None))
    a._stopped = lambda: False
    a.plan = {"steps": [{"op": "CLICK", "action": SCREEN["actions"][0], "index": "1", "text": None}],
              "pid": 7, "title": "Inbox", "reason": "t"}
    assert a._plan_next(SCREEN) is None
    assert dropped == ["the user turned that one down"]
