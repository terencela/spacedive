"""Voice input robustness: the mic on any input channel, Apple recognizer hiccups and restarts mid-hold, long
Apple-only holds, a device change mid-listen, soft last words in the clip, and the hands-free pause rules.
Fakes only: no microphone, no Speech request, no prompt."""
from __future__ import annotations

import queue
import time
import types

import numpy as np
import pytest

from spacedive.pointer import level
from spacedive.voice import audio, clip

live = pytest.importorskip("spacedive.voice.live_speech")

RATE = 16000


def sine(seconds: float, amp: float, rate: int = RATE) -> np.ndarray:
    t = np.arange(int(seconds * rate)) / rate
    return (amp * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def at_db(seconds: float, db: float, rate: int = RATE) -> np.ndarray:
    return sine(seconds, float(10 ** (db / 20) * np.sqrt(2)), rate)


def wait_for(cond, timeout=2.0):  # noqa: ANN001, ANN201
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def listener(**kw):  # noqa: ANN201
    finals, errors, partials = [], [], []
    eng = live.AppleLiveSpeech(partials.append, finals.append, errors.append, hold_mode=True, **kw)
    eng._listening, eng._gen, eng._seg = True, 7, 1
    eng.key_held = lambda: None
    return eng, finals, errors, partials


class FakeError:
    def __init__(self, code, domain="kAFAssistantErrorDomain", desc="Recognition failed"):  # noqa: ANN001
        self._code, self._domain, self._desc = code, domain, desc

    def code(self):  # noqa: ANN201
        return self._code

    def domain(self):  # noqa: ANN201
        return self._domain

    def localizedDescription(self):  # noqa: ANN201, N802
        return self._desc


def result(text: str, final: bool = False):  # noqa: ANN201
    return types.SimpleNamespace(bestTranscription=lambda: types.SimpleNamespace(formattedString=lambda: text),
                                 isFinal=lambda: final)


# ------------------------------------------------------------------ V1 the voice on any input channel

def two_channel_buffer(ch0: np.ndarray, ch1: np.ndarray):  # noqa: ANN201
    av = pytest.importorskip("AVFoundation")
    fmt = av.AVAudioFormat.alloc().initStandardFormatWithSampleRate_channels_(float(RATE), 2)
    buf = av.AVAudioPCMBuffer.alloc().initWithPCMFormat_frameCapacity_(fmt, len(ch0))
    buf.setFrameLength_(len(ch0))
    data = buf.floatChannelData()
    for c, src in enumerate((ch0, ch1)):
        np.frombuffer(data[c].as_buffer(len(src)), dtype=np.float32)[:] = src
    return buf


def test_a_mic_on_input_two_is_heard_and_metered():
    voice = sine(0.064, 0.2)
    buf = two_channel_buffer(np.zeros_like(voice), voice)
    got = live.buffer_samples(buf, level.LoudestChannel())
    assert np.allclose(got, voice) and clip.heard_speech(got)
    assert level.buffer_rms(buf) == pytest.approx(level.pcm_rms(voice), rel=1e-4)
    assert live.buffer_level(buf) > 0.5


def test_the_channel_choice_does_not_flip_flop():
    pick = level.LoudestChannel()
    a, b = at_db(0.03, -30), at_db(0.03, -27)  # 3 dB apart: stays on channel 0
    assert pick.pick(np.stack([a, b])) is not None and pick.chan == 0
    pick.pick(np.stack([np.zeros_like(a), at_db(0.03, -60)]))  # louder but under -50 dBFS: no switch
    assert pick.chan == 0
    pick.pick(np.stack([at_db(0.03, -40), at_db(0.03, -20)]))  # 20 dB louder: switch, and it sticks
    assert pick.chan == 1
    pick.pick(np.stack([at_db(0.03, -26), at_db(0.03, -24)]))
    assert pick.chan == 1


def test_listener_and_barge_in_open_every_input(monkeypatch):
    monkeypatch.setattr(audio.sd, "query_devices", lambda dev, kind: {"max_input_channels": 4})
    assert audio.input_channels() == 4
    monkeypatch.setattr(audio.sd, "query_devices", lambda dev, kind: {"max_input_channels": 32})
    assert audio.input_channels() == audio.MAX_CHANNELS

    def broken(dev, kind):  # noqa: ANN001, ANN202
        raise RuntimeError("no device")

    monkeypatch.setattr(audio.sd, "query_devices", broken)
    assert audio.input_channels() == 1

    lst = audio.Listener.__new__(audio.Listener)
    lst.q, lst._pick = queue.Queue(), level.LoudestChannel()
    frame = np.stack([np.zeros(audio.FRAME, np.float32), sine(audio.FRAME / RATE, 0.2)], axis=1)  # (frames, ch)
    lst._cb(frame, audio.FRAME, None, None)
    assert np.allclose(lst.q.get_nowait(), frame[:, 1])


# ------------------------------------------------------------------ V3 an empty final mid-hold listens on

def test_an_empty_final_mid_hold_starts_a_fresh_task():
    eng, finals, errors, _ = listener()
    began = []
    eng._begin_segment = lambda gen: began.append(gen)
    eng._transcript = "open the"
    eng._handler_for(7, 1)(result("", final=True), None)
    assert wait_for(lambda: began == [7]) and eng._listening and errors == [] and finals == []
    assert eng._committed == "open the"


# ------------------------------------------------------------------ V4 Apple errors mid-hold

def test_a_lasting_error_keeps_the_words_heard_so_far():
    eng, finals, errors, _ = listener()
    eng._transcript = "open mail"
    eng._handler_for(7, 1)(None, FakeError(1700))
    eng.finish_hold()
    assert wait_for(lambda: finals == ["open mail"]) and eng.last_source == "apple"


def test_transient_errors_are_retried_three_times_then_stop(monkeypatch):
    monkeypatch.setattr(live, "RETRY_DELAYS", (0.01, 0.01, 0.01))
    eng, finals, errors, _ = listener()
    began = []

    def begin(gen):  # noqa: ANN001, ANN202
        eng._seg += 1
        began.append(gen)

    eng._begin_segment = begin
    eng._transcript = "write to anna"
    for n in range(3):
        eng._handler_for(7, eng._seg)(None, FakeError(203))
        assert wait_for(lambda n=n: len(began) == n + 1) and eng._listening and errors == []
    eng._handler_for(7, eng._seg)(None, FakeError(1107))  # the 4th: give up, plainly, the words stay
    assert not eng._listening and errors == ["Speech recognition stopped after repeated errors."]
    eng.finish_hold()
    assert wait_for(lambda: finals == ["write to anna"])


def test_words_reset_the_retry_count(monkeypatch):
    monkeypatch.setattr(live, "RETRY_DELAYS", (0.01, 0.01, 0.01))
    eng, _, _, _ = listener()
    eng._begin_segment = lambda gen: None
    eng._handler_for(7, 1)(None, FakeError(1, domain="SFSpeechErrorDomain"))
    assert eng._fails == 1
    eng._handler_for(7, 1)(result("open"), None)
    assert eng._fails == 0


# ------------------------------------------------------------------ V5 Apple starts its transcript over

def test_a_restarted_transcript_keeps_the_earlier_words():
    eng, _, _, partials = listener()
    h = eng._handler_for(7, 1)
    h(result("open the calendar for next week"), None)
    h(result("and mail"), None)
    assert eng._transcript == "open the calendar for next week and mail"
    h(result("open the calendar for next week and mail to Anna", final=False), None)  # all of it came back
    assert eng._transcript == "open the calendar for next week and mail to Anna"


def test_a_growing_word_is_not_a_restart():
    eng, _, _, _ = listener()
    h = eng._handler_for(7, 1)
    h(result("open the cal"), None)
    h(result("open the calendar"), None)
    assert eng._transcript == "open the calendar" and eng._committed == ""
    assert not live.restarted("open the calendar", "open the")


# ------------------------------------------------------------------ V9 long Apple-only holds

def test_an_apple_only_hold_renews_its_task_instead_of_stopping():
    eng, finals, errors, _ = listener()
    began = []
    eng._begin_segment = lambda gen: began.append(gen)
    eng.SESSION_MAX_S = 0.05
    eng._hold_t0 = time.monotonic()
    eng._updated_at = time.monotonic() - 5.0  # quiet: renew at once
    eng._transcript = "write an email to Anna about"
    eng._arm_session(7)
    assert wait_for(lambda: len(began) >= 1)
    assert eng._listening and errors == [] and finals == [] and eng._committed == "write an email to Anna about"
    eng.stop()


def test_renewal_waits_for_a_quiet_moment():
    eng, _, _, _ = listener()
    began = []
    eng._begin_segment = lambda gen: began.append(gen)
    eng.SESSION_MAX_S, eng.RENEW_QUIET_S = 0.05, 0.4
    eng._hold_t0 = time.monotonic()
    eng._updated_at = time.monotonic()  # words just arrived
    eng._arm_session(7)
    time.sleep(0.2)
    assert began == []
    assert wait_for(lambda: began == [7], timeout=1.5)
    eng.stop()


# ------------------------------------------------------------------ V10 the audio device changes mid-listen

def test_a_mic_unplugged_mid_hold_keeps_the_words_and_says_so():
    eng, finals, errors, _ = listener()
    eng._transcript = "open safari"
    eng._on_config_change(7, False, lambda: pytest.fail("no restart without a mic"))
    assert not eng._listening and errors == ["Microphone disconnected."]
    eng.finish_hold()
    assert wait_for(lambda: finals == ["open safari"])


def test_a_new_mic_mid_hold_restarts_and_listens_on():
    eng, finals, errors, _ = listener()
    restarted, began = [], []
    eng._recognizer = object()
    eng._begin_segment = lambda gen: began.append(gen)
    eng._transcript = "open"
    eng._on_config_change(7, True, lambda: restarted.append(True))
    assert restarted == [True] and began == [7] and eng._listening and errors == []
    assert eng._committed == "open"
    eng._on_config_change(6, True, lambda: restarted.append(True))  # a stale hold: nothing
    assert restarted == [True]


def test_a_failed_restart_counts_as_no_mic():
    eng, _, errors, _ = listener()

    def boom():  # noqa: ANN202
        raise RuntimeError("no format")

    eng._on_config_change(7, True, boom)
    assert not eng._listening and errors == ["Microphone disconnected."]


# ------------------------------------------------------------------ V8 a soft last word in the clip

def feed(rec, samples, block=1024):  # noqa: ANN001, ANN202
    for i in range(0, len(samples), block):
        rec.feed(samples[i:i + block], RATE)


def test_a_soft_last_word_drops_the_early_answer():
    calls = []

    def fake(samples, rate):  # noqa: ANN001, ANN202
        calls.append(len(samples))
        return "open the calendar" if len(samples) < 1.5 * RATE else "open the calendar please"

    rec = clip.ClipRecorder(fake, early=True)
    feed(rec, np.concatenate([at_db(1.0, -30), at_db(0.3, -70)]))  # the early request starts here
    assert wait_for(lambda: len(calls) == 1)
    feed(rec, at_db(0.4, -48))  # soft, under the -42 voice line but well above the room
    assert rec.finish(2.0) == "open the calendar please"
    assert rec.used_early is False and calls[-1] == len(rec.samples()[0])


def test_steady_room_noise_is_not_a_soft_word():
    rec = clip.ClipRecorder(lambda s, r: "x", early=False)
    feed(rec, at_db(2.0, -50))  # a fan: the floor settles on it
    end = rec._sound_end
    feed(rec, at_db(1.0, -50))
    assert rec._sound_end == end
    assert clip.room_floor(-50.0, -80.0, 0.064) < -55  # quieter: followed at once
    assert clip.room_floor(-50.0, -20.0, 0.064) < -49.9  # louder: barely moves


# ------------------------------------------------------------------ V7 / V11 the hands-free listener

def bare_listener(gate=None):  # noqa: ANN001, ANN201
    lst = audio.Listener.__new__(audio.Listener)  # no PortAudio stream
    lst.vad, lst.noise, lst.paused_until, lst.on_speech_start, lst.on_level = audio.VADConfig(), 0.001, 0.0, None, None
    lst.q, lst.gate = queue.Queue(), gate
    return lst


def frames(seconds: float, amp: float) -> list[np.ndarray]:
    n = int(round(seconds * 1000 / audio.FRAME_MS))
    return [np.full(audio.FRAME, amp, np.float32) if amp else np.zeros(audio.FRAME, np.float32) for _ in range(n)]


def test_a_breath_mid_sentence_stays_one_utterance():
    lst = bare_listener()
    for f in frames(0.3, 0) + frames(0.6, 0.1) + frames(0.6, 0) + frames(0.5, 0.1) + frames(0.9, 0):
        lst.q.put(f)
    pcm = lst.next_utterance()
    assert len(pcm) >= int(1.7 * RATE)  # both halves in one
    assert lst.q.qsize() <= 4  # only the tail of the last silence is left


def test_a_real_pause_splits():
    lst = bare_listener()
    for f in frames(0.3, 0) + frames(0.6, 0.1) + frames(0.9, 0) + frames(0.5, 0.1) + frames(0.9, 0):
        lst.q.put(f)
    first = lst.next_utterance()
    second = lst.next_utterance()
    assert len(first) < int(2.0 * RATE) and len(second) > 0


def test_words_that_stop_changing_end_the_utterance_in_a_loud_room():
    lst = bare_listener()
    clock = [0.0]
    stall = audio.Stall(2.0, clock=lambda: clock[0])
    stall.update("turn off the lights")
    seen = []

    def partial(pcm):  # noqa: ANN001, ANN202
        seen.append(len(pcm))
        clock[0] += 1.0  # each partial: one more second, the text stays the same

    for f in frames(0.3, 0) + frames(10.0, 0.1):  # never quiet
        lst.q.put(f)
    pcm = lst.next_utterance_with_partials(partial, partial_every_ms=0, stalled=stall)
    assert len(pcm) < 5 * RATE and lst.q.qsize() > 0


def test_stall_needs_words_and_a_change_resets_it():
    clock = [0.0]
    stall = audio.Stall(2.0, clock=lambda: clock[0])
    clock[0] = 5.0
    assert not stall()  # nothing heard yet
    stall.update("open")
    clock[0] = 6.5
    stall.update("open mail")
    clock[0] = 8.0
    assert not stall()
    clock[0] = 8.6
    assert stall()


def test_the_mic_is_deaf_while_the_assistant_speaks_and_a_moment_after():
    speaking = [True]
    lst = bare_listener(gate=lambda: speaking[0])
    assert lst._deaf()
    speaking[0] = False
    assert lst._deaf()  # the 450 ms tail
    lst.paused_until = 0.0
    assert not lst._deaf()


def test_its_own_reply_never_becomes_an_utterance():
    speaking = [True]
    lst = bare_listener(gate=lambda: speaking[0])
    for f in frames(1.0, 0.1):  # the reply, heard by the mic
        lst.q.put(f)
    lst.q.put(None)  # marker: the reply ended here

    real_get = lst.q.get

    def get():  # noqa: ANN202
        f = real_get()
        if f is None:
            speaking[0] = False
            lst.paused_until = 0.0  # skip the tail in the test
            return np.zeros(audio.FRAME, np.float32)
        return f

    lst.q.get = get
    for f in frames(0.6, 0.1) + frames(0.9, 0):
        lst.q.put(f)
    pcm = lst.next_utterance()
    assert len(pcm) < int(1.6 * RATE)  # only the user's words (with the reply it would be 2.5 s)
