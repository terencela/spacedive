"""The talk key in the running app (run_option_space) with a fake key, a fake speech engine and a fake model:
tap to talk with end of speech, hold with several prompts, tap again to finish, corrections, follow-ups, noise.
No microphone, no permission prompt, no screen."""
import argparse
import threading
import time

import pytest

from spacedive import amend, control, fast, main
from spacedive.brain.brain import Plan
from spacedive.voice import hotkey, live_speech, stream


class FakeEngine:
    made: list = []

    def __init__(self, on_partial, on_final, on_error=None, **kw):
        self.on_partial, self.on_final, self.on_level = on_partial, on_final, kw.get("on_level")
        self.clip, self._apple, self.latched, self._listening = None, True, False, False
        self.text, self.ended, self.stopped, self._delivered, self.last_source = "", False, False, False, "apple"
        FakeEngine.made.append(self)

    def start(self):
        self._listening = True

    def say(self, sentence, gap=0.03):
        words = sentence.split()
        for i in range(len(words)):
            self.text = (" ".join(words[: i + 1]))
            self.on_partial(self.text)
            if self.on_level:
                self.on_level(0.5)
            time.sleep(gap)

    def cut(self):
        if self.ended or not self._listening:
            return None
        t, self.text = self.text, ""
        return t, None

    def finish_hold(self):
        self.ended = True
        self._listening = False
        self._delivered = True
        threading.Thread(target=self.on_final, args=(self.text,), daemon=True).start()

    def stop(self):
        self.stopped = True
        self._listening = False


class FakeKey:
    inst = None

    def __init__(self, on_press, on_release):
        self.on_press, self.on_release, self.keys = on_press, on_release, ()
        FakeKey.inst = self

    def start(self):
        return True


class FakeSpeaker:
    enabled = False

    def __init__(self):
        self.talking = False

    def speaking(self):
        return self.talking

    def interrupt(self):
        pass


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr(stream, "MIN_QUIET_S", 0.15)
    monkeypatch.setattr(stream, "MAX_QUIET_S", 0.25)
    monkeypatch.setattr(stream, "ASK_AFTER_S", 0.05)
    monkeypatch.setattr(stream, "HOLD_S", 0.8)
    monkeypatch.setattr(stream, "IDLE_S", 0.8)
    monkeypatch.setattr(stream, "FOLLOW_S", 0.8)
    monkeypatch.setattr(stream, "TAP_S", 0.15)
    monkeypatch.setenv("SPACEDIVE_PROMPT_STREAM", "on")
    monkeypatch.setenv("SPACEDIVE_TAP_TO_TALK", "on")
    monkeypatch.setenv("SPACEDIVE_FOLLOW_UP", "on")
    monkeypatch.setattr(live_speech, "AppleLiveSpeech", FakeEngine)
    monkeypatch.setattr(hotkey, "F8HoldListener", FakeKey)
    monkeypatch.setattr(hotkey, "request_permissions", lambda: {})
    monkeypatch.setattr(hotkey, "combo_note", lambda: "")
    monkeypatch.setattr(hotkey, "talk_label", lambda keys: "⌃Space")
    monkeypatch.setattr(main, "_start_rules", lambda *a, **k: None)
    monkeypatch.setattr(main, "ding", lambda *a: None)
    monkeypatch.setattr(main, "deliver", lambda *a, **k: None)
    monkeypatch.setattr(main, "_clip_recorder", lambda: None)
    monkeypatch.setattr(fast, "on_final", lambda *a, **k: None)
    monkeypatch.setattr(fast, "on_partial", lambda *a, **k: False)
    monkeypatch.setattr(fast, "begin_utterance", lambda *a, **k: None)
    from spacedive import broker, prep
    from spacedive.brain import warm
    from spacedive.see import screen
    from spacedive.voice import bargein

    monkeypatch.setattr(broker, "use", lambda *a: None)
    monkeypatch.setattr(prep, "read_ahead", lambda *a, **k: None)
    monkeypatch.setattr(prep, "start", lambda *a, **k: None)
    monkeypatch.setattr(warm, "listen_started", lambda *a, **k: None)
    monkeypatch.setattr(screen, "prime", lambda *a, **k: None)
    monkeypatch.setattr(bargein, "enabled", lambda: False)
    ran, gate = [], {"block": None}

    def execute(plan, dry=False, speaker=None, commanded=False):
        ran.append(plan.utterance)
        if gate["block"] is not None and len(ran) == 1:
            gate["block"].wait(5)
        return "done"

    monkeypatch.setattr(main, "execute", execute)

    class Brain:
        model = "fake"

        def evaluate(self, text):
            return Plan(text, "open_app", 0.95, {"addressed": 1.0, "app": text}, {"complete": {"noul": 0.95}})

    s = argparse.Namespace(args=argparse.Namespace(dry_run=True, quiet=True), brain=Brain(), speaker=FakeSpeaker())
    FakeEngine.made = []
    amend.reset()
    control.new_task()
    threading.Thread(target=main.run_option_space, args=(s,), daemon=True).start()
    for _ in range(200):
        if FakeKey.inst is not None:
            break
        time.sleep(0.01)
    yield FakeKey.inst, ran, gate, s
    FakeKey.inst = None


def wait_for(cond, timeout=4.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def press(key, hold_s=0.0):
    key.on_press()
    time.sleep(hold_s)
    key.on_release()
    return FakeEngine.made[-1]


def test_tap_short_command_ends_by_itself(app):
    key, ran, _, _ = app
    eng = press(key)  # a tap: listening goes on
    assert eng.latched and not eng.ended
    eng.say("open Safari")
    assert wait_for(lambda: ran == ["open Safari"])
    assert wait_for(lambda: eng.ended)  # quiet after the follow-up window: listening ends by itself


def test_tap_long_sentence_with_pauses_is_one_prompt(app):
    key, ran, _, _ = app
    eng = press(key)
    eng.say("open Safari and")
    time.sleep(0.5)  # a pause after "and": still listening
    assert ran == []
    eng.say("open Safari and go to LinkedIn")
    assert wait_for(lambda: ran == ["open Safari and go to LinkedIn"])


def test_second_tap_runs_what_was_said(app):
    key, ran, _, _ = app
    eng = press(key)
    eng.say("open Safari", gap=0.01)
    key.on_press()
    key.on_release()
    assert wait_for(lambda: ran == ["open Safari"])
    assert eng.ended


def test_second_tap_with_nothing_said_just_stops(app):
    key, ran, _, _ = app
    eng = press(key)
    key.on_press()
    key.on_release()
    time.sleep(0.5)
    assert eng.stopped and ran == []


def test_runs_while_the_key_is_held_in_a_noisy_room(app):
    key, ran, _, _ = app
    key.on_press()
    eng = FakeEngine.made[-1]
    eng.say("go to my seat box")
    end = time.monotonic() + 3.0
    while not ran and time.monotonic() < end:
        eng.on_level(0.9 if int(time.monotonic() * 20) % 2 else 0.1)  # loud, never quiet
        time.sleep(0.02)
    assert ran == ["go to my seat box"] and not eng.ended  # the key is still down
    key.on_release()


def test_hold_three_prompts_run_in_order_while_held(app):
    key, ran, _, _ = app
    key.on_press()
    eng = FakeEngine.made[-1]
    for p in ("open Safari", "open Notes", "open Mail"):
        eng.say(p)
        time.sleep(0.35)
    assert wait_for(lambda: ran == ["open Safari", "open Notes", "open Mail"])
    assert not eng.ended  # all while the key is still down
    key.on_release()
    assert wait_for(lambda: eng.ended)


def test_hold_key_up_mid_sentence_finishes_it(app):
    key, ran, _, _ = app
    key.on_press()
    eng = FakeEngine.made[-1]
    time.sleep(0.2)
    eng.say("open Calendar", gap=0.01)
    key.on_release()  # a hold (not a tap): key up ends it, the words go
    assert wait_for(lambda: ran == ["open Calendar"])


def test_follow_up_without_pressing(app):
    key, ran, _, _ = app
    eng = press(key)
    eng.say("open Safari")
    assert wait_for(lambda: ran == ["open Safari"])
    time.sleep(0.2)
    eng.say("open Notes")  # within the window, no press
    assert wait_for(lambda: ran == ["open Safari", "open Notes"])


def test_noise_only_does_nothing(app):
    key, ran, _, _ = app
    eng = press(key)
    for _ in range(10):
        eng.on_level(0.02)
        time.sleep(0.05)
    assert wait_for(lambda: eng.ended)
    assert ran == []


def test_new_prompt_waits_for_the_running_task(app):
    key, ran, gate, _ = app
    gate["block"] = threading.Event()
    key.on_press()
    eng = FakeEngine.made[-1]
    eng.say("open Safari")
    assert wait_for(lambda: ran == ["open Safari"])
    eng.say("open Notes")
    time.sleep(0.6)
    assert ran == ["open Safari"]  # waits behind the running task
    gate["block"].set()
    assert wait_for(lambda: ran == ["open Safari", "open Notes"])
    key.on_release()


def test_key_up_right_after_the_prompt_never_runs_it_twice(app, monkeypatch):
    from spacedive.voice.partials import PartialController

    key, ran, _, _ = app
    wait = PartialController.wait_until_idle

    def key_up_now(self, *a, **k):  # the key goes up between "it ran" and "did it run?"
        got = wait(self, *a, **k)
        if ran:
            self.reset_utterance()
        return got

    monkeypatch.setattr(PartialController, "wait_until_idle", key_up_now)
    key.on_press()
    FakeEngine.made[-1].say("open Safari")
    assert wait_for(lambda: ran)
    time.sleep(0.6)
    assert ran == ["open Safari"]
    key.on_release()
