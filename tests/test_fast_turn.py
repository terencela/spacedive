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

    def RawOutputStream(self, samplerate, channels, dtype, callback, finished_callback, latency=None):  # noqa: N802
        sd = self
        sd.opened = {"samplerate": samplerate, "channels": channels, "dtype": dtype, "latency": latency}
        sd.closed = False

        class S:
            active = True

            def close(self):
                sd.closed = True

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


def _sine(seconds: float, rate: int = tts.STREAM_RATE) -> list[int]:
    """Never a zero sample: a silent sample in the output can only be padding, never the voice."""
    import math
    return [3000 + int(2000 * math.sin(2 * math.pi * 220 * i / rate)) for i in range(int(seconds * rate))]


def _pcm(samples: list[int]) -> bytes:
    import array
    return array.array("h", samples).tobytes()


def _samples(raw: bytes) -> list[int]:
    import array
    a = array.array("h")
    a.frombytes(raw[: len(raw) - len(raw) % 2])
    return list(a)


class _Feed:
    """The download, chunk by chunk, under the test's control (odd sizes, gaps)."""

    def __init__(self):
        import queue
        self.q = queue.Queue()

    def __iter__(self):
        while True:
            ch = self.q.get()
            if ch is None:
                return
            yield ch


def _settle(p, size: int) -> None:
    for _ in range(400):
        with p._lock:
            if len(p._buf) >= size:
                return
        time.sleep(0.001)
    raise AssertionError("feed not absorbed")


def _cb(p, frames: int = 512) -> tuple[bytes, bool]:
    out = bytearray(frames * 2)
    try:
        p._fill(out, frames, None, None)
    except FakeSD.CallbackStop:
        return bytes(out), True
    return bytes(out), False


def test_pcm_odd_chunks_with_jitter_play_byte_exact_after_prebuffer():
    import random
    rnd = random.Random(7)
    raw = _pcm(_sine(1.0))
    feed = _Feed()
    p = tts.PcmPlayback(iter(feed), raw[:3], output=FakeSD())  # odd first chunk
    pos, fed = 3, 3
    out, stopped, calls = bytearray(), False, 0
    while not stopped and calls < 2000:
        # the network: 0-3 odd-sized chunks per callback (jitter), always ahead of playback once started
        for _ in range(rnd.choice((0, 1, 2, 3))):
            if pos < len(raw):
                size = rnd.choice((1, 3, 77, 513, 1021, 2047))
                feed.q.put(raw[pos:pos + size])
                pos = min(len(raw), pos + size)
        if pos >= len(raw) and fed != -1:
            feed.q.put(None)
            fed = -1
        else:
            _settle(p, 0)
        time.sleep(0.002)
        chunk, stopped = _cb(p)
        calls += 1
        out += chunk
    assert stopped
    lead = len(out) - len(out.lstrip(b"\x00"))
    lead -= lead % 2
    body = bytes(out[lead:])
    assert body[: len(raw)] == raw  # byte for byte: aligned, nothing dropped, nothing inserted
    assert set(body[len(raw):]) <= {0}  # only end padding after the voice
    assert lead >= 0


def test_pcm_prebuffer_is_honoured():
    raw = _pcm(_sine(0.5))
    feed = _Feed()
    p = tts.PcmPlayback(iter(feed), b"", output=FakeSD())
    need = p._bytes(p.PREBUFFER)
    feed.q.put(raw[: need - 2])
    _settle(p, need - 2)
    for _ in range(5):
        assert _cb(p)[0] == bytes(1024)  # not enough yet: silence, nothing taken
    assert len(p._buf) == need - 2
    feed.q.put(raw[need - 2:need])
    _settle(p, need)
    chunk, _ = _cb(p)
    assert chunk == raw[:1024]


def test_pcm_underrun_pauses_and_stays_sample_aligned(monkeypatch):
    monkeypatch.setattr(tts.PcmPlayback, "FADE", 0.0)  # no ramps: every sample must come out unchanged
    s = _sine(0.6)
    raw = _pcm(s)
    feed = _Feed()
    p = tts.PcmPlayback(iter(feed), b"", output=FakeSD())
    need = p._bytes(p.PREBUFFER)
    feed.q.put(raw[:need + 1001])  # an odd byte count: a whole-sample boundary falls mid-buffer
    _settle(p, need + 1001)
    out = bytearray()
    for _ in range(12):  # drains past the end of what arrived: the download fell behind
        out += _cb(p)[0]
    assert p.underruns == 1
    assert len(p._buf) == 1  # the lone odd byte waits for its partner, never played alone
    gap = len(out)
    for _ in range(3):
        out += _cb(p)[0]
    assert out[gap:] == bytes(len(out) - gap)  # paused: silence, nothing dribbled out
    feed.q.put(raw[need + 1001:])
    feed.q.put(None)
    _settle(p, len(raw) - need - 1000)
    stopped = False
    while not stopped:
        chunk, stopped = _cb(p)
        out += chunk
    assert [x for x in _samples(bytes(out)) if x] == s  # every sample in order, none shifted by a byte


def test_pcm_terminate_fades_out_then_stops():
    raw = _pcm([20000] * 24000)
    sd = FakeSD()
    p = tts.PcmPlayback(iter([]), raw, output=sd)
    p._loaded.wait(1)
    _cb(p)
    p._stopping = True
    chunk, stopped = _cb(p)
    assert stopped
    vals = [x for x in _samples(chunk) if x]
    assert vals and vals == sorted(vals, reverse=True) and vals[-1] < 2000  # a ramp down to silence, no pop


def test_pcm_stream_settings_and_close():
    sd = FakeSD()
    p = tts.PcmPlayback(iter([]), _pcm(_sine(0.05)), output=sd).start()
    p.wait(2)
    assert sd.opened == {"samplerate": tts.STREAM_RATE, "channels": 1, "dtype": "int16",
                         "latency": tts.PcmPlayback.LATENCY}
    for _ in range(100):
        if sd.closed:
            break
        time.sleep(0.005)
    assert sd.closed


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
