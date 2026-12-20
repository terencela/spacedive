"""The 20 Dec 23:26 turn, replayed from the log: "What can you see on the screen?" (partials "Well can you sit …"),
quick: screen, one reply. It must be heard once, in the ElevenLabs voice, in English even in a German session; the
Mac voice only on a real failure (logged), then with the reply's language and straight quotes; a partial never
speaks. No mic, no audio device, no screen: TTS host, audio output and processes are fakes."""
from __future__ import annotations

import json
import threading
import time
import types

import httpx
import pytest

from spacedive import lang, prep
from spacedive.brain.brain import Plan
from spacedive.voice import tts
from spacedive.voice.partials import PartialController

REPLY = ("Safari is open to Facebook’s home feed. You can see the navigation and stories, a post by AJ Cassata, "
         "and ads for an AI agents replay and an AI concierge guide.")
HEARD = "What can you see on the screen?"


class FakeSD:
    class CallbackStop(Exception):
        pass

    def __init__(self):
        self.streams = 0

    def RawOutputStream(self, samplerate, channels, dtype, callback, finished_callback, latency=None):  # noqa: N802
        sd = self

        class S:
            def start(self):
                sd.streams += 1

                def run():
                    while True:
                        out = bytearray(64)
                        try:
                            callback(out, 32, None, None)
                        except FakeSD.CallbackStop:
                            break
                        time.sleep(0.001)
                    finished_callback()

                threading.Thread(target=run, daemon=True).start()

            def abort(self):
                pass

            def stop(self):
                pass

            def close(self):
                pass

        return S()


class FakeProc:
    def __init__(self, args):
        self.args = args
        self.done = False

    def poll(self):
        return 0 if self.done else None

    def terminate(self):
        self.done = True

    def wait(self, timeout=None):
        self.done = True
        return 0


@pytest.fixture
def rig(monkeypatch, tmp_path):
    """A Speaker with ElevenLabs first (fake host), a fake audio output, and every `say`/`afplay` recorded."""
    monkeypatch.setattr(tts, "ELEVEN_KEY", "xi-test")
    monkeypatch.setattr(tts, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(tts, "stream_enabled", lambda: True)
    monkeypatch.setattr(tts, "_local", lambda: False)
    monkeypatch.setattr(tts, "eleven_voice_ok", lambda *a, **k: True, raising=False)
    sd = FakeSD()
    monkeypatch.setattr(tts, "_sd", lambda: sd)
    procs: list[FakeProc] = []
    monkeypatch.setattr(tts.subprocess, "Popen", lambda args, **k: procs.append(FakeProc(args)) or procs[-1])
    monkeypatch.setattr(tts, "say_voice_for_lang", lambda code: {"en": "Daniel", "de": "Anna"}.get(code))
    from spacedive.voice import talk

    monkeypatch.setattr(talk, "allowed", lambda kind: True)
    monkeypatch.setattr(talk, "say_voice_ok", lambda voice: True)
    warns: list[str] = []
    monkeypatch.setattr(tts.applog, "warn", lambda area, msg, *a, **k: warns.append(msg))
    requests: list[dict] = []
    status = {"code": 200}

    def host(req):
        requests.append({"url": str(req.url), "body": json.loads(req.content or b"{}")})
        if status["code"] != 200:
            return httpx.Response(status["code"], content=b"down")
        return httpx.Response(200, content=b"\x01\x00" * 400)

    sp = tts.Speaker(enabled=False, engine="elevenlabs")
    sp.enabled = True
    sp.http = httpx.Client(transport=httpx.MockTransport(host))
    assert sp.engines == ["elevenlabs", "say"]
    return types.SimpleNamespace(sp=sp, sd=sd, procs=procs, requests=requests, status=status, warns=warns)


def _says(procs):
    return [p.args for p in procs if p.args and p.args[0] == "say"]


def _settle(sp):
    deadline = time.monotonic() + 3
    while sp._pipe is not None and sp._pipe.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)


# ------------------------------------------------------------------ 1. the ElevenLabs voice speaks the reply


def test_a_whole_reply_streamed_from_elevenlabs_is_never_swapped_for_say(rig):
    """The bug: a streamed sentence has no file, and `say` took over the whole reply (log: "(say)", no failure)."""
    assert rig.sp.say(REPLY, lang="en") > 0
    _settle(rig.sp)
    assert _says(rig.procs) == []
    assert rig.sp.last_engine == "elevenlabs"
    assert rig.sd.streams >= 1
    assert not rig.warns


def test_the_streamed_quick_answer_uses_elevenlabs_too(rig):
    assert rig.sp.say_stream(iter([REPLY[:40], REPLY[40:]]), lang="en") > 0
    _settle(rig.sp)
    assert _says(rig.procs) == [] and rig.sp.last_engine == "elevenlabs"


# ------------------------------------------------------------------ 2. the voice follows the reply's language


def test_english_reply_in_a_german_session_is_read_in_english_on_every_path(rig, monkeypatch):
    lang.heard("Was kannst du auf dem Bildschirm sehen?")
    assert lang.current() == "de"
    rig.sp.say(REPLY, lang="de")  # a caller that passes the session language
    rig.sp.say_stream(iter([REPLY]), lang="de")  # the quick answer passes lang.current()
    lang.speak(rig.sp, REPLY)  # deliver()
    _settle(rig.sp)
    codes = {r["body"].get("language_code") for r in rig.requests}
    assert codes == {"en"}, codes
    # `say` live, after a real failure
    rig.status["code"] = 500
    rig.sp.say("You can see the navigation and stories.", lang="de")
    _settle(rig.sp)
    assert _says(rig.procs) and all(a[2] == "Daniel" for a in _says(rig.procs))
    # `say` to a file (voice test)
    voices = []
    monkeypatch.setattr(tts, "say_synthesize", lambda text, path, voice, rate: voices.append(voice) or path)
    sp = tts.Speaker(enabled=False, engine="say")
    sp.render(REPLY, tts.spoken_lang(REPLY, "de"), to_file=True)
    assert voices == ["Daniel"]


def test_german_reply_keeps_the_german_voice(rig):
    lang.heard("What can you see?")
    rig.sp.say("Safari ist auf der Startseite von Facebook geöffnet, du siehst die Navigation.", lang="en")
    _settle(rig.sp)
    assert {r["body"].get("language_code") for r in rig.requests} == {"de"}


# ------------------------------------------------------------------ 3. `say` only on a real failure, logged


def test_say_speaks_only_after_a_real_failure_and_says_why(rig):
    rig.status["code"] = 503
    rig.sp.say(REPLY, lang="en")
    _settle(rig.sp)
    said = _says(rig.procs)
    assert said, "the reply is still heard"
    voice, text = said[0][2], said[0][-1]
    assert voice == "Daniel"  # never an empty name (that is the system voice, any language)
    assert "’" not in text and "Facebook's" in text
    assert any("Mac voice" in w for w in rig.warns)


def test_a_say_clip_never_gets_an_empty_voice(rig):
    c = tts.Clip("say", None, "", "Facebook’s home feed.")
    assert rig.sp._play(c)
    assert rig.procs[-1].args[:3] == ["say", "-v", "Daniel"]


# ------------------------------------------------------------------ 4. one reply per turn, never on top


def test_a_newer_reply_stops_the_older_one_first(rig):
    rig.status["code"] = 500  # `say` processes make the overlap visible
    rig.sp.say("First answer here.", lang="en")
    first = _says(rig.procs)[-1]
    rig.sp.say("Second answer here.", lang="en")
    _settle(rig.sp)
    procs = [p for p in rig.procs if p.args[0] == "say"]
    assert procs[0].args == first and procs[0].done  # stopped before the second one played
    assert sum(1 for p in procs if not p.done) <= 1


def test_the_same_turn_delivered_twice_is_spoken_once(monkeypatch, capsys):
    from spacedive import main

    said = []
    speaker = types.SimpleNamespace(say=lambda text, **kw: said.append(text) or 2.0)
    monkeypatch.setattr(main, "FEEDBACK", "voice")
    monkeypatch.setattr(main, "_caption", lambda line: None)
    monkeypatch.setattr(main, "keep_caption", lambda *a: False)
    monkeypatch.setattr(main, "ding", lambda *a: None)
    monkeypatch.setattr(main, "flavor", lambda r: r)
    main._DELIVERED[0] = ("", "", 0.0)
    main.deliver(speaker, HEARD, REPLY)
    main.deliver(speaker, HEARD, REPLY)  # a second path of the same turn
    assert said == [REPLY]
    out = capsys.readouterr().out
    assert out.count("◀") == 1
    main.deliver(speaker, "say that again", REPLY)  # a new turn may repeat the answer
    assert len(said) == 2


def test_the_final_from_the_partials_path_shows_one_reply_line(monkeypatch, capsys):
    """Log: `◀ <answer>` then `◀ early task: <answer>`. The final's reply is printed by deliver() only."""
    from spacedive import main

    said = []
    speaker = types.SimpleNamespace(say=lambda text, **kw: said.append(text) or 2.0)
    monkeypatch.setattr(main, "FEEDBACK", "voice")
    monkeypatch.setattr(main, "_caption", lambda line: None)
    monkeypatch.setattr(main, "keep_caption", lambda *a: False)
    monkeypatch.setattr(main, "ding", lambda *a: None)
    monkeypatch.setattr(main, "flavor", lambda r: r)
    main._DELIVERED[0] = ("", "", 0.0)

    def exec_plan(plan):
        main.deliver(speaker, plan.utterance, REPLY)
        return REPLY

    brain = types.SimpleNamespace(evaluate=lambda text: Plan(utterance=text, action="task", confidence=0.64,
                                                            args={"addressed": 0.18}, answers={"complete": {"noul": 1}}))
    ctrl = PartialController(brain, exec_plan, debounce_ms=0, partials_act=False)
    ctrl.handle_transcript(HEARD, final=True)
    ctrl.wait_until_idle(timeout_s=3)
    out = capsys.readouterr().out
    assert said == [REPLY]
    assert out.count("◀") == 1 and "early task" not in out


# ------------------------------------------------------------------ 5. partials never speak


def test_partials_only_prepare_and_never_reach_the_reply(monkeypatch):
    executed, prepared = [], []
    brain = types.SimpleNamespace(evaluate=lambda text: Plan(utterance=text, action="task", confidence=0.9,
                                                            args={"addressed": 0.9}, answers={"complete": {"noul": 1}}))
    ctrl = PartialController(brain, lambda plan: executed.append(plan.utterance) or "spoken!", debounce_ms=0,
                             prepare=prepared.append, partials_act=False)
    for t in ("Well", "What can", "What can you", "Well can you sit", "Well can you sit on the screen"):
        ctrl.handle_transcript(t, final=False)
        ctrl.wait_until_idle(timeout_s=2)
    assert executed == [] and ctrl.history == []
    assert prepared  # read-only warm-up only


def test_a_prepared_partial_is_never_used_for_a_different_final():
    prep.clear()
    try:
        prep.start("Well can you sit", decide_route=lambda t: "ignore", observe=dict, choose=lambda s, g: {},
                   background=False)
        assert prep.route_for(HEARD) is None
        assert prep.seed_for(HEARD, {"fingerprint": "x"}) is None
    finally:
        prep.clear()


@pytest.mark.parametrize("text,hint,expect", [
    (REPLY, "de", "en"),  # the 23:26 reply with a stale German session
    ("Safari ist auf der Startseite von Facebook geöffnet.", "en", "de"),
    ("Done.", "de", "en"),  # unclear text: English, never the Mac's locale or a past German turn
    ("Done.", None, "en"),
])
def test_the_voice_language_comes_from_the_reply_text(text, hint, expect):
    assert tts.spoken_lang(text, hint) == expect


def test_unclear_text_follows_only_a_clearly_german_utterance_just_heard():
    lang.heard("Was kannst du auf dem Bildschirm sehen?")
    assert tts.spoken_lang("Done.", "en") == "de"
    assert tts.spoken_lang(REPLY, "de") == "en"
    lang.heard("What can you see on the screen?")
    assert tts.spoken_lang("Done.", "de") == "en"


def test_an_unclear_utterance_after_a_german_turn_is_answered_in_english():
    lang.heard("Was kannst du auf dem Bildschirm sehen?")
    assert lang.current() == "de"
    assert lang.heard("Spotify") == "en"  # no clear signal: English, the German turn does not stick
    assert lang.t("Erledigt.", "Done.") == "Done."
    assert tts.spoken_lang("Done.", lang.current()) == "en"


def test_a_german_yes_keeps_the_german_conversation():
    lang.heard("Soll ich die Mail senden?")
    assert lang.heard("ja") == "de"
