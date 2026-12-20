"""Speak or stay quiet, judged per utterance by one fast call (spacedive/modes/quick.py).

A question to Spacedive gets a short spoken answer, streamed from its first sentence. A screen question goes to the
screen look. A task goes to the routes (and its reply is a chime, not speech). Chatter not meant for Spacedive gets
silence. The model is replaced here by the answers the real one gave (scripts/bench_turn.py, 16 Dec 2026: 21/21).
"""
from __future__ import annotations

import threading
import time

import pytest

from spacedive import lang, router
from spacedive.modes import quick

REAL = {  # what google/gemini-3.5-flash-lite answered for these words (live run, 16 Dec 2026)
    "What is Control Space?": "ANSWER: Hold Control and Space to talk to me, then let go when you are done.",
    "Hey, how are you?": "ANSWER: I am doing well, thank you for asking. How can I help you today?",
    "Wie spät ist es?": "ANSWER: Es ist kurz vor fünf Uhr am Nachmittag.",
    "What is this button here?": "SCREEN",
    "Where is the share button?": "SCREEN",
    "Can you open Safari?": "TASK",
    "Write Anna that I'm late": "TASK",
    "so I told him we'd meet at noon, right": "SILENT",
}


def fake(text, pieces=4):
    def stream(system, user):
        n = max(1, len(text) // pieces)
        for i in range(0, len(text), n):
            yield text[i:i + n]
    return stream


class FakeSpeaker:
    enabled = True

    def __init__(self):
        self.said = []

    def say_stream(self, deltas, wait=False, lang=None, kind="answer"):
        self.said.append(("".join(deltas), lang, kind))
        return 1.5


@pytest.fixture(autouse=True)
def _answers_spoken(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_TALK", "answers")
    quick.clear()
    yield
    quick.clear()


@pytest.mark.parametrize("words,kind", [(w, a.split(":")[0].lower()) for w, a in REAL.items()])
def test_kind_per_utterance(words, kind):
    r = quick.decide(words, stream=fake(REAL[words]))
    assert r.kind == kind
    assert bool(r.text) == (kind == "answer")


def test_question_is_spoken_from_the_stream():
    sp = FakeSpeaker()
    r = quick.decide("What is Control Space?", speaker=sp, stream=fake(REAL["What is Control Space?"], 12))
    assert r.kind == "answer"
    assert getattr(r.text, "spoken", False)
    assert sp.said == [("Hold Control and Space to talk to me, then let go when you are done.", "en", "answer")]


def test_german_question_spoken_in_german():
    sp = FakeSpeaker()
    quick.decide("Wie spät ist es?", speaker=sp, stream=fake(REAL["Wie spät ist es?"]))
    assert sp.said[0][1] == "de"


@pytest.mark.parametrize("words", ["Can you open Safari?", "so I told him we'd meet at noon, right", "Where is the share button?"])
def test_tasks_screen_and_chatter_are_never_spoken_here(words):
    sp = FakeSpeaker()
    quick.decide(words, speaker=sp, stream=fake(REAL[words]))
    assert sp.said == []


def test_answers_off_means_not_spoken(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_TALK", "off")
    sp = FakeSpeaker()
    r = quick.decide("Hey, how are you?", speaker=sp, stream=fake(REAL["Hey, how are you?"]))
    assert sp.said == [] and r.kind == "answer" and not getattr(r.text, "spoken", False)


def test_dash_or_empty_answer_is_silence():
    assert quick.decide("hmm", stream=fake("ANSWER: -")).kind == "silent"
    assert quick.decide("hmm", stream=fake("")).kind == "silent"


def test_untagged_answer_still_answers():
    r = quick.decide("What's two plus two?", stream=fake("Four."))
    assert r.kind == "answer" and r.text == "Four."
    r = quick.decide("What's the capital of France?", stream=fake("Paris is the capital of France."))
    assert r.kind == "answer" and r.text == "Paris is the capital of France."


def test_failure_hands_over_to_the_routes():
    def broken(system, user):
        raise RuntimeError("offline")
        yield ""  # noqa: unreachable

    assert quick.decide("What is Control Space?", stream=broken).kind == "error"


def test_started_call_is_reused_for_the_same_words(monkeypatch):
    calls = []

    def stream(system, user):
        calls.append(user)
        time.sleep(0.05)
        yield "ANSWER: Paris."

    monkeypatch.setattr(quick, "default_stream", stream)
    monkeypatch.setattr(quick, "_user", lambda u: u)
    quick.start("What's the capital of France?")
    r = quick.decide("what's the capital of France", speaker=None)
    assert r.text == "Paris." and len(calls) == 1


def test_started_call_for_other_words_is_not_used(monkeypatch):
    calls = []

    def stream(system, user):
        calls.append(user)
        yield "TASK" if "Safari" in user else "ANSWER: Paris."

    monkeypatch.setattr(quick, "default_stream", stream)
    monkeypatch.setattr(quick, "_user", lambda u: u)
    quick.start("What's the capital of France?")
    assert quick.decide("Can you open Safari?").kind == "task"
    assert len(calls) == 2


@pytest.mark.parametrize("words,intent,want", [
    ("What is Control Space?", "none", True),
    ("Where is the share button?", "task", True),
    ("Open Safari and go to google.com", "task", False),
    ("Write Anna that I'm late", "task", False),
    ("What is Control Space?", None, False),
    ("What is Control Space?", "open_app", False),
])
def test_wanted(words, intent, want):
    assert quick.wanted(words, intent) is want


def test_off_switch(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_QUICK", "off")
    assert not quick.wanted("What is Control Space?", "none")


# ------------------------------------------------------------------ the router uses it instead of two model calls

def _use(monkeypatch, answer):
    monkeypatch.setattr(quick, "default_stream", fake(answer))
    monkeypatch.setattr(quick, "_user", lambda u: u)
    monkeypatch.setattr(quick, "system_prompt", lambda *a, **k: "s")
    monkeypatch.setattr(router, "decide", lambda *a, **k: pytest.fail("the route model must not be asked"))


def test_router_answer_is_written_and_spoken_by_the_quick_call(monkeypatch):
    _use(monkeypatch, REAL["What is Control Space?"])
    sp = FakeSpeaker()
    said = router._answer("What is Control Space?", sp)
    assert said == "Hold Control and Space to talk to me, then let go when you are done."
    assert getattr(said, "spoken", False) and len(sp.said) == 1


def test_router_silent_verdict_still_gets_a_reply(monkeypatch):
    """Held-key speech is meant for Spacedive: a SILENT verdict is never a silent drop."""
    from spacedive.modes import answer

    _use(monkeypatch, "SILENT")
    monkeypatch.setattr(answer, "handle", lambda u: f"replied: {u}")
    assert router._answer("so I told him we'd meet at noon, right", FakeSpeaker()) == "replied: so I told him we'd meet at noon, right"


def test_router_screen_question_goes_to_the_screen_look(monkeypatch):
    from spacedive import prep
    from spacedive.modes import explain

    _use(monkeypatch, "SCREEN")
    monkeypatch.setattr(prep, "route_for", lambda u: None)
    monkeypatch.setattr(explain, "handle", lambda u: f"looked: {u}")
    assert router._answer("Where is the share button?", None) == "looked: Where is the share button?"


def test_router_task_verdict_acts(monkeypatch):
    _use(monkeypatch, "TASK")
    assert router._answer("Can you open Safari?", None) is router._ROUTE


def test_handle_asks_the_route_model_first_and_never_quick_for_a_command(monkeypatch):
    monkeypatch.setattr(quick, "decide", lambda *a, **k: pytest.fail("no quick call for a command"))
    av = {"desktop": "d", "answer": "a", "cancel": "c"}
    assert router.handle("Unlike the first post", available=av, chat=lambda s, u, **k: {"route": "desktop"}) is None


def test_deliver_does_not_speak_a_spoken_reply_twice(monkeypatch):
    from spacedive import main

    spoke, dings = [], []
    monkeypatch.setattr(main, "FEEDBACK", "voice")
    monkeypatch.setattr(main, "_caption", lambda line: None)
    monkeypatch.setattr(main, "ding", lambda p: dings.append(p))
    monkeypatch.setattr(main.lang, "speak", lambda sp, line, **kw: spoke.append(line) or 1.0)

    main.deliver(object(), "What is Control Space?", quick.Spoken("Hold Control and Space."))
    assert spoke == [] and dings == []
    main._DELIVERED[0] = ("", "", 0.0)  # a later turn with the same words (the same turn is never spoken twice)
    main.deliver(object(), "What is Control Space?", "Hold Control and Space.")
    assert spoke == ["Hold Control and Space."]


def test_prepared_route_matches_the_same_words():
    """Apple's partial "What is control space" and the clip's "What is Control Space?" are the same words."""
    from spacedive import prep

    prep.clear()
    prep.start("What is control space", decide_route=lambda t: "ask", observe=lambda: {}, choose=lambda s, g: {},
               background=False)
    assert prep.route_for("What is Control Space?") == "ask"
    assert prep.seed_for("What is Control Space?", {}) is None  # the first step still needs the exact text
    prep.clear()


def test_stream_feeds_speech_before_the_reply_is_complete():
    """The first sentence reaches the voice while the model is still writing the rest."""
    gate = threading.Event()
    got_first = threading.Event()

    def stream(system, user):
        yield "ANSWER: Paris is the capital. "
        gate.wait(2)
        yield "It is on the Seine."

    class Sp(FakeSpeaker):
        def say_stream(self, deltas, wait=False, lang=None, kind="answer"):
            it = iter(deltas)
            first = next(it) + next(it)
            got_first.set()
            gate.set()

            def rest():
                self.said.append(first + "".join(it))

            threading.Thread(target=rest).start()
            return 1.0

    sp = Sp()
    r = quick.decide("What's the capital of France?", speaker=sp, stream=stream)
    assert got_first.is_set()
    assert r.text == "Paris is the capital. It is on the Seine."
    lang.reset()
