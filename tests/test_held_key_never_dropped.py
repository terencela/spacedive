"""Held-key speech is said to Spacedive: never dropped, never "not a command". The model decides what it means."""
from __future__ import annotations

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
