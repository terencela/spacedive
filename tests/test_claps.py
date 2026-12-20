"""Hearing claps (spacedive/voice/claps.py) on generated audio only: a clap, a double clap and a snap are heard; speech,
typing, a desk knock, a quiet tap and applause are not. Guards: one event fires once, a cooldown, nothing while the
listener is told to keep quiet, a call app on the microphone pauses it. No microphone is opened and no permission is
asked in any test."""
from __future__ import annotations

import sys
import types
from pathlib import Path

import numpy as np
import pytest

from spacedive.voice import claps

sys.path.insert(0, str(Path(__file__).resolve().parent))
import synth_audio as s  # noqa: E402

RATE = s.RATE


def heard(x: np.ndarray, rate: int = RATE) -> list[int]:
    d = claps.ClapDetector(rate)
    ev = d.feed(x, rate) + d.feed(s.silence(1.0, rate), rate)
    return [e.count for e in ev]


def test_a_clap_and_a_double_clap():
    assert heard(s.with_claps([0.8])) == [1]
    assert heard(s.with_claps([0.8, 1.1])) == [2]
    assert heard(s.with_claps([0.8, 0.95])) == [2]  # fast
    assert heard(s.with_claps([0.8, 1.45])) == [2]  # slow, still a pair
    assert heard(s.with_claps([0.5, 2.0], seconds=3.5)) == [1, 1]  # two claps far apart are two single claps


@pytest.mark.parametrize("rate", [16000, 44100, 48000])
def test_any_input_rate(rate):
    assert heard(s.with_claps([0.8], rate=rate), rate) == [1]
    assert heard(s.with_claps([0.8, 1.2], rate=rate), rate) == [2]


def test_a_snap_counts_as_a_clap():
    assert heard(s.place(s.silence(2), s.snap(), 0.8)) == [1]


def test_room_claps_with_echo_noise_and_clipping():
    misses = []
    for seed in range(30):
        rng = np.random.default_rng(seed)
        pk, tau, rv = rng.uniform(-18, 0), rng.uniform(4, 12), rng.uniform(-26, -14)
        base = s.silence(3, level_db=rng.uniform(-65, -45), seed=seed)
        one = s.place(base, s.clap(peak_db=pk, tau_ms=tau, seed=seed, reverb_db=rv), 1.0)
        two = s.place(one, s.clap(peak_db=pk, tau_ms=tau, seed=seed + 50, reverb_db=rv), 1.0 + rng.uniform(0.15, 0.6))
        if heard(np.clip(one, -1, 1)) != [1] or heard(np.clip(two, -1, 1)) != [2]:
            misses.append(seed)
    assert misses == []


@pytest.mark.parametrize("seed", range(40))
def test_speech_is_never_a_clap(seed):
    assert heard(s.speech_like(4, seed=seed, peak_db=-4 - seed % 10)) == []
    assert heard(s.speech_like(4, seed=seed + 100, plosives=False)) == []


@pytest.mark.parametrize("seed", range(40))
def test_typing_is_never_a_clap(seed):
    assert heard(s.typing_like(4, seed=seed, peak_db=-10 - seed % 15)) == []


def test_a_knock_a_quiet_tap_and_applause_are_not_claps():
    assert heard(s.place(s.silence(2), s.knock(), 0.8)) == []
    assert heard(s.with_claps([0.8], peak_db=-30)) == []
    assert heard(s.with_claps([0.5, 0.8, 1.1])) == []
    assert heard(s.with_claps([0.5, 0.7, 0.9, 1.1, 1.3])) == []


def test_the_spectrum_check_tells_noise_from_a_voice():
    t = np.arange(int(0.02 * RATE)) / RATE
    vowel = sum(np.sin(2 * np.pi * 150 * k * t) / k for k in range(1, 12))
    assert not claps.spectrum_ok(vowel, RATE)
    assert claps.spectrum_ok(s.clap()[: t.size], RATE)
    assert not claps.spectrum_ok(s.knock()[: t.size], RATE)


def test_a_clap_right_after_talking_or_typing_is_not_taken():
    talk_then_clap = np.concatenate([s.speech_like(1.5, seed=3), s.with_claps([0.1], seconds=1.5)])
    assert heard(talk_then_clap) == []
    pause_then_clap = np.concatenate([s.speech_like(1.5, seed=3), s.silence(2.2), s.with_claps([0.3], seconds=1.5)])
    assert heard(pause_then_clap) == [1]


def test_each_event_once_then_a_cooldown():
    d = claps.ClapDetector(RATE)
    x = s.with_claps([0.5, 0.8], seconds=1.3)
    first = d.feed(x)
    assert [e.count for e in first] == [2]
    # a third clap right after the event (inside the cooldown) is not a new event
    late = d.feed(s.with_claps([0.05], seconds=1.5))
    assert late == []
    more = d.feed(s.with_claps([0.5], seconds=2.0))
    assert [e.count for e in more] == [1] and more[0].id == first[0].id + 1


def test_the_listener_drops_audio_while_told_to_keep_quiet(monkeypatch):
    monkeypatch.setattr(claps, "call_now", lambda: "")
    got, quiet = [], ["speaking"]
    lis = claps.ClapListener(got.append, quiet=lambda: quiet[0])
    x = s.with_claps([0.5, 0.8], seconds=1.5)
    lis.feed(x, RATE)
    assert got == [] and lis.muted_by() == "speaking"
    quiet[0] = ""
    lis.feed(s.silence(0.5), RATE)
    lis.feed(x, RATE)
    lis.feed(s.silence(1.0), RATE)
    assert [e.count for e in got] == [2]


def test_half_a_double_clap_before_a_pause_never_joins_one_after(monkeypatch):
    monkeypatch.setattr(claps, "call_now", lambda: "")
    got, quiet = [], [""]
    lis = claps.ClapListener(got.append, quiet=lambda: quiet[0])
    lis.feed(s.with_claps([0.5], seconds=0.6), RATE)
    quiet[0] = "talk key"
    lis.feed(s.silence(0.1), RATE)
    quiet[0] = ""
    lis.feed(s.with_claps([0.1], seconds=1.5), RATE)
    assert [e.count for e in got] == [1]


def test_a_call_pauses_listening(monkeypatch):
    calls = ["us.zoom.xos"]
    monkeypatch.setattr(claps, "call_now", lambda: calls[0])
    got = []
    lis = claps.ClapListener(got.append)
    lis.feed(s.with_claps([0.5, 0.8], seconds=2.0), RATE)
    assert got == [] and lis.muted_by() == "call"


@pytest.mark.parametrize("procs, want", [
    ([(500, "us.zoom.xos", True)], "us.zoom.xos"),
    ([(501, "com.microsoft.teams2", True)], "com.microsoft.teams2"),
    ([(502, "com.apple.FaceTime", True)], "com.apple.FaceTime"),
    ([(503, "com.google.Chrome.helper", True)], "com.google.Chrome.helper"),
    ([(500, "us.zoom.xos", False)], ""),          # Zoom open, not recording: no call
    ([(504, "com.apple.Music", True)], ""),       # not a call app
    ([(42, "com.google.Chrome", True)], ""),       # our own process
    ([], ""),
])
def test_call_apps_on_the_microphone(procs, want):
    assert claps.call_in(procs, own_pid=42) == want


def test_no_permission_never_opens_the_microphone(monkeypatch):
    fake = types.ModuleType("AVFoundation")

    class Engine:
        @staticmethod
        def alloc():
            raise AssertionError("the microphone was opened without permission")

    fake.AVAudioEngine = Engine
    monkeypatch.setitem(sys.modules, "AVFoundation", fake)
    for status in (False, None):
        monkeypatch.setattr(claps, "mic_allowed", lambda st=status: st)
        lis = claps.ClapListener(lambda e: None)
        assert lis.start() == "no_permission" and not lis.on


def test_never_asks_for_the_microphone():
    src = (Path(__file__).resolve().parents[1] / "spacedive/voice/claps.py").read_text()
    assert "requestAccess" not in src and "SFSpeech" not in src and "Speech import" not in src
    assert "write" not in src.split("class ClapListener")[1].lower().replace("overwrite", "")  # nothing is saved


def test_mic_allowed_reads_the_status_only(monkeypatch):
    fake = types.ModuleType("AVFoundation")
    asked = []

    class Dev:
        @staticmethod
        def authorizationStatusForMediaType_(m):
            asked.append(m)
            return 3

        @staticmethod
        def requestAccessForMediaType_completionHandler_(*a):
            raise AssertionError("asked for the microphone")

    fake.AVCaptureDevice, fake.AVMediaTypeAudio = Dev, "soun"
    monkeypatch.setitem(sys.modules, "AVFoundation", fake)
    assert claps.mic_allowed() is True and asked == ["soun"]
