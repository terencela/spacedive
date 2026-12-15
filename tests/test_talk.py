"""Spacedive speaks only when asked something, when it failed, or when it needs you; never with a robotic voice."""
import pytest

from spacedive.voice import talk, tts


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for k in ("SPACEDIVE_TALK", "AUTODO_TALK", "SPACEDIVE_TALK", "TTS_VOICE", "TTS_VOICE_DE"):
        monkeypatch.delenv(k, raising=False)
    talk.last_route = None


@pytest.mark.parametrize("utt,reply,kind", [
    ("open Safari", "Opening Safari.", "action"),
    ("öffne Mail", "Öffne Mail.", "action"),
    ("search weather Zurich", "Searching google for weather Zurich.", "action"),
    ("add 5 doors", "I added 5 doors.", "action"),
    ("what's on my screen", "A Safari window with the weather.", "answer"),
    ("wie spät ist es in Tokio", "Es ist 7 Uhr.", "answer"),
    ("explain this chart", "Sales drop in September.", "answer"),
    ("qu'est-ce que c'est", "Un tableau.", "answer"),
    ("is the meeting at 3?", "Yes.", "answer"),
    ("open Fooapp", "I don't see that app.", "fail"),
    ("draw a house", "Das konnte ich nicht zeichnen.", "fail"),
    ("send it", "That failed.", "fail"),
])
def test_kind(utt, reply, kind):
    assert talk.kind_for(utt, reply) == kind


def test_answer_route_counts_as_answer():
    talk.last_route = "ask"
    assert talk.kind_for("the red thing", "It is a stop sign.") == "answer"


def test_default_mode_is_quiet_for_chatter(monkeypatch):
    assert talk.mode() == "answers"
    assert not talk.allowed("chatter") and not talk.allowed("action")
    assert talk.allowed("answer") and talk.allowed("fail") and talk.allowed("ask")
    monkeypatch.setenv("SPACEDIVE_TALK", "off")
    assert not talk.allowed("answer")
    monkeypatch.setenv("SPACEDIVE_TALK", "all")
    assert talk.allowed("chatter")


def test_robotic_voice_rejected(monkeypatch):
    assert not talk.say_voice_ok("Daniel")
    assert not talk.say_voice_ok("Anna")
    assert talk.say_voice_ok("Zoe (Premium)") and talk.say_voice_ok("Anna (Enhanced)")
    monkeypatch.setenv("TTS_VOICE", "Daniel")
    assert talk.say_voice_ok("Daniel")  # the user chose it


class _Popen:
    calls = []

    def __init__(self, args, **kw):
        _Popen.calls.append(args)

    def poll(self):
        return 0

    def wait(self):
        return 0


def test_speaker_silent_for_chatter_and_robotic_voice(monkeypatch, tmp_path):
    monkeypatch.setattr(tts, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(tts.subprocess, "Popen", _Popen)
    monkeypatch.setattr(tts, "say_voice_for", lambda text, lang=None: "Daniel")
    _Popen.calls.clear()
    s = tts.Speaker(engine="say")
    assert s.say("Ready.", kind="chatter") == 0.0
    assert s.say("Opening Safari.", kind="action") == 0.0
    assert s.say("It is 7 o'clock.", kind="answer") == 0.0  # robotic voice: caption only
    assert [c for c in _Popen.calls if c[:3] != ['say', '-v', '?']] == []
    monkeypatch.setattr(tts, "say_voice_for", lambda text, lang=None: "Zoe (Premium)")
    assert s.say("It is 7 o'clock.", kind="answer") > 0
    assert _Popen.calls and _Popen.calls[-1][0] == "say"
    assert s.say("Done.", kind="action") == 0.0


def test_deliver_every_mode_speaks_answers_and_chimes_actions(monkeypatch):
    from spacedive import main

    said, dings, caps = [], [], []

    class Sp:
        def say(self, text, wait=False, kind="answer"):
            if talk.allowed(kind):
                said.append((text, kind))
                return 1.0
            return 0.0

    monkeypatch.setattr(main, "FEEDBACK", "voice")
    monkeypatch.setattr(main, "ding", lambda p: dings.append(p))
    monkeypatch.setattr(main, "_caption", lambda t: caps.append(t))
    main.deliver(Sp(), "what's the weather in Zurich", "Twelve degrees and cloudy.")
    main.deliver(Sp(), "open Safari", "Opening Safari.")
    main.deliver(Sp(), "open Fooapp", "I don't see that app.")
    main.deliver(Sp(), "open Safari", "ignored: shortcut idle")
    assert [k for _, k in said] == ["answer", "fail"]
    assert len(dings) == 1 and len(caps) == 3
