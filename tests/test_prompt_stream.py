"""Continuous listening: finished prompts run at once, later ones queue, corrections amend (fake transcripts only)."""
import threading
import time

from spacedive.voice import stream


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def make(busy=lambda: False, is_correction=None, complete=None, **kw):
    ran, clock = [], Clock()
    s = stream.PromptStream(lambda t, tok=None: ran.append(t), busy=busy,
                            is_correction=is_correction or (lambda t: False),
                            complete=complete or (lambda t: 0.0 if t.endswith(("and", "um", "the")) else 0.9),
                            clock=clock, tick_s=0.01, **kw)
    s._ticker = threading.current_thread()  # tests drive tick() by hand
    return s, ran, clock


def say(s, clock, sentence, gap=0.25):
    words = sentence.split()
    for i in range(len(words)):
        s.words(" ".join(words[: i + 1]))
        clock.t += gap


def test_three_prompts_while_held_run_in_order():
    s, ran, clock = make()
    s.start("hold")
    for p in ("open Safari", "go to LinkedIn", "scroll down"):
        say(s, clock, p)
        clock.t += 0.7
        assert s.tick() == p
    assert s.drain()
    assert ran == ["open Safari", "go to LinkedIn", "scroll down"]
    assert s.listening  # the key is still down


def test_pause_after_and_keeps_listening():
    s, ran, clock = make()
    s.start("tap")
    say(s, clock, "open Safari and")
    clock.t += 1.5
    assert s.tick() is None
    say(s, clock, "open Safari and go to LinkedIn")
    clock.t += 0.7
    assert s.tick() == "open Safari and go to LinkedIn"


def test_key_up_mid_sentence_finishes_it():
    s, ran, clock = make()
    s.start("hold")
    say(s, clock, "write an email to")
    assert s.stop() == "write an email to"
    assert s.drain() and ran == ["write an email to"]


def test_tap_then_tap_cancels():
    s, ran, clock = make()
    s.start("hold")
    s.latch()
    say(s, clock, "open the")
    assert s.stop(cancel=True) is None
    assert s.drain() and ran == []


def test_noise_only_does_nothing_and_tap_listen_ends():
    s, ran, clock = make()
    s.start("tap")
    s.latch()
    for _ in range(20):
        s.level(0.02)
        clock.t += 0.5
        s.tick()
    assert not s.listening and ran == []


def test_follow_up_within_the_window_then_it_closes(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_FOLLOW_UP", "on")
    ended = []
    s, ran, clock = make(on_end=lambda: ended.append(1))
    s.start("tap")
    say(s, clock, "what time is it")
    clock.t += 0.7
    assert s.tick() == "what time is it"
    clock.t += stream.FOLLOW_S - 1  # inside the window: no press needed
    s.tick()
    assert s.listening
    say(s, clock, "and in Tokyo please")
    clock.t += 0.7
    assert s.tick() == "and in Tokyo please"
    clock.t += stream.FOLLOW_S + 0.1
    s.tick()
    assert not s.listening and ended == [1]
    assert s.drain() and ran == ["what time is it", "and in Tokyo please"]


def test_no_conversation_mode_ends_after_the_prompt(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_FOLLOW_UP", "off")
    s, ran, clock = make()
    s.start("tap")
    say(s, clock, "open Notes")
    clock.t += 0.7
    s.tick()
    assert not s.listening and s.drain() and ran == ["open Notes"]


def test_window_waits_while_the_task_runs_and_speaks(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_FOLLOW_UP", "on")
    state = {"busy": False, "speaking": False}
    s, ran, clock = make(busy=lambda: state["busy"], muted=lambda: state["speaking"])
    s.start("tap")
    say(s, clock, "summarize this page")
    clock.t += 0.7
    s.tick()
    state["busy"] = state["speaking"] = True
    s.words("summarize this page the page is about")  # its own reply through the speakers
    clock.t += 20
    s.tick()
    assert s.listening and s.end.text == ""
    state["busy"] = state["speaking"] = False
    clock.t += stream.FOLLOW_S + 0.1
    s.tick()
    assert not s.listening


def test_echo_is_thrown_away():
    state = {"speaking": True}
    dropped = []
    s, ran, clock = make(muted=lambda: state["speaking"], on_discard=lambda: dropped.append(1))
    s.start("hold")
    s.words("the weather is sunny")
    state["speaking"] = False
    s.words("the weather is sunny")
    assert dropped == [1] and s.end.text == ""


def test_cut_token_reaches_run_and_ending_engine_keeps_words():
    got = []
    clock = Clock()
    s = stream.PromptStream(lambda t, tok: got.append((t, tok)), busy=lambda: False, is_correction=lambda t: False,
                            complete=lambda t: 0.9, on_cut=lambda t: {"clip": t.upper()}, clock=clock)
    s._ticker = threading.current_thread()
    s.start("hold")
    say(s, clock, "open Mail")
    clock.t += 0.7
    s.tick()
    assert s.drain() and got == [("open Mail", {"clip": "OPEN MAIL"})]
    s2 = stream.PromptStream(lambda t, tok: got.append(t), busy=lambda: False, complete=lambda t: 0.9,
                             on_cut=lambda t: False, clock=clock)
    s2._ticker = threading.current_thread()
    s2.start("hold")
    say(s2, clock, "open Maps")
    clock.t += 0.7
    s2.tick()
    assert s2.sent == [] and s2.cuts == 0


def test_new_prompt_waits_for_running_task_correction_goes_now():
    state = {"busy": True}
    s, ran, clock = make(busy=lambda: state["busy"], is_correction=lambda t: t.startswith("no"))
    s.start("hold")
    say(s, clock, "open Spotify")
    clock.t += 0.7
    s.tick()
    say(s, clock, "no the other one")
    clock.t += 0.7
    s.tick()
    time.sleep(0.1)
    assert ran == ["no the other one"]  # the correction reached the running task, the new one waits
    state["busy"] = False
    assert s.drain()
    assert ran == ["no the other one", "open Spotify"]


def test_adaptive_quiet():
    e = stream.Endpointer(lambda t: 0.9)
    e.words("open Safari", 0.0)
    assert e.quiet_needed() == stream.MIN_QUIET_S
    assert not e.done(0.5) and e.done(0.65)
    u = stream.Endpointer(lambda t: 0.5)
    u.words("book a table", 0.0)
    assert u.quiet_needed() == stream.MAX_QUIET_S


def test_tap_or_hold():
    assert stream.is_tap(0.2) and not stream.is_tap(0.6)


def test_correction_words():
    assert stream.correction("no, the other one")
    assert stream.correction("stop")
    assert not stream.correction("open Spotify")


def test_steady_room_noise_does_not_slow_the_end():
    s, ran, clock = make()
    s.start("hold")
    s.level(0.3)
    say(s, clock, "go to my cmux")
    for _ in range(9):
        clock.t += 0.05
        s.level(0.3)
        s.tick()
    assert s.drain() and ran == ["go to my cmux"]


def test_uneven_noise_holds_a_prompt_back_only_briefly():
    s, ran, clock = make()
    s.start("hold")
    say(s, clock, "go to my cmux")
    for i in range(30):
        clock.t += 0.05
        s.level(0.9 if i % 2 else 0.05)
        s.tick()
    assert s.drain() and ran == ["go to my cmux"]


def test_live_names_hold_installed_apps(monkeypatch):
    from spacedive.voice import clip

    monkeypatch.setitem(clip._HINTS, "v", "Calendar, cmux, Safari")
    monkeypatch.setenv("SPACEDIVE_STT_WORDS", "Safari")
    assert clip.names()[0] == "Safari" and "cmux" in clip.names(2)
