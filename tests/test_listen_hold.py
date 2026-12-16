"""Hold to talk in the listener (spacedive/voice/live_speech.py): every hold ends with words or a plain reason, the clip
keeps recording when Apple fails, long holds wait longer for the model, permissions are asked once in plain words.
Fakes only: no microphone, no Speech request, no prompt; AVCaptureDevice and SFSpeechRecognizer are stand-ins."""
from __future__ import annotations

import threading
import time
import types

import pytest

live = pytest.importorskip("spacedive.voice.live_speech")


class FakeClip:
    def __init__(self, text, delay=0.0, seconds=0.0, refused=0):  # noqa: ANN001
        self.text, self.delay, self._seconds, self.refused = text, delay, seconds, refused
        self.used_early, self.last_error, self.closed, self.waited = False, "", False, None

    def seconds(self):  # noqa: ANN201
        return self._seconds

    def finish(self, timeout):  # noqa: ANN001, ANN201
        self.waited = timeout
        time.sleep(min(self.delay, timeout))
        return None if self.delay > timeout else self.text

    def close(self):  # noqa: ANN201
        self.closed = True


def listener(clip=None, apple_final=None, **kw):  # noqa: ANN001, ANN201
    finals, errors = [], []
    eng = live.AppleLiveSpeech(lambda t: None, finals.append, errors.append, hold_mode=True, clip=clip, **kw)
    eng._listening, eng._gen, eng._seg = True, 7, 1
    eng.key_held = lambda: None
    if apple_final is not None:
        eng._apple_final = apple_final
        eng._apple_done.set()
    return eng, finals, errors


def wait_for(cond, timeout=2.0):  # noqa: ANN001, ANN201
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


# ------------------------------------------------------------------ 1. long holds wait longer

def test_a_long_hold_waits_longer_for_the_model():
    eng, finals, _ = listener(FakeClip("a long thirty second command", delay=1.0, seconds=30.0), apple_final="a long thir")
    eng.CLIP_WAIT_S = 0.2  # a short hold would give up after 0.2 s; 30 s held gets 0.2 + 3 s
    eng._ending = True
    eng._resolve(7)
    assert finals == ["a long thirty second command"] and eng.last_source == "clip"
    assert eng.clip.waited == pytest.approx(3.2)


def test_a_short_hold_keeps_the_short_wait():
    eng, finals, _ = listener(FakeClip("late", delay=1.0, seconds=1.0), apple_final="open the settings")
    eng.CLIP_WAIT_S = 0.2
    eng._ending = True
    eng._resolve(7)
    assert finals == ["open the settings"] and eng.last_source == "apple"


# ------------------------------------------------------------------ 2. a refused key is said once

def test_a_refused_key_is_said_once_per_run(monkeypatch):
    monkeypatch.setattr(live, "_REFUSAL_TOLD", set())
    eng, finals, errors = listener(FakeClip(None, refused=401), apple_final="open notion")
    eng._ending = True
    eng._resolve(7)
    assert finals == ["open notion"] and errors == ["The speech model refused the key, so Apple's text was used."]
    eng2, _, errors2 = listener(FakeClip(None, refused=401), apple_final="open notion")
    eng2._ending = True
    eng2._resolve(7)
    assert errors2 == []  # the second time only the log has it


def test_the_refusal_line_is_plain(monkeypatch):
    monkeypatch.setattr(live, "_REFUSAL_TOLD", set())
    eng, finals, errors = listener(FakeClip(None, refused=402), apple_final="")
    eng._ending = True
    eng.FINAL_WAIT_S = 0.05
    eng._resolve(7)
    assert errors == ["The speech model is out of credit. Check the key in Settings."] and finals == [""]
    assert live.refusal_line(401, True) == "The speech model refused the key, so Apple's text was used."
    assert len(live.refusal_line(403, True)) <= 80


# ------------------------------------------------------------------ 3. Apple fails mid-hold, the clip goes on

class FakeError:
    def __init__(self, code, domain="kAFAssistantErrorDomain", desc="Recognition failed"):  # noqa: ANN001
        self._code, self._domain, self._desc = code, domain, desc

    def code(self):  # noqa: ANN201
        return self._code

    def domain(self):  # noqa: ANN201
        return self._domain

    def localizedDescription(self):  # noqa: ANN201, N802
        return self._desc


class FakeEngine:
    def __init__(self):
        self.stopped = False

    def stop(self):  # noqa: ANN201
        self.stopped = True

    def inputNode(self):  # noqa: ANN201, N802
        return types.SimpleNamespace(removeTapOnBus_=lambda bus: None)


@pytest.mark.parametrize("code", [1110, 1101, 216, 203, 1700])
def test_an_apple_error_mid_hold_keeps_the_clip_recording(code):
    eng, finals, errors = listener(FakeClip("open the calendar and show next week"))
    cancelled = []
    eng._engine = FakeEngine()
    eng._request = types.SimpleNamespace(endAudio=lambda: None)
    eng._task = types.SimpleNamespace(cancel=lambda: cancelled.append(True))
    eng._handler_for(7, 1)(None, FakeError(code))
    assert eng._listening and not eng._engine.stopped  # the microphone still runs
    assert eng._request is None and cancelled and not eng._apple and errors == []
    eng.finish_hold()  # key up: the clip's words
    assert wait_for(lambda: finals == ["open the calendar and show next week"])


def test_apple_only_no_speech_yet_listens_on():
    eng, finals, errors = listener()
    began = []
    eng._begin_segment = lambda gen: began.append(gen)
    eng._handler_for(7, 1)(None, FakeError(1110))
    assert began == [7] and eng._listening and errors == []


def test_apple_only_failure_still_ends_the_hold_at_key_up():
    # 203 is retried now (test_voice_hold_more.py); a lasting failure with nothing heard still ends the hold plainly.
    eng, finals, errors = listener()
    eng._handler_for(7, 1)(None, FakeError(1700, desc="Retry"))
    assert not eng._listening and errors == ["Retry"] and finals == []
    eng.finish_hold()
    assert wait_for(lambda: finals == [""]) and eng.last_source == "none"  # "Couldn't make that out", spinner ends


# ------------------------------------------------------------------ 6. Apple-only empty hold

def test_apple_only_empty_hold_says_nothing_was_heard():
    eng, finals, _ = listener()
    eng._request = None
    eng.finish_hold()
    assert wait_for(lambda: finals == [""]) and eng.last_source == "silence"


def test_apple_only_words_say_where_they_came_from():
    eng, finals, _ = listener()
    eng._request = None
    eng._transcript = "open safari"
    eng.finish_hold()
    assert wait_for(lambda: finals == ["open safari"]) and eng.last_source == "apple"


# ------------------------------------------------------------------ 10. 45 s in Apple-only mode

def test_apple_only_long_hold_says_it_stopped_and_delivers_at_key_up():
    eng, finals, errors = listener()
    eng.SESSION_MAX_S = eng.CLIP_MAX_S = 0.05  # the hard limit (Apple's task itself is renewed before it)
    eng._transcript = "write an email to Anna about the"
    eng._arm_session(7)
    assert wait_for(lambda: errors != [])
    assert errors[0].startswith("Stopped listening after") and finals == [] and not eng._listening
    eng.finish_hold()  # key up: what was heard is the command, the spinner ends with it
    assert wait_for(lambda: finals == ["write an email to Anna about the"])


def test_hands_free_mode_still_ends_on_the_limit():
    finals = []
    eng = live.AppleLiveSpeech(lambda t: None, finals.append, hold_mode=False)
    eng._listening, eng._gen, eng._transcript = True, 3, "open mail"
    eng.SESSION_MAX_S = 0.05
    eng._arm_session(3)
    assert wait_for(lambda: finals == ["open mail"])


# ------------------------------------------------------------------ 5. a lost key up never sends what was heard after

def test_limit_with_the_key_already_up_sends_nothing():
    clip = FakeClip("people talking in the room")
    eng, finals, errors = listener(clip)
    eng.key_held = lambda: False
    eng.CLIP_MAX_S = 0.05
    eng._request = None
    eng._arm_session(7)
    assert wait_for(lambda: errors != [])
    time.sleep(0.1)
    assert finals == [] and clip.closed and "no longer held" in errors[0]


def test_limit_with_the_key_down_still_uses_the_clip():
    eng, finals, _ = listener(FakeClip("a very long command"))
    eng.key_held = lambda: True
    eng.CLIP_MAX_S = 0.05
    eng._request = None
    eng._arm_session(7)
    assert wait_for(lambda: finals == ["a very long command"])


# ------------------------------------------------------------------ the words never run under the lock

def test_on_final_runs_on_its_own_thread_outside_the_lock():
    started = threading.Event()

    def slow_final(text):  # noqa: ANN001, ANN202
        started.set()
        time.sleep(1.0)

    eng = live.AppleLiveSpeech(lambda t: None, slow_final, hold_mode=True)
    eng._listening = True
    t0 = time.monotonic()
    with eng._lock:
        eng._finish_unlocked("open safari")
    assert time.monotonic() - t0 < 0.05
    assert started.wait(1.0)
    assert eng._lock.acquire(timeout=0.1)  # the task runs, the listener is free
    eng._lock.release()


# ------------------------------------------------------------------ 7, 8. permissions, asked once, plain words

AUTH = live.AVAuthorizationStatusAuthorized
SPEECH_OK = live.SFSpeechRecognizerAuthorizationStatusAuthorized


class Mac:
    """AVCaptureDevice and SFSpeechRecognizer stand-ins: a request answers at once and records that it asked."""

    def __init__(self, mic, speech, mic_after=None, speech_after=None):  # noqa: ANN001
        self.mic, self.speech, self.asked = mic, speech, []
        self.mic_after, self.speech_after = mic_after, speech_after
        mac = self

        class Device:
            @staticmethod
            def authorizationStatusForMediaType_(kind):  # noqa: ANN001, ANN205, N802
                return mac.mic

            @staticmethod
            def requestAccessForMediaType_completionHandler_(kind, cb):  # noqa: ANN001, ANN205, N802
                mac.asked.append("microphone")
                mac.mic = mac.mic_after if mac.mic_after is not None else mac.mic
                cb(True)

        class Recognizer:
            @staticmethod
            def authorizationStatus():  # noqa: ANN205, N802
                return mac.speech

            @staticmethod
            def requestAuthorization_(cb):  # noqa: ANN001, ANN205, N802
                mac.asked.append("speech")
                mac.speech = mac.speech_after if mac.speech_after is not None else mac.speech
                cb(mac.speech)

        self.Device, self.Recognizer = Device, Recognizer

    def install(self, monkeypatch):  # noqa: ANN001, ANN201
        monkeypatch.setattr(live, "AVCaptureDevice", self.Device)
        monkeypatch.setattr(live, "SFSpeechRecognizer", self.Recognizer)
        return self


def test_microphone_is_asked_once_without_a_speech_model(monkeypatch):
    mac = Mac(0, SPEECH_OK, mic_after=AUTH).install(monkeypatch)
    eng = live.AppleLiveSpeech(lambda t: None, lambda t: None, hold_mode=True, clip=None)
    ok, msg = eng.request_permissions()
    assert mac.asked == ["microphone"] and not ok and msg == "Microphone is on. Hold the talk key again and speak."
    assert eng.request_permissions() == (True, "") and mac.asked == ["microphone"]  # never again


def test_no_model_and_no_speech_says_what_to_switch_on(monkeypatch):
    monkeypatch.delenv("SPACEDIVE_TYPE_KEY", raising=False)
    mac = Mac(AUTH, 1).install(monkeypatch)  # Speech Recognition denied
    eng = live.AppleLiveSpeech(lambda t: None, lambda t: None, hold_mode=True, clip=None)
    ok, msg = eng.request_permissions()
    assert not ok and mac.asked == []  # denied: never asked again
    assert msg.startswith("Turn on Spacedive in Privacy & Security > Speech Recognition, or type: ⇧⌘Space.")
    assert len(msg.split(".")[0] + ".") <= 80 and "speech key" in msg and "authorized" not in msg


def test_speech_is_asked_once_only_when_nothing_else_can_hear(monkeypatch):
    mac = Mac(AUTH, 0, speech_after=SPEECH_OK).install(monkeypatch)
    eng = live.AppleLiveSpeech(lambda t: None, lambda t: None, hold_mode=True, clip=None)
    assert eng.request_permissions() == (False, "Speech Recognition is on. Hold the talk key again and speak.")
    assert mac.asked == ["speech"]
    mac2 = Mac(AUTH, 0).install(monkeypatch)
    eng2 = live.AppleLiveSpeech(lambda t: None, lambda t: None, hold_mode=True, clip=FakeClip("x"))
    assert eng2.request_permissions() == (True, "") and mac2.asked == [] and not eng2._apple  # the model hears it


def test_type_key_label_follows_the_setting(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_TYPE_KEY", "ctrl+option+space")
    assert live.type_key_label() == "⌃⌥Space"
    monkeypatch.setenv("SPACEDIVE_TYPE_KEY", "off")
    assert live.type_key_label() == "" and "type:" not in live.no_voice_line()
