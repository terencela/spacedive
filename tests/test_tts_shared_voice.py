"""One shared voice, Stop while the audio is being made, one retry on a cloud hiccup, setup errors told once,
echo check, ElevenLabs voice list, reply language per reply."""
from __future__ import annotations

import threading
import time

import httpx
import pytest

from spacedive import lang
from spacedive.voice import tts


class FakeProc:
    def __init__(self, *a, **k):
        self.done = False

    def poll(self):
        return 0 if self.done else None

    def terminate(self):
        self.done = True

    def wait(self):
        self.done = True


@pytest.fixture
def speaker(tmp_path, monkeypatch):
    monkeypatch.setattr(tts, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(tts, "_local", lambda: False)
    monkeypatch.setenv("SPACEDIVE_TALK", "answers")
    s = tts.Speaker(engine="say")
    s.http = httpx.Client()
    return s


def _quick_procs(monkeypatch):
    procs = []

    def popen(*a, **k):
        p = FakeProc()
        p.done = True
        procs.append(p)
        return p

    monkeypatch.setattr(tts.subprocess, "Popen", popen)
    return procs


# R1 ---------------------------------------------------------------------------------------------------------------

def test_guide_and_suggestions_speak_on_the_shared_speaker(monkeypatch):
    said = []

    class Fake:
        def say(self, text, wait=False, lang=None, kind="answer"):
            said.append((text, kind))
            return 1.0

    monkeypatch.setattr(tts, "_default", None)
    tts.set_default(Fake())
    try:
        from spacedive.modes import guide

        guide.speak("Click Save.")
    finally:
        tts.set_default(None)
    assert ("Click Save.", "answer") in said


# R2 ---------------------------------------------------------------------------------------------------------------

def test_stop_while_the_audio_is_being_made_drops_the_reply(speaker, monkeypatch):
    gate, entered = threading.Event(), threading.Event()
    played = []

    def slow_clip(text, lang):
        entered.set()
        gate.wait(2)
        return tts.Clip("say", None, "Daniel (Premium)", text)

    monkeypatch.setattr(speaker, "clip", slow_clip)
    monkeypatch.setattr(speaker, "_play", lambda c, gen=None: played.append(c) or True)
    t = threading.Thread(target=speaker.say, args=("Your meeting is at two.",))
    t.start()
    assert entered.wait(2)
    assert speaker.speaking() is True  # Esc sees "talking" while the first sentence is made
    speaker.interrupt()
    assert speaker.speaking() is False
    gate.set()
    t.join(2)
    assert played == []


# R3 / R4 ----------------------------------------------------------------------------------------------------------

def _eleven(speaker, monkeypatch, statuses):
    calls = []

    def handler(request):
        calls.append(request)
        code = statuses[min(len(calls) - 1, len(statuses) - 1)]
        return httpx.Response(code, content=b"ID3audio" if code == 200 else b"")

    speaker.http = httpx.Client(transport=httpx.MockTransport(handler))
    speaker.engines = ["elevenlabs", "say"]
    monkeypatch.setattr(tts, "_tell_user", lambda *a: None)
    return calls


def test_one_cloud_hiccup_is_tried_again(speaker, monkeypatch):
    calls = _eleven(speaker, monkeypatch, [429, 200])
    engine, path = speaker.render("Hello there, unique 429 line.", "en")
    assert engine == "elevenlabs" and path is not None and len(calls) == 2
    assert "elevenlabs" not in speaker.failed


def test_server_error_is_tried_again(speaker, monkeypatch):
    calls = _eleven(speaker, monkeypatch, [503, 200])
    assert speaker.render("Hello there, unique 503 line.", "en")[0] == "elevenlabs" and len(calls) == 2


def test_refused_key_is_not_retried_and_turns_the_voice_off(speaker, monkeypatch):
    calls = _eleven(speaker, monkeypatch, [401])
    assert speaker.render("Hello there, unique 401 line.", "en") == ("say", None)
    assert len(calls) == 1 and "elevenlabs" in speaker.failed


def test_unknown_voice_id_is_a_setup_error(speaker, monkeypatch):
    calls = _eleven(speaker, monkeypatch, [404])
    speaker.render("Hello there, unique 404 line.", "en")
    assert len(calls) == 1 and "elevenlabs" in speaker.failed


def test_a_bad_voice_id_keeps_elevenlabs_out(monkeypatch):
    monkeypatch.setattr(tts, "ELEVEN_KEY", "k")
    monkeypatch.setattr(tts, "_local", lambda: False)
    monkeypatch.setattr(tts, "ELEVEN_VOICE", "../x")
    assert "elevenlabs" not in tts.chain("auto")
    monkeypatch.setattr(tts, "ELEVEN_VOICE", "JBFqnCBsd6RMkjVDRZzb")
    assert tts.chain("auto")[0] == "elevenlabs"


# R5 ---------------------------------------------------------------------------------------------------------------

def test_the_user_is_told_once_when_the_key_is_refused(speaker, monkeypatch):
    told = []
    monkeypatch.setattr("spacedive.pointer.buddy.notice", lambda text: told.append(text) or True)
    monkeypatch.setattr(tts, "_TOLD", set())
    err = httpx.HTTPStatusError("no", request=httpx.Request("POST", "https://x"), response=httpx.Response(401))
    speaker.engines = ["elevenlabs", "say"]
    speaker.mark_failed("elevenlabs", "failed", err)
    speaker.mark_failed("elevenlabs", "failed", err)
    other = tts.Speaker(engine="say")
    other.engines = ["elevenlabs", "say"]
    other.mark_failed("elevenlabs", "failed", err)
    assert len(told) == 1 and "ElevenLabs" in told[0]


# R7 / R11 ---------------------------------------------------------------------------------------------------------

def test_echo_of_our_own_reply_is_spotted(speaker, monkeypatch):
    _quick_procs(monkeypatch)
    idle = threading.Event()
    speaker.on_idle = idle.set
    monkeypatch.setattr(speaker, "clip", lambda text, lang: tts.Clip("say", None, "Daniel (Premium)", text))
    speaker.say("Hi Alex, this is Spacedive.")
    assert idle.wait(2)  # on_idle: the reply finished on its own
    later = time.monotonic() + 5
    assert speaker.is_echo("hi alex this is spacedive", now=later)
    assert speaker.is_echo("this is Spacedive", now=later)
    assert not speaker.is_echo("open safari", now=later)
    assert speaker.is_echo("open safari", now=speaker.spoke_until + 0.5)  # just after it stopped


# R21 --------------------------------------------------------------------------------------------------------------

def test_voice_list_follows_pages_and_sorts_by_name():
    pages = {None: {"voices": [{"voice_id": "b1", "name": "Zoe"}, {"voice_id": "bad/id", "name": "X"}],
                    "has_more": True, "next_page_token": "p2"},
             "p2": {"voices": [{"voice_id": "a1", "name": "Adam"}], "has_more": True, "next_page_token": "p2"}}
    seen = []

    def handler(request):
        tok = request.url.params.get("next_page_token")
        seen.append(tok)
        assert request.url.params.get("page_size") == "100"
        return httpx.Response(200, json=pages[tok])

    got = tts.voices("k", client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert got == [{"id": "a1", "name": "Adam"}, {"id": "b1", "name": "Zoe"}]
    assert seen == [None, "p2"]  # a repeated token stops the paging


def test_voice_list_without_key_is_empty(monkeypatch):
    monkeypatch.setattr(tts, "ELEVEN_KEY", "")
    assert tts.voices() == []


# R22 --------------------------------------------------------------------------------------------------------------

def test_each_reply_is_spoken_in_its_own_language(monkeypatch):
    monkeypatch.setattr(lang, "current", lambda: "de")
    assert lang.reply_lang("Your meeting with Anna starts at noon and lasts an hour.") == "en"
    assert lang.reply_lang("Der Button heisst Submit and Continue.") == "de"
    assert lang.reply_lang("Done.") == "de"
    got = {}

    class Fake:
        def say(self, text, lang=None, **kw):
            got["lang"] = lang

    lang.speak(Fake(), "Your meeting with Anna starts at noon and lasts an hour.")
    assert got["lang"] == "en"
