"""Approval by voice: "yes, go" is a yes, a yes is not lost when the page moves, reading a post does not ask."""
import threading
import time

import pytest

from spacedive import amend
from spacedive.broker import AutoApprover, Broker, KeyApprover, Request
from spacedive.voice import consent
from tests.test_talk_flow_stream import FakeEngine, app, wait_for  # noqa: F401  (app: the running talk loop)


@pytest.mark.parametrize("t", ["Hey, yes, go", "Yes", "Let's go", "Yeah, continue", "Um, okay.", "I said yes", "Ja, mach weiter",
                               "go ahead", "Yes yes yes", "Los geht’s"])
def test_yes(t):
    assert consent.says_yes(t) and not consent.says_no(t)


@pytest.mark.parametrize("t", ["", "um", "hey", "no", "yes but to Anna", "don't go", "no, go back", "go to Notifications",
                               "yes, wait", "nein", "not yes", "okay, delete the other one", "yesterday", "gopher"])
def test_never_a_yes(t):
    assert not consent.says_yes(t)


def test_no():
    assert consent.says_no("No, stop.") and consent.says_no("nein danke") and not consent.says_no("no, the second one")


@pytest.fixture
def question(app, monkeypatch):  # noqa: F811
    """A question waiting in the running talk loop. Returns (key, ran, approver, answers)."""
    from spacedive import broker

    key, ran, _, _ = app
    ap = next(c.cell_contents for c in key.on_press.__closure__ if isinstance(c.cell_contents, KeyApprover))
    ap.timeout_s, answers = 1.0, []

    def ask():
        threading.Thread(target=lambda: answers.append(ap.ask(Request("click", "Send", "Mail"))), daemon=True).start()
        assert wait_for(lambda: ap.pending)
        time.sleep(0.02)

    return key, ran, ap, answers, ask


def test_hold_and_say_yes_approves_before_the_key_goes_up(question):
    key, ran, ap, answers, ask = question
    ask()
    key.on_press()
    time.sleep(0.2)
    FakeEngine.made[-1].say("hey yes go")
    assert wait_for(lambda: answers == [True])
    key.on_release()
    time.sleep(0.5)
    assert answers == [True] and ran == []  # the yes is not a new command


def test_hold_say_yes_and_let_go_at_once(question):
    key, ran, ap, answers, ask = question
    ask()
    key.on_press()
    time.sleep(0.2)
    FakeEngine.made[-1].say("let's go", gap=0.01)
    key.on_release()
    assert wait_for(lambda: answers == [True]) and ran == []


def test_the_question_does_not_run_out_while_you_speak(question):
    key, ran, ap, answers, ask = question
    ask()
    key.on_press()
    time.sleep(1.4)  # longer than the question's own time
    assert answers == []
    FakeEngine.made[-1].say("yes", gap=0.01)
    key.on_release()
    assert wait_for(lambda: answers == [True])


def test_hold_and_say_something_else_declines_and_runs_it(question):
    key, ran, ap, answers, ask = question
    ask()
    key.on_press()
    time.sleep(0.2)
    FakeEngine.made[-1].say("open Notes", gap=0.01)
    key.on_release()
    assert wait_for(lambda: answers == [False]) and wait_for(lambda: ran == ["open Notes"])


def test_hold_and_say_no_only_declines(question):
    key, ran, ap, answers, ask = question
    ask()
    key.on_press()
    time.sleep(0.2)
    FakeEngine.made[-1].say("no stop", gap=0.01)
    key.on_release()
    assert wait_for(lambda: answers == [False])
    time.sleep(0.3)
    assert ran == []


def test_a_quick_no_is_never_taken_for_a_tap(question):
    key, ran, ap, answers, ask = question
    ask()
    key.on_press()
    FakeEngine.made[-1].say("no", gap=0.01)
    key.on_release()
    assert wait_for(lambda: answers == [False]) and ran == []


def test_silence_is_never_a_yes(question):
    key, ran, ap, answers, ask = question
    ask()
    key.on_press()
    time.sleep(0.7)  # a hold, not a tap
    key.on_release()
    assert wait_for(lambda: answers == [False]) and ran == []


def test_a_question_that_comes_up_during_the_hold(question):
    key, ran, ap, answers, ask = question
    key.on_press()
    ask()
    FakeEngine.made[-1].say("yes go")
    assert wait_for(lambda: answers == [True]) and ran == []
    key.on_release()


def test_a_yes_that_began_before_the_question_does_not_count(question):
    key, ran, ap, answers, ask = question
    key.on_press()
    FakeEngine.made[-1].say("yes", gap=0.01)
    ask()
    assert wait_for(lambda: answers == [False])
    key.on_release()


# ------------------------------------------------------------------ what asks

MATT = ("Matt Barker posted: In 2023, I worked with an agency owner who had 20,000+ followers, got 100s of likes on "
        "his posts, posted every single day for 12 months.")


def asks(label, role, kind="click", **kw):
    ap = AutoApprover(False)
    Broker(ap, None, policy="risky").check(kind, label, app="Safari", role=role, names=(label,), **kw)
    return bool(ap.asked)


@pytest.mark.parametrize("label,role", [(MATT, "link"), (MATT, "AXGroup"), ("Start a post", "button"),
                                        ("Adrià Aguadé Estivill 11:08 AM Adrià: Thank you for your reply", "group")])
def test_opening_something_to_read_does_not_ask(label, role):
    assert not asks(label, role)


@pytest.mark.parametrize("label,role", [
    ("Post", "button"), ("Reply", "link"), ("Send", "button"), (MATT, "button"), (MATT, ""), ("Post now to all of your followers", "button"),
    ("Delete this post and all of its replies for ever", "link"), ("Matt posted: pay now to see the posts he wrote", "link"),
    ("Start a post and send", "button")])
def test_buttons_and_other_risk_words_still_ask(label, role):
    assert asks(label, role)


# ------------------------------------------------------------------ a yes whose step could not run


def test_a_yes_survives_a_page_that_moved_once():
    ap = AutoApprover(True)
    b = Broker(ap, None, policy="risky")
    assert b.check("click", "Send", app="Mail") and len(ap.asked) == 1
    b.give_back()
    assert b.check("click", "Send", app="Mail") and len(ap.asked) == 1  # not asked again
    assert b.check("click", "Send", app="Mail") and len(ap.asked) == 2  # used up: the next one asks


def test_a_kept_yes_is_only_for_the_same_step_and_content(monkeypatch):
    from spacedive import broker, safety

    ap = AutoApprover(True)
    b = Broker(ap, None, policy="risky")
    body = {"text": "hello"}
    monkeypatch.setattr(safety, "payload", lambda app: dict(body))
    b.check("click", "Send", app="Mail")
    b.give_back()
    b.check("click", "Delete", app="Mail")
    assert len(ap.asked) == 2
    b.give_back()
    b.check("click", "Send", app="Mail")
    b.give_back()
    body["text"] = "something else"
    b.check("click", "Send", app="Mail")
    assert len(ap.asked) == 4
    b.give_back()
    monkeypatch.setattr(broker, "OWED_S", -1.0)
    b.check("click", "Send", app="Mail")
    assert len(ap.asked) == 5
    amend.reset()
