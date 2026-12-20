"""Held-key speech is said to Spacedive: never dropped, never "not a command". The model decides what it means."""
from __future__ import annotations

import pytest

from spacedive import router
from spacedive.brain.brain import Plan
from spacedive.voice.partials import evaluate_partial


def test_menu_has_no_ignore_route_and_the_prompt_defaults_to_doing():
    av = router.available_routes()
    assert "ignore" not in av and "answer" in av and "cancel" in av
    assert "When unsure between answering and doing, do it" in router.SYSTEM
    assert "ignore" not in router.SYSTEM


def test_final_none_with_low_addressed_goes_to_the_router():
    plan = Plan("Unlike the first post", "none", 0.89, {"addressed": 0.04})
    d = evaluate_partial(plan, is_final=True)
    assert d.decision == "act" and "not a command" not in d.summary
    partial = evaluate_partial(Plan("Unlike the", "none", 0.89, {"addressed": 0.04}), is_final=False)
    assert partial.decision != "act" and "not a command" not in partial.summary  # a partial never acts


def test_cancel_is_said_back_never_silent(monkeypatch):
    av = {"desktop": "d", "answer": "a", "cancel": "c"}
    said = router.handle("never mind", available=av, chat=lambda s, u, **k: {"route": "cancel"})
    assert said and said.strip()


def test_answer_route_answers_out_loud(monkeypatch):
    from spacedive.modes import answer

    monkeypatch.setattr(answer, "handle", lambda u: f"answered: {u}")
    av = {"desktop": "d", "answer": "a", "cancel": "c"}
    assert router.handle("how much is 18% of 2340?", available=av,
                         chat=lambda s, u, **k: {"route": "answer"}) == "answered: how much is 18% of 2340?"


def test_answer_model_never_stays_silent():
    from spacedive.modes import answer

    assert "dash" not in answer.SYSTEM and "always reply" in answer.SYSTEM


def test_unknown_route_acts():
    av = {"desktop": "d", "answer": "a", "cancel": "c"}
    assert router.decide("x", av, chat=lambda s, u, **k: {"route": "ignore"}) == "desktop"
    assert router.decide("x", av, chat=lambda s, u, **k: 1 / 0) == "desktop"


def test_eval_fixture_is_large_and_labelled():
    from pathlib import Path

    rows = [r for r in (Path(__file__).parent / "fixtures" / "routing_utterances.txt").read_text().splitlines()
            if r.strip() and not r.startswith("#")]
    assert len(rows) >= 300
    assert {r.split("|")[1] for r in rows} == {"task", "answer", "cancel"}


# ------------------------------------------------------------------ the last drop paths and the phrase rules

def test_released_key_never_drops_a_sentence():
    from spacedive.voice.partials import on_release

    for words in ("open the", "can you", "Open a new", "make this", "Geh zu", "unlike the"):
        assert on_release(words) is None  # unfinished-sounding: still goes on to the router
    assert on_release("uh") in ("Yes?", "Ja?") and on_release("ähm") in ("Yes?", "Ja?")


def test_main_has_no_unfinished_or_filler_drop():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "spacedive" / "main.py").read_text()
    assert "ignored: unfinished" not in src and "filler, nothing to do" not in src
    assert "waiting for the rest\", flush" not in src


def _av():
    return {"desktop": "d", "answer": "a", "cancel": "c", "ask": "q", "camera": "cam", "canvas": "cv"}


def test_phrase_rule_runs_only_when_the_model_agrees(monkeypatch):
    from spacedive.brain import guard

    monkeypatch.setattr(guard, "screen_bound", lambda u: "field")
    asked = []

    def chat(route):
        return lambda s, u, **k: asked.append(u) or {"route": route}

    # the model agrees: the screen-field rule stands (the click loop)
    assert router.handle("type hello in the search box", available=_av(), chat=chat("desktop")) is None
    # the model routes it elsewhere: the model wins
    from spacedive.modes import answer

    monkeypatch.setattr(answer, "handle", lambda u: f"answered: {u}")
    assert router.handle("type hello in the search box", available=_av(), chat=chat("answer")) == \
        "answered: type hello in the search box"
    assert len(asked) == 2  # one model call per sentence, also when a rule fired




def test_rule_stands_when_no_model_can_decide(monkeypatch):
    from spacedive.brain import guard

    monkeypatch.setattr(guard, "screen_bound", lambda u: "field")
    m = router._ModelRoute("type hi in the search box", _av(), lambda s, u, **k: 1 / 0)
    assert m.agrees("screen field", ("desktop",)) and m.route() == "desktop"
    m = router._ModelRoute("x", {"desktop": "d"}, lambda *a, **k: pytest.fail("no model with one route"))
    assert m.agrees("memory", router.MEMORY_OK)


def test_model_route_is_asked_once():
    calls = []
    m = router._ModelRoute("x", _av(), lambda s, u, **k: calls.append(1) or {"route": "desktop"})
    assert m.agrees("a", ("desktop",)) and not m.agrees("b", ("ask",)) and m.route() == "desktop"
    assert calls == [1]
