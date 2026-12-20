"""Hold to talk, whole clip (spacedive/voice/clip.py) and the key-up choice in AppleLiveSpeech. No microphone, no network:
speech comes from `say -o` WAVs (macOS) or synthetic tones, the model is a fake."""
from __future__ import annotations

import shutil
import subprocess
import threading
import time
import wave

import numpy as np
import pytest

from spacedive.voice import clip

RATE = 16000


def tone(seconds: float, amp: float = 0.2, rate: int = RATE) -> np.ndarray:
    t = np.arange(int(seconds * rate)) / rate
    return (amp * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def quiet(seconds: float, rate: int = RATE) -> np.ndarray:
    return np.zeros(int(seconds * rate), np.float32)


def feed(rec: clip.ClipRecorder, samples: np.ndarray, rate: int = RATE, block: int = 1024) -> None:
    for i in range(0, len(samples), block):
        rec.feed(samples[i:i + block], rate)


def say_wav(tmp_path, text: str, voice: str) -> tuple[np.ndarray, int]:
    if not shutil.which("say"):
        pytest.skip("macOS say not available")
    out = tmp_path / "s.wav"
    r = subprocess.run(["say", "-v", voice, "--data-format=LEI16@16000", "-o", str(out), text], capture_output=True)
    if r.returncode != 0:
        pytest.skip(f"voice {voice} not installed")
    with wave.open(str(out)) as w:
        pcm = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768
        return pcm, w.getframerate()


# ------------------------------------------------------------------ before anything is sent

def test_silence_is_not_speech_and_is_never_sent(monkeypatch):
    assert not clip.heard_speech(quiet(2.0))
    assert clip.heard_speech(np.concatenate([quiet(1.0), tone(0.1)]))

    def boom():  # noqa: ANN202
        raise AssertionError("a silent clip must not reach a model")

    monkeypatch.setattr(clip, "choice", boom)
    assert clip.transcribe(quiet(1.5)) == ""


@pytest.mark.parametrize("raw, want", [
    ("[BLANK_AUDIO]", ""), ("(coughs)", ""), ("♪ ♪", ""), ("Thank you.", ""), ('"Go to linkedin.com"', "Go to linkedin.com"),
    ("  Öffne   Safari  ", "Öffne Safari"), ("(music) open Spotify", "open Spotify"),
])
def test_clean_keeps_only_the_words(raw, want):
    assert clip.clean(raw) == want


def test_resample_and_wav():
    s = tone(1.0, rate=48000)
    r = clip.resample(s, 48000)
    assert abs(len(r) - RATE) <= 1
    wav = clip.wav16(r)
    assert wav[:4] == b"RIFF" and len(wav) > 2 * RATE


# ------------------------------------------------------------------ which model

def test_choice_order(monkeypatch):
    from spacedive import local

    monkeypatch.setattr(local, "enabled", lambda: False)
    monkeypatch.delenv("SPACEDIVE_STT", raising=False)
    monkeypatch.setenv("ELEVENLABS_API_KEY", "el-test")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    assert clip.choice() == ("elevenlabs", clip.SCRIBE_MODEL)  # Scribe first when the voice key is there
    monkeypatch.delenv("ELEVENLABS_API_KEY")
    assert clip.choice() == ("openrouter", clip.OPENROUTER_MODEL)
    monkeypatch.delenv("OPENROUTER_API_KEY")
    monkeypatch.setenv("GEMINI_API_KEY", "g-test")
    assert clip.choice() == ("gemini", clip.GEMINI_MODEL)
    monkeypatch.delenv("GEMINI_API_KEY")
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    assert clip.choice()[0] == "whisper-local"
    monkeypatch.setenv("SPACEDIVE_STT", "off")
    with pytest.raises(clip.Unavailable):
        clip.choice()


def test_local_mode_never_sends_the_voice_out(monkeypatch):
    from spacedive import local

    monkeypatch.setattr(local, "enabled", lambda: True)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("SPACEDIVE_STT", "openrouter:google/gemini-3.1-flash-lite")
    vendor, url = clip.choice()
    assert vendor == "whisper-local" and url.startswith("http://127.0.0.1:")


def test_openrouter_request_carries_audio_hints_and_no_key_in_body(monkeypatch):
    from spacedive import local
    from spacedive.brain import llm

    monkeypatch.setattr(local, "enabled", lambda: False)
    monkeypatch.delenv("SPACEDIVE_STT", raising=False)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-secret")
    sent = {}

    class Resp:
        status_code = 200

        def json(self):  # noqa: ANN202
            return {"choices": [{"message": {"content": "Go to linkedin.com/in/annameier"}}]}

    class Client:
        def post(self, url, json=None, timeout=None, headers=None):  # noqa: ANN001, ANN202, A002
            sent.update(url=url, body=json, headers=headers)
            return Resp()

    monkeypatch.setattr(llm, "shared_client", lambda: Client())
    monkeypatch.setattr(clip, "_allowed", lambda url: None)
    out = clip.transcribe(np.concatenate([tone(0.5), quiet(0.2)]))
    assert out == "Go to linkedin.com/in/annameier"
    body = sent["body"]
    assert body["model"] == clip.OPENROUTER_MODEL
    parts = body["messages"][0]["content"]
    assert parts[1]["type"] == "input_audio" and parts[1]["input_audio"]["format"] == "wav"
    assert "Spacedive" in parts[0]["text"] and "never translate" in parts[0]["text"]
    assert "sk-or-secret" not in str(body)


def test_hints_name_the_user_and_apps():
    clip._HINTS.clear()
    h = clip.hints()
    assert "Spacedive" in h and "Safari" in h


# ------------------------------------------------------------------ one hold

def test_whole_clip_is_transcribed_at_key_up():
    seen = []

    def fake(samples, rate):  # noqa: ANN001, ANN202
        seen.append(len(samples))
        return "open the settings and turn on dark mode"

    rec = clip.ClipRecorder(fake, early=False)
    feed(rec, np.concatenate([tone(0.8), quiet(1.6), tone(0.9)]))  # a pause mid-hold
    assert rec.finish(2.0) == "open the settings and turn on dark mode"
    assert seen == [int(3.3 * RATE)]  # everything, the pause did not cut it


def test_early_start_is_used_when_nothing_more_was_said():
    calls = []

    def fake(samples, rate):  # noqa: ANN001, ANN202
        calls.append(len(samples))
        time.sleep(0.2)
        return "go to safari"

    rec = clip.ClipRecorder(fake, early=True)
    feed(rec, np.concatenate([tone(0.8), quiet(0.5)]))  # quiet ≥ 0.3 s while held: the early request starts
    time.sleep(0.25)
    t0 = time.monotonic()
    assert rec.finish(2.0) == "go to safari"
    assert rec.used_early and len(calls) == 1
    assert time.monotonic() - t0 < 0.15  # the answer was mostly ready at key up


def test_early_answer_is_dropped_when_speech_follows():
    calls = []

    def fake(samples, rate):  # noqa: ANN001, ANN202
        calls.append(len(samples))
        return "open the settings" if len(samples) < 2 * RATE else "open the settings and turn on dark mode"

    rec = clip.ClipRecorder(fake, early=True)
    feed(rec, np.concatenate([tone(0.8), quiet(0.6), tone(0.9)]))
    assert rec.finish(2.0) == "open the settings and turn on dark mode"
    assert not rec.used_early and len(calls) >= 2


def test_slow_or_failing_model_gives_none():
    rec = clip.ClipRecorder(lambda s, r: time.sleep(1.0) or "late", early=False)
    feed(rec, tone(0.5))
    assert rec.finish(0.2) is None

    def fail(s, r):  # noqa: ANN001, ANN202
        raise RuntimeError("offline")

    rec = clip.ClipRecorder(fail, early=False)
    feed(rec, tone(0.5))
    assert rec.finish(1.0) is None


def test_say_wavs_with_pauses_reach_the_model_whole(tmp_path):
    """Real speech from macOS voices (English and German, a URL, a long pause): heard as speech, sent once, whole."""
    for text, voice in (("Go to linkedin dot com slash in slash anna meier", "Daniel"),
                        ("Öffne den Kalender [[slnc 1800]] und zeig mir die nächste Woche", "Anna"),
                        ("Open Spotify [[slnc 2500]] and play my discover weekly", "Samantha")):
        pcm, rate = say_wav(tmp_path, text, voice)
        assert clip.heard_speech(pcm, rate)
        got = []
        rec = clip.ClipRecorder(lambda s, r: got.append((len(s), r)) or "ok", early=False)
        feed(rec, np.concatenate([pcm, np.zeros(int(0.3 * rate), np.float32)]), rate)
        assert rec.finish(2.0) == "ok"
        assert got == [(len(pcm) + int(0.3 * rate), rate)]


# ------------------------------------------------------------------ key up in the listener

class FakeClip:
    def __init__(self, text, delay=0.0):  # noqa: ANN001
        self.text, self.delay, self.used_early = text, delay, False

    def finish(self, timeout):  # noqa: ANN001, ANN202
        time.sleep(min(self.delay, timeout))
        return None if self.delay > timeout else self.text

    def close(self):  # noqa: ANN202
        pass


def listener(clip_obj, apple_final=None):  # noqa: ANN001, ANN202
    live = pytest.importorskip("spacedive.voice.live_speech")
    finals = []
    eng = live.AppleLiveSpeech(lambda t: None, finals.append, hold_mode=True, clip=clip_obj)
    eng._listening, eng._gen, eng._ending = True, 7, True
    if apple_final is not None:
        eng._apple_final = apple_final
        eng._apple_done.set()
    return eng, finals


def test_key_up_takes_the_clip_text_over_apples_lagging_words():
    eng, finals = listener(FakeClip("Go to linkedin.com/in/annameier"), apple_final="Go to my Link")
    eng._resolve(7)
    assert finals == ["Go to linkedin.com/in/annameier"] and eng.last_source == "clip"


def test_key_up_falls_back_to_apple_when_the_model_is_slow_or_offline():
    eng, finals = listener(FakeClip("late", delay=5.0), apple_final="open the settings")
    eng.CLIP_WAIT_S = 0.1
    eng._resolve(7)
    assert finals == ["open the settings"] and eng.last_source == "apple"


def test_key_up_silence_and_nothing_heard_are_told_apart():
    eng, finals = listener(FakeClip(""), apple_final="")
    eng._resolve(7)
    assert finals == [""] and eng.last_source == "silence"
    eng, finals = listener(FakeClip(None), apple_final="")
    eng.FINAL_WAIT_S = 0.05
    eng._resolve(7)
    assert finals == [""] and eng.last_source == "none"


def test_apple_final_after_key_up_waits_for_the_clip():
    eng, finals = listener(FakeClip("x"))
    eng._apple_end_unlocked("Go to my Link")
    assert finals == [] and eng._apple_final == "Go to my Link"


def test_a_stale_hold_never_delivers():
    eng, finals = listener(FakeClip("old words"))
    eng._gen = 8  # a new hold started
    eng._resolve(7)
    assert finals == []


# ------------------------------------------------------------------ stop words

@pytest.mark.parametrize("text, stop", [
    ("stop", True), ("Stop.", True), ("okay stop it", True), ("Stopp bitte", True), ("abbrechen", True),
    ("arrête", True), ("Arrête-toi", True), ("annule", True), ("para", True), ("basta", True), ("fermati", True),
    ("stop the timer", False), ("Öffne Safari", False), ("paragraph", False),
])
def test_stop_words(text, stop):
    from spacedive import amend

    assert amend.is_stop(text) is stop


def test_threads_do_not_leak():
    before = threading.active_count()
    rec = clip.ClipRecorder(lambda s, r: "x", early=True)
    feed(rec, np.concatenate([tone(0.5), quiet(0.5)]))
    rec.finish(1.0)
    time.sleep(0.1)
    assert threading.active_count() <= before + 1


def test_a_slow_request_is_hedged_and_the_first_answer_wins():
    n = []

    def fake(samples, rate):  # noqa: ANN001, ANN202
        n.append(1)
        if len(n) == 1:
            time.sleep(3.0)
            return "slow"
        return "fast"

    rec = clip.ClipRecorder(fake, early=False)
    feed(rec, tone(0.5))
    t0 = time.monotonic()
    assert rec.finish(2.5) == "fast"
    assert time.monotonic() - t0 < clip.HEDGE_S + 0.5


def test_a_quick_failure_is_asked_once_more():
    n = []

    def fake(samples, rate):  # noqa: ANN001, ANN202
        n.append(1)
        if len(n) == 1:
            raise RuntimeError("HTTP 502")
        return "open notion"

    rec = clip.ClipRecorder(fake, early=False)
    feed(rec, tone(0.5))
    assert rec.finish(2.5) == "open notion" and len(n) == 2


def test_no_model_is_not_retried():
    n = []

    def fake(samples, rate):  # noqa: ANN001, ANN202
        n.append(1)
        raise clip.Unavailable("no key")

    rec = clip.ClipRecorder(fake, early=False)
    feed(rec, tone(0.5))
    assert rec.finish(2.5) is None and len(n) == 1


def test_a_very_long_hold_ends_through_the_clip_not_apples_text():
    eng, finals = listener(FakeClip("a very long command"))
    eng._ending = False
    eng.CLIP_MAX_S = 0.05
    eng._request = None
    eng._arm_session(7)
    time.sleep(0.4)
    assert finals == ["a very long command"]


def test_trim_keeps_the_words_and_drops_the_quiet():
    s = np.concatenate([quiet(1.0), tone(0.8), quiet(0.2), tone(0.4, amp=0.01), quiet(1.5)])  # a soft last word
    t = clip.trim(s)
    assert len(t) < len(s) - RATE  # most of the 2.5 s of quiet is gone
    assert abs(t).max() > 0.1 and np.count_nonzero(np.abs(t) > 0.005) >= np.count_nonzero(np.abs(s) > 0.005) * 0.99


def test_scribe_with_web_address_uses_the_gemini_text(monkeypatch):
    from spacedive import local

    monkeypatch.setattr(local, "enabled", lambda: False)
    monkeypatch.delenv("SPACEDIVE_STT", raising=False)
    monkeypatch.setenv("ELEVENLABS_API_KEY", "el-test")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    said = {"elevenlabs": "Go to linkedin.com/in/annamaya", "openrouter": "Go to linkedin.com/in/annameier"}
    monkeypatch.setattr(clip, "_transcribe_with", lambda vendor, model, wav, timeout: said[vendor])
    voice = (0.3 * np.sin(np.arange(8000) / 5)).astype(np.float32)
    assert clip.transcribe(voice) == "Go to linkedin.com/in/annameier"
    said["elevenlabs"] = "Stop"
    assert clip.transcribe(voice) == "Stop"  # no address: Scribe's words, no wait for the other one
