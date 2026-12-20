"""The model that hears the hold (spacedive/voice/clip.py, spacedive/voice/stt.py, spacedive/speech_model.py): long clips get more
time, a refused key is not asked twice, the downloaded on-device model is used and multilingual by default, noise tags
never reach a command, "auto" means no fixed language. Fakes only: no microphone, no network, no whisper-server."""
from __future__ import annotations

import shutil
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from spacedive.voice import clip, stt

RATE = 16000


@pytest.fixture(autouse=True)
def _no_real_voice_key(monkeypatch):
    """A developer's own ElevenLabs key (in .env) would pick Scribe first; these tests are about the other models."""
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)


def tone(seconds: float, amp: float = 0.2) -> np.ndarray:
    t = np.arange(int(seconds * RATE)) / RATE
    return (amp * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def feed(rec: clip.ClipRecorder, samples: np.ndarray, block: int = 4096) -> None:
    for i in range(0, len(samples), block):
        rec.feed(samples[i:i + block], RATE)


# ------------------------------------------------------------------ 1. long clips get more time

def test_waits_grow_with_the_clip():
    assert clip.wait_for(0) == 2.5 and clip.wait_for(30) == pytest.approx(5.5) and clip.wait_for(300) == 10.0
    assert clip.hedge_after(0.5) == pytest.approx(1.225) and clip.hedge_after(30) == pytest.approx(2.7)
    assert clip.hedge_after(600) == clip.HEDGE_MAX_S


def test_a_long_clip_is_not_asked_twice_before_its_hedge():
    calls = []

    def fake(samples, rate):  # noqa: ANN001, ANN202
        calls.append(len(samples))
        time.sleep(1.6)  # longer than a short clip's 1.2 s hedge, shorter than a 30 s clip's 2.7 s
        return "a long command"

    rec = clip.ClipRecorder(fake, early=False)
    feed(rec, tone(30.0))
    assert rec.finish(clip.wait_for(rec.seconds())) == "a long command" and len(calls) == 1

    calls.clear()
    rec = clip.ClipRecorder(fake, early=False)
    feed(rec, tone(0.5))
    assert rec.finish(5.0) == "a long command" and len(calls) == 2  # a short clip is hedged as before


# ------------------------------------------------------------------ 2. why the model gave nothing

@pytest.mark.parametrize("status", [401, 402, 403])
def test_a_refused_key_is_kept_and_not_asked_again(status):
    calls = []

    def fake(samples, rate):  # noqa: ANN001, ANN202
        calls.append(1)
        raise clip.Refused(status)

    rec = clip.ClipRecorder(fake, early=False)
    feed(rec, tone(0.5))
    t0 = time.monotonic()
    assert rec.finish(3.0) is None
    assert time.monotonic() - t0 < 0.5 and len(calls) == 1  # straight to Apple's text
    assert rec.refused == status and str(status) in rec.last_error


def test_other_failures_are_kept_but_not_called_a_refusal():
    def fake(samples, rate):  # noqa: ANN001, ANN202
        raise RuntimeError("offline")

    rec = clip.ClipRecorder(fake, early=False)
    feed(rec, tone(0.5))
    assert rec.finish(1.5) is None and rec.refused == 0 and "offline" in rec.last_error


def test_an_http_error_from_openrouter_is_a_refusal(monkeypatch):
    from spacedive import local
    from spacedive.brain import llm

    monkeypatch.setattr(local, "enabled", lambda: False)
    monkeypatch.delenv("SPACEDIVE_STT", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setattr(clip, "_allowed", lambda url: None)

    class Client:
        def post(self, *a, **k):  # noqa: ANN002, ANN003, ANN202
            return type("R", (), {"status_code": 402})()

    monkeypatch.setattr(llm, "shared_client", lambda: Client())
    with pytest.raises(clip.Refused) as e:
        clip.transcribe(tone(0.5))
    assert e.value.status == 402


# ------------------------------------------------------------------ 9. the downloaded on-device model

@pytest.fixture
def no_keys(monkeypatch, tmp_path):
    from spacedive import config, local

    monkeypatch.setattr(local, "enabled", lambda: False)
    for k in ("SPACEDIVE_STT", "OPENROUTER_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "WHISPER_MODEL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(config, "WHISPER_MODEL", tmp_path / "ggml-base.en.bin")
    monkeypatch.setattr(clip, "_LOCAL", {"server": None, "ready": threading.Event(), "lock": threading.Lock(),
                                         "failed": False})
    monkeypatch.setattr(shutil, "which", lambda name: "/fake/whisper-server")
    return tmp_path


class FakeServer:
    started: list[Path] = []

    def __init__(self, model):  # noqa: ANN001
        self.model = model

    def start(self):  # noqa: ANN201
        FakeServer.started.append(self.model)

    def stop(self):  # noqa: ANN201
        pass


def test_the_default_model_is_multilingual(no_keys):
    from spacedive import speech_model

    assert speech_model.target().name == speech_model.DEFAULT == "ggml-small-q5_1.bin"
    assert ".en." not in speech_model.DEFAULT and speech_model.DEFAULT in speech_model.KNOWN


def test_without_the_model_file_there_is_no_local_model(no_keys):
    FakeServer.started = []
    assert clip.available(FakeServer) is False and FakeServer.started == []


def test_the_downloaded_model_is_started_once_when_picked(no_keys, monkeypatch):
    from spacedive import speech_model

    model = no_keys / speech_model.DEFAULT
    model.write_bytes(b"x")
    monkeypatch.setitem(speech_model.KNOWN, speech_model.DEFAULT, (1, "0" * 64))
    FakeServer.started = []
    assert clip.available(FakeServer) is True
    assert clip._LOCAL["ready"].wait(2) and FakeServer.started == [model]
    assert clip.available(FakeServer) is True and FakeServer.started == [model]  # not twice


def test_an_english_model_fetched_earlier_is_still_used(no_keys, monkeypatch):
    from spacedive import speech_model

    old = no_keys / "ggml-base.en.bin"
    old.write_bytes(b"x" * 10)
    assert speech_model.usable() is None  # not its full size yet: a part
    monkeypatch.setitem(speech_model.KNOWN, "ggml-base.en.bin", (10, "0" * 64))
    assert speech_model.usable() == old  # until the multilingual one is there
    (no_keys / speech_model.DEFAULT).write_bytes(b"y")
    monkeypatch.setitem(speech_model.KNOWN, speech_model.DEFAULT, (1, "0" * 64))
    assert speech_model.usable() == no_keys / speech_model.DEFAULT


def test_a_half_downloaded_model_is_not_used(no_keys, monkeypatch):
    from spacedive import speech_model

    (no_keys / speech_model.DEFAULT).write_bytes(b"x" * 10)  # KNOWN says 190 MB
    assert speech_model.usable() is None and clip.available(FakeServer) is False


def test_holds_before_the_server_is_up_fall_back(no_keys, monkeypatch):
    monkeypatch.setattr(clip, "choice", lambda: ("whisper-local", "http://127.0.0.1:1"))
    clip._LOCAL["server"] = FakeServer(Path("m.bin"))
    with pytest.raises(clip.Unavailable):
        clip.transcribe(tone(0.5))


def test_a_server_that_fails_to_start_is_not_retried_every_hold(no_keys, monkeypatch):
    from spacedive import speech_model

    (no_keys / speech_model.DEFAULT).write_bytes(b"x")
    monkeypatch.setitem(speech_model.KNOWN, speech_model.DEFAULT, (1, "0" * 64))

    class Broken(FakeServer):
        def start(self):  # noqa: ANN201
            raise SystemExit("whisper-server failed to start")

    assert clip.available(Broken) is True
    for _ in range(100):
        if clip._LOCAL["failed"]:
            break
        time.sleep(0.01)
    assert clip.available(Broken) is False


# ------------------------------------------------------------------ 11. noise tags on the whisper path

@pytest.mark.parametrize("raw, want", [("(coughing)", ""), ("[BLANK_AUDIO]", ""), ("(coughing) open Safari", "open Safari"),
                                       ("♪ open Spotify ♪", "open Spotify"), (" Thank you. ", "")])
def test_whisper_server_text_is_cleaned(raw, want, monkeypatch):
    ws = stt.WhisperServer(port=1, model=Path("/x/ggml-small-q5_1.bin"))

    class R:
        def raise_for_status(self):  # noqa: ANN201
            pass

        def json(self):  # noqa: ANN201
            return {"text": raw}

    monkeypatch.setattr(ws.http, "post", lambda *a, **k: R())
    assert ws.transcribe(tone(0.3)) == want


def test_the_server_runs_and_names_its_own_model(monkeypatch, tmp_path):
    model = tmp_path / "ggml-small-q5_1.bin"
    model.write_bytes(b"x")
    started = []
    monkeypatch.setattr(stt.shutil, "which", lambda name: "/fake/whisper-server")
    monkeypatch.setattr(stt.subprocess, "Popen", lambda args, **kw: started.append(args) or type("P", (), {"poll": lambda s: None})())
    ws = stt.WhisperServer(port=1, model=model)
    alive = iter([False, True])
    monkeypatch.setattr(ws, "_alive", lambda: next(alive, True))
    monkeypatch.setattr(ws, "_warm_up", lambda: None)
    ws.start()
    assert started[0][started[0].index("-m") + 1] == str(model)
    assert stt._whisper_language(model) != "en"  # a multilingual model is never forced to English
    assert stt._whisper_language(Path("/x/ggml-base.en.bin")) == "en"


# ------------------------------------------------------------------ 12. "auto" listens without a fixed language

@pytest.mark.parametrize("value", ["auto", "Auto", "detect"])
def test_auto_listen_locale_is_no_locale(value, monkeypatch):
    from spacedive import lang

    monkeypatch.setenv("SPACEDIVE_LISTEN_LOCALE", value)
    assert lang.listen_tag() is None
    assert stt._whisper_language(Path("/x/ggml-small-q5_1.bin")) == "auto"  # Whisper hears the language


def test_a_real_listen_locale_is_kept(monkeypatch):
    from spacedive import lang

    monkeypatch.setenv("SPACEDIVE_LISTEN_LOCALE", "de-CH")
    assert lang.listen_tag() == "de-CH" and stt._whisper_language(Path("/x/ggml-small-q5_1.bin")) == "de"


# ------------------------------------------------------------------ 13. always-on: a long sentence stays one

def test_always_on_keeps_a_20_second_sentence_whole():
    audio = pytest.importorskip("spacedive.voice.audio")
    assert audio.VADConfig().max_speech_ms == 20000
