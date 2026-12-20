"""Act while the talk key is still held: a stable partial asking for a safe instant action runs before key up,
once; the final never repeats it, and only words said after it still run."""
from __future__ import annotations

import time

from spacedive.brain.brain import Plan
from spacedive.voice import partials


class Brain:
    def __init__(self, plans):
        self.plans = plans
        self.asked = []

    def evaluate(self, text):
        self.asked.append(text)
        for key, plan in self.plans.items():
            if key in text.lower():
                return Plan(utterance=text, **plan)
        return Plan(action="none", args={"addressed": 0.9}, confidence=0.3, utterance=text)


OPEN = {"action": "open_app", "args": {"app": "Safari", "compound": False, "addressed": 0.97}, "confidence": 1.0}


def rig(plans=None, holding=True, instant=None):
    ran = []
    state = {"holding": holding}
    brain = Brain(plans if plans is not None else {"open safari": OPEN})
    ctrl = partials.PartialController(brain, lambda plan: ran.append(plan.utterance) or "Opening Safari.",
                                      partials_act=False, holding=lambda: state["holding"], instant=instant,
                                      stable_ms=60, early=True)
    return ctrl, ran, state, brain


def settle(s=0.35):
    time.sleep(s)


def test_stable_partial_acts_once_before_release():
    ctrl, ran, state, _ = rig()
    ctrl.handle_transcript("Hey open Safari")
    settle()
    assert ran == ["Hey open Safari"]  # done while the key is still down
    ctrl.handle_transcript("Hey open Safari")
    settle()
    assert ran == ["Hey open Safari"]  # the same words again: never twice
    assert ctrl.history[-1]["trigger"] == "stable"


def test_growing_partial_waits():
    ctrl, ran, state, _ = rig()
    for words in ("Hey", "Hey open", "Hey open Safari", "Hey open Safari and", "Hey open Safari and go to"):
        ctrl.handle_transcript(words)
        time.sleep(0.02)  # faster than stable_ms: never stable
    assert ran == []
    settle()
    assert ran == []  # "… and go to" is half a sentence and joins two steps: waits for key up


def test_risky_or_typing_route_waits():
    plans = {"close": {"action": "shortcut", "args": {"shortcut": "close_tab_or_window"}, "confidence": 0.99},
             "type": {"action": "type_text", "args": {"text": "hello"}, "confidence": 0.99},
             "quit": {"action": "shortcut", "args": {"shortcut": "quit_app"}, "confidence": 0.99}}
    for said in ("close this tab", "type hello", "quit the app"):
        ctrl, ran, state, _ = rig(plans)
        ctrl.handle_transcript(said)
        settle()
        assert ran == [], said


def test_low_confidence_waits():
    ctrl, ran, state, _ = rig({"open safari": {**OPEN, "confidence": 0.7}})
    ctrl.handle_transcript("open Safari")
    settle()
    assert ran == []


def test_released_before_stable_waits_for_the_final():
    ctrl, ran, state, _ = rig()
    ctrl.handle_transcript("open Safari")
    state["holding"] = False
    settle()
    assert ran == []


def test_final_matching_the_early_action_is_not_repeated():
    ctrl, ran, state, _ = rig()
    ctrl.handle_transcript("Hey open Safari")
    settle()
    state["holding"] = False
    assert ctrl.early_match("Hey, open Safari.") == ("same", "")
    assert ran == ["Hey open Safari"]
    assert ctrl.early_match("Hey, open Safari.") == (None, "Hey, open Safari.")  # used up


def test_final_with_more_words_runs_only_the_rest():
    ctrl, ran, state, _ = rig()
    ctrl.handle_transcript("Hey open Safari")
    settle()
    assert ctrl.early_match("Hey, open Safari and go to LinkedIn.") == ("rest", "go to LinkedIn.")


def test_final_with_other_words_runs_as_usual():
    ctrl, ran, state, _ = rig()
    ctrl.handle_transcript("open Safari")
    settle()
    assert ctrl.early_match("open Notes") == (None, "open Notes")


def test_instant_command_runs_without_the_model():
    done = []
    ctrl, ran, state, brain = rig(instant=lambda words: done.append(words) or "Opened Safari")
    ctrl.note_partial("Open Safari")
    settle()
    assert done == ["open safari"] and ran == [] and brain.asked == []
    assert ctrl.early_match("Open Safari.") == ("same", "")


def test_off_without_a_hold_signal():
    brain = Brain({"open safari": OPEN})
    ran = []
    ctrl = partials.PartialController(brain, lambda p: ran.append(p) or "", partials_act=False, stable_ms=30)
    ctrl.handle_transcript("open Safari")
    settle(0.2)
    assert ran == []


def test_safe_instant_filter():
    from spacedive.fast.instant import Instant

    assert partials.SAFE_INSTANT(Instant("open_app", text="Safari"))
    assert partials.SAFE_INSTANT(Instant("scroll", lines=3))
    assert partials.SAFE_INSTANT(Instant("press", key="=", mods=("command",)))
    assert not partials.SAFE_INSTANT(Instant("type", text="hi"))
    assert not partials.SAFE_INSTANT(Instant("click"))
    assert not partials.SAFE_INSTANT(Instant("press", key="q", mods=("command",)))


def test_one_timing_line_per_turn():
    from spacedive.voice import turn_timing as t

    t.key_up(at=10.0)
    t.mark("heard", at=10.3)
    t.mark("intent", at=10.5)
    t.mark("heard", at=11.0)  # a second mark of the same stage is ignored
    assert t.first_sound(at=11.2) == "⏱ turn 1200 ms: heard 300 · intent 200 · first sound 700"
    assert t.first_sound(at=12.0) == ""  # the next sentence of the same reply logs nothing


def test_obvious_screen_question_needs_no_model():
    from spacedive.modes import quick

    assert quick.obvious_screen("What do you see on the screen?")
    assert quick.obvious_screen("Was siehst du?")
    assert not quick.obvious_screen("What do you see in the future?")
    assert not quick.obvious_screen("What is the capital of France?")
