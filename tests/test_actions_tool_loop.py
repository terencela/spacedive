"""The --goal tool loop: a screen that changed under a step is told back to the model and the run goes on (a few
times at most); a failed model call ends the run with a reason instead of a crash."""
from __future__ import annotations

import types

import pytest

from spacedive.act import tool_loop
from spacedive.see.desktop import Refused, StaleScreen


@pytest.fixture
def loop(monkeypatch):
    from spacedive import control, packs

    control.CANCEL.clear()
    monkeypatch.setattr(packs, "active", lambda: None)
    monkeypatch.setattr(tool_loop.config, "TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(tool_loop, "observe_front", lambda state: {"actions": []})
    monkeypatch.setattr(tool_loop, "screen_summary", lambda screen: "screen")
    monkeypatch.setattr(tool_loop.httpx, "Client", lambda **k: types.SimpleNamespace(close=lambda: None))
    return monkeypatch


def decide(*tools):
    it = iter(tools)
    return lambda state, client, blob: {"tool": next(it), "args": {"element": "e1"}, "confidence": 0.9, "latency_ms": 1}


def test_a_changed_screen_is_told_back_and_the_run_goes_on(loop):
    calls = []

    def click(state, args):
        calls.append(1)
        if len(calls) == 1:
            raise StaleScreen("Screen changed since this decision. Observe again.")
        return types.SimpleNamespace(observation="clicked", luna_called=False)

    loop.setattr(tool_loop, "_choose_action", decide("click", "click", "done"))
    loop.setitem(tool_loop.EXECUTORS, "click", click)
    out = tool_loop.run_tool_loop("press OK")
    assert out["status"] == "done" and len(calls) == 2
    assert out["trace"][0]["observation"].startswith("The screen changed: Screen changed since this decision")
    assert out["trace"][0]["next"] == "click"


def test_a_refused_step_reaches_the_model_with_its_reason(loop):
    seen = []

    def choose(state, client, blob):
        seen.append([h["observation"] for h in state.history])
        return {"tool": "click" if len(seen) == 1 else "done", "args": {}, "confidence": 0.9, "latency_ms": 1}

    def click(state, args):
        raise Refused("“Send” is disabled (greyed out), so it cannot be used now.")

    loop.setattr(tool_loop, "_choose_action", choose)
    loop.setitem(tool_loop.EXECUTORS, "click", click)
    out = tool_loop.run_tool_loop("send it")
    assert out["status"] == "done" and "disabled" in seen[1][0]


def test_changed_screens_are_retried_only_a_few_times(loop):
    def click(state, args):
        raise StaleScreen("moved")

    loop.setattr(tool_loop, "MAX_TOOL_STEPS", 10, raising=False)
    import spacedive.act.tool_loop as tl

    loop.setattr(tl, "_choose_action", decide(*["click"] * 10))
    loop.setitem(tl.EXECUTORS, "click", click)
    out = tl.run_tool_loop("press OK")
    assert out["status"] == "failed"
    assert len(out["trace"]) <= tl.STALE_RETRIES + 1 and out["trace"][-1]["observation"].startswith("FAILED")


def test_a_failed_model_call_ends_the_run_with_a_reason(loop):
    def choose(state, client, blob):
        raise RuntimeError("HTTP 502")

    loop.setattr(tool_loop, "_choose_action", choose)
    out = tool_loop.run_tool_loop("press OK")
    assert out["status"] == "failed" and "HTTP 502" in out["trace"][0]["observation"]


