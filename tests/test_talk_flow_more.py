"""Talk-key flow: hand back, pause and go on, mic check, hush, say again, fillers and cut-off requests, one plan per
final, a typed command replacing a pending voice one, and quick typing passing the safety check."""
import threading
import time

import pytest

from spacedive import amend, broker
from spacedive.voice import partials


@pytest.fixture(autouse=True)
def _clean():
    amend.reset()
    yield
    amend.reset()


class FakeAgent:
    def __init__(self, goal: str) -> None:
        self.state = {"goal": goal, "status": "ready"}
        self.cancel = threading.Event()


def _attach(goal: str) -> FakeAgent:
    a = FakeAgent(goal)
    assert amend.attach(a)
    return a


@pytest.mark.parametrize("text,stop", [
    ("stop typing", True), ("Stop clicking.", True), ("hör auf zu tippen", True), ("stop everything", True),
    ("stop playing", False), ("stop the music", False), ("stop the music in Spotify", False),
])
def test_stop_names_the_work_never_media(text, stop):
    assert amend.is_stop(text) is stop


@pytest.mark.parametrize("text,check", [
    ("I'll take over", amend.is_hand_back), ("my turn", amend.is_hand_back), ("ich übernehme", amend.is_hand_back),
    ("hold on", amend.is_pause), ("Moment", amend.is_pause), ("be quiet", amend.is_hush), ("sei still", amend.is_hush),
    ("Can you hear me?", amend.is_hearing_check), ("Hey Spacedive, hörst du mich?", amend.is_hearing_check),
    ("say that again", amend.is_repeat), ("nochmal", amend.is_repeat),
])
def test_quick_phrases(text, check):
    assert check(text)


def test_longer_sentences_are_not_quick_phrases():
    assert not amend.is_hand_back("take over the slide title")
    assert not amend.is_hearing_check("can you hear me play the piano")
    assert not amend.is_pause("wait for the download, then open it")
    assert not amend.is_hush("mute the volume")


def test_hand_back_stops_and_go_on_resumes():
    agent = _attach("draft a new email to Mia")  # noqa: F841  (attach keeps a weak reference)
    stopped = []
    assert amend.intercept("my turn", stop=lambda: stopped.append(1)) == "handed_back"
    assert stopped == [1]
    with amend._LOCK:
        amend._ACTIVE.clear()  # the stopped agent is gone
    goal = amend.resume("go on")
    assert goal and goal.startswith("draft a new email to Mia")
    assert amend.resume("go on") is None  # used once


def test_pause_keeps_the_task_for_a_minute_only():
    agent = _attach("fill in the form")  # noqa: F841
    assert amend.intercept("hold on", stop=lambda: None) == "paused"
    with amend._LOCK:
        amend._ACTIVE.clear()
    assert amend.resume("weiter", now=time.monotonic() + amend.HELD_S + 1) is None


def test_stop_everything_also_stops_background_jobs(monkeypatch):
    from spacedive import control

    agent = _attach("sort the files")  # noqa: F841
    called = []
    monkeypatch.setattr(control, "stop_all_background", lambda: called.append(1) or 1)
    assert amend.intercept("stop everything", stop=lambda: None) == "stopped"
    assert called == [1]


def test_correction_after_a_talk_key_stop_carries_the_task():
    amend.hold("draft a new email", "press")
    out = amend.followup("no, send it to Mia")
    assert out and out.startswith("draft a new email. Then: no, send it to Mia")
    assert amend.followup("open Safari") is None  # a new command is not a follow-up


@pytest.mark.parametrize("text,verdict", [
    ("um", "filler"), ("Okay.", "filler"), ("hey spacedive", "filler"), ("can you", "incomplete"),
    ("Open the", "incomplete"), ("öffne die", "incomplete"), ("open Safari", "complete"),
    ("turn it on", "complete"), ("log in", "complete"), ("mach das Licht an", "complete"),
])
def test_judge(text, verdict):
    assert partials.judge(text) == verdict


def test_phrasal_endings_are_whole_commands():
    assert not partials.incomplete("turn it on")
    assert partials.incomplete("open the file in")


def test_carry_joins_within_eight_seconds():
    assert partials.join_carry(("can you", 100.0), "open Safari", 105.0) == "can you open Safari"
    assert partials.join_carry(("can you", 100.0), "open Safari", 109.0) == "open Safari"
    assert partials.join_carry(None, "open Safari", 1.0) == "open Safari"


class _Brain:
    def __init__(self, delay: float) -> None:
        self.delay = delay

    def evaluate(self, text):
        from spacedive.brain.brain import Plan

        time.sleep(self.delay)
        return Plan(action="open_app", args={"app": "Safari"}, confidence=0.99, utterance=text)


def test_a_slow_final_is_planned_and_run_once():
    ran = []

    def execute(plan):
        time.sleep(0.3)
        ran.append(plan.utterance)
        return "ok"

    ctrl = partials.PartialController(_Brain(0.2), execute, partials_act=False)
    ctrl.handle_transcript("open Safari", final=True)
    ctrl.wait_until_idle(timeout_s=0.05)  # the lead's first wait gives up early
    deadline = time.monotonic() + 5
    while ctrl.deciding_final() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert ctrl.claimed()  # the fallback must not plan it again
    time.sleep(0.5)
    assert ran == ["open Safari"]


def test_typed_command_drops_the_pending_voice_final():
    from spacedive import main

    class Eng:
        _delivered = False
        stopped = False

        def stop(self):
            self.stopped = True

    eng = Eng()
    session = {"engine": None, "last_engine": eng, "holding": False}
    assert main.supersede_voice(session, threading.Lock())
    assert eng.stopped
    eng2 = Eng()
    eng2._delivered = True
    assert not main.supersede_voice({"last_engine": eng2}, threading.Lock())


def test_quick_typing_in_a_terminal_is_checked(monkeypatch):
    from spacedive import main
    from spacedive.act import actions
    from spacedive.brain.brain import Plan

    ap = broker.AutoApprover(False)
    broker.use(broker.Broker(ap, None))
    typed = []
    monkeypatch.setattr(actions, "frontmost_app", lambda: "Terminal")
    monkeypatch.setattr(actions, "type_text", lambda t: typed.append(t))
    monkeypatch.setattr(actions, "press", lambda k: typed.append(k))
    out = main.execute(Plan(action="type_text", args={"text": "rm -rf ~/x", "submit": True}, confidence=0.99,
                            utterance="type rm -rf ~/x and press enter"))
    assert typed == []
    assert "approved" in out.lower() or "freigegeben" in out.lower()


def test_quick_quit_shortcut_asks(monkeypatch):
    from spacedive import main
    from spacedive.act import actions
    from spacedive.brain.brain import Plan

    ap = broker.AutoApprover(False)
    broker.use(broker.Broker(ap, None))
    pressed = []
    monkeypatch.setattr(actions, "frontmost_app", lambda: "Notes")
    monkeypatch.setattr(actions, "press_keys", lambda k, m: pressed.append((k, m)))
    main.execute(Plan(action="shortcut", args={"combo": ("q", ["command"]), "label": "⌘Q"}, confidence=0.99,
                      utterance="press command Q"))
    assert pressed == [] and ap.asked


def test_long_answer_keeps_its_caption(monkeypatch):
    from spacedive import main
    from spacedive.pointer import buddy

    sent = []

    class B:
        available = True

        def caption(self, text, secs=None):
            sent.append(secs)
            return True

    monkeypatch.setattr(buddy, "get", lambda: B())
    assert main.keep_caption("short answer", 30.0)
    assert sent and sent[-1] >= 31.0
    assert not main.keep_caption("one two three four five six seven eight nine ten", 1.0)


def test_echo_of_own_reply_is_skipped():
    from spacedive import main

    class S:
        def is_echo(self, text):
            return text == "I opened Safari"

    assert main.heard_own_voice(S(), "I opened Safari")
    assert not main.heard_own_voice(S(), "open Mail")
    assert not main.heard_own_voice(object(), "anything")


def test_a_task_that_stopped_itself_says_why():
    from spacedive import main

    assert main.stop_reason(ValueError("Stopped: going back and forth between two steps.")).startswith("Stopped: going")
    assert main.stop_reason(RuntimeError("Invalid TypeSafe response")) == ""
    assert main.stop_reason(None) == ""


def test_no_the_other_one_turns_down_the_last_pick():
    a = FakeAgent("open the invoice")
    a.state["history"] = [{"kind": "click", "action": "Invoice March", "target": 12, "operation": "CLICK"}]
    a.last_decision = a.pending_text = None
    assert amend.attach(a)
    assert amend.offer("no, not that one", a)
    amend.apply(a)
    assert "Invoice March" in a.state["rejected"] and "12" in a.state["rejected"]


def test_an_added_instruction_turns_nothing_down():
    a = FakeAgent("open the invoice")
    a.state["history"] = [{"kind": "click", "action": "Invoice March", "target": 12, "operation": "CLICK"}]
    a.last_decision = a.pending_text = None
    assert amend.attach(a)
    assert amend.offer("also print it", a)
    amend.apply(a)
    assert not a.state.get("rejected")


def test_a_polite_ending_closes_the_request():
    from spacedive.voice import partials

    for said in ("close this tab please", "schliess den Tab bitte", "scroll down now", "click Save please thanks"):
        assert partials.judge(said) == "complete", said
    for said in ("can you please", "kannst du bitte", "open the please"):
        assert partials.judge(said) == "incomplete", said
    assert partials.judge("please") == "filler" or partials.judge("please") == "incomplete"
