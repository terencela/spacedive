"""Key up to first audio: the quick reply starts on the early words while the key is held (reused when the final
words match, redone when they don't), the reply model falls back when the fast one fails, and ElevenLabs audio plays
while it still downloads."""
from __future__ import annotations

import threading
import time

import numpy as np
import pytest

from spacedive import lang
from spacedive.modes import quick
from spacedive.voice import clip, tts


@pytest.fixture(autouse=True)
def _fresh():
    quick.clear()
    yield
    quick.clear()


def counting(answers):
    calls = []

    def stream(system, user):
        calls.append((system, user))
        yield answers.get(user.split("Just said: ")[-1], "TASK")

    return calls, stream


def test_early_words_start_the_reply_and_the_final_reuses_it(monkeypatch):
    calls, stream = counting({"What is Control Space?": "ANSWER: The talk key."})
    monkeypatch.setattr(quick, "default_stream", stream)
    assert quick.early("What is Control Space?") is not None  # key still held
    lang.heard("What is Control Space?")
    quick.start("What is Control Space?")  # key up, same words: the call in flight
    r = quick.decide("What is Control Space?")
    assert r.text == "The talk key." and len(calls) == 1


def test_other_final_words_cancel_and_redo(monkeypatch):
    calls, stream = counting({"What is Control": "ANSWER: Half.", "What is Control Space, really?": "ANSWER: Whole."})
    monkeypatch.setattr(quick, "default_stream", stream)
    first = quick.early("What is Control")
    lang.heard("What is Control Space, really?")
    quick.start("What is Control Space, really?")
    assert first.cancelled
    assert quick.decide("What is Control Space, really?").text == "Whole."
    assert len(calls) == 2


def test_early_call_in_another_language_is_redone(monkeypatch):
    calls, stream = counting({"Was ist das?": "ANSWER: Das ist die Sprechtaste."})
    monkeypatch.setattr(quick, "default_stream", stream)
    lang.heard("Open Safari")  # English in use
    c = quick.early("Was ist das?")
    assert c.lang == "de" and "Swiss Standard German" in calls[0][0]
    lang.heard("Was ist das?")
    assert quick.decide("Was ist das?").text == "Das ist die Sprechtaste." and len(calls) == 1


def test_early_ignores_commands():
    assert quick.early("Open Safari and go to google.com") is None


def test_clip_recorder_hands_the_early_words_over():
    got = []
    rec = clip.ClipRecorder(transcriber=lambda s, r: "What is Control Space?")
    rec.on_early = got.append
    rate = 16000
    voice = (0.3 * np.sin(np.arange(rate // 2) / 5)).astype(np.float32)
    rec.feed(voice, rate)
    rec.feed(np.zeros(int(rate * 0.3), np.float32), rate)  # a pause while the key is still held
    deadline = time.monotonic() + 2
    while not got and time.monotonic() < deadline:
        time.sleep(0.01)
    assert got == ["What is Control Space?"]
    assert rec.finish(2.0) == "What is Control Space?" and rec.used_early


def test_fast_model_failure_asks_the_fallback(monkeypatch):
    tried = []

    def once(system, user, model):
        tried.append(model)
        if model == quick.MODEL:
            raise RuntimeError("provider down")
        yield "ANSWER: Fine."

    monkeypatch.setattr(quick, "_openrouter_once", once)
    assert "".join(quick._openrouter_stream("s", "u")) == "ANSWER: Fine."
    assert tried == [quick.MODEL, quick.FALLBACK_MODEL]


# ------------------------------------------------------------------ the voice plays while it downloads

class FakeSD:
    class CallbackStop(Exception):
        pass

    def __init__(self):
        self.played = bytearray()

    def RawOutputStream(self, samplerate, channels, dtype, callback, finished_callback):  # noqa: N802
        sd = self

        class S:
            def start(self):
                def run():
                    while True:
                        out = bytearray(8)
                        try:
                            callback(out, 4, None, None)
                        except FakeSD.CallbackStop:
                            sd.played += out
                            break
                        sd.played += out
                        time.sleep(0.001)
                    finished_callback()
                self.t = threading.Thread(target=run, daemon=True)
                self.t.start()

            def abort(self):
                pass

        return S()


def test_pcm_plays_what_arrives_and_finishes():
    gate = threading.Event()

    def chunks():
        yield b"\x01\x02\x03\x04"
        gate.wait(1)
        yield b"\x05\x06"

    sd = FakeSD()
    p = tts.PcmPlayback(chunks(), b"\x00\x00", output=sd)
    assert p.poll() is None
    p.start()
    time.sleep(0.02)
    assert p.poll() is None  # still downloading: still playing (silence fills the gap)
    gate.set()
    p.wait(2)
    assert p.poll() == 0
    data = bytes(sd.played).replace(b"\x00", b"")
    assert data == b"\x01\x02\x03\x04\x05\x06"


def test_pcm_terminate_stops_at_once():
    def endless():
        while True:
            yield b"\x01\x00"
            time.sleep(0.005)

    p = tts.PcmPlayback(endless(), b"\x01\x00", output=FakeSD()).start()
    p.terminate()
    assert p.poll() == 0


def test_streamed_sentence_used_only_for_elevenlabs(monkeypatch):
    sp = tts.Speaker.__new__(tts.Speaker)
    sp.engines = ["say"]
    sp.__dict__["_rests_"] = {}
    monkeypatch.setattr(sp, "resting", lambda e: False, raising=False)
    assert sp._stream_first("Hi there.", "en") is None


def test_stream_switch(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_TTS_STREAM", "off")
    assert not tts.stream_enabled()


def test_a_slow_streamed_voice_gives_up_within_the_cloud_timeout(monkeypatch):
    """No first bytes in time: counted as a failed sentence and the next voice speaks it, without a second wait."""
    import httpx

    monkeypatch.setattr(tts, "CLOUD_TIMEOUT", 0.1)
    monkeypatch.setattr(tts, "ELEVEN_KEY", "xi-key")
    monkeypatch.setattr(tts, "stream_enabled", lambda: True)
    sp = tts.Speaker(enabled=False, engine="elevenlabs")

    def slow(req):
        time.sleep(1.0)
        return httpx.Response(200, content=b"\x00\x01" * 100)

    sp.http = httpx.Client(transport=httpx.MockTransport(slow))
    rendered = []
    monkeypatch.setattr(sp, "render", lambda text, lang, to_file=False, skip=(): rendered.append(skip) or ("say", None))
    t0 = time.perf_counter()
    assert sp._stream_first("Hello there.", "en") == "failed"
    assert time.perf_counter() - t0 < 0.6  # CLOUD_TIMEOUT + 0.25, never the slow host's full second
    monkeypatch.setattr(sp, "_stream_first", lambda text, lang: "failed")
    monkeypatch.setattr(tts, "say_voice_for", lambda text, lang=None: "Samantha")
    sp.clip("Hello there.", "en")
    assert rendered == [("elevenlabs",)]  # the file path does not wait on the same host again


def test_a_refused_streamed_voice_is_counted_and_skipped(monkeypatch):
    import httpx

    monkeypatch.setattr(tts, "ELEVEN_KEY", "xi-key")
    monkeypatch.setattr(tts, "stream_enabled", lambda: True)
    sp = tts.Speaker(enabled=False, engine="elevenlabs")
    sp.http = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(401, content=b"no")))
    assert sp._stream_first("Hello there.", "en") == "failed"
    assert "elevenlabs" in sp.failed  # a refused key: off for the session, like the file path
