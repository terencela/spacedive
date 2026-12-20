"""A microphone that records only zeros (muted, unplugged, dead) is told apart from a quiet room: the pill says so
at once and `spacedive doctor` names it after two such holds in a row (spacedive/voice/mic_health.py)."""
from __future__ import annotations

import numpy as np

from spacedive.voice import clip, live_speech, mic_health

RATE = 16000


def test_only_zeros_is_a_dead_input_but_a_quiet_room_is_not():
    assert mic_health.all_zero(np.zeros(800, np.float32))
    assert not mic_health.all_zero((np.random.default_rng(1).normal(0, 1e-4, 800)).astype(np.float32))
    assert not mic_health.all_zero(np.zeros(0, np.float32))


def test_the_recorder_knows_a_hold_of_only_zeros():
    rec = clip.ClipRecorder(transcriber=lambda s, r: "", early=False)
    assert not rec.digital_silence()  # nothing yet: nothing to judge
    rec.feed(np.zeros(RATE, np.float32), RATE)
    assert rec.digital_silence()
    rec.feed(np.full(10, 1e-5, np.float32), RATE)
    assert not rec.digital_silence()


def test_two_silent_holds_in_a_row_make_the_doctor_say_fix(tmp_path):
    assert mic_health.doctor_check(tmp_path).status == "optional"
    mic_health.note(True, 1.0, "MacBook Pro Microphone", data=tmp_path)
    assert mic_health.doctor_check(tmp_path).status == "optional"  # one hold can be a slip
    mic_health.note(True, 1.0, data=tmp_path)
    c = mic_health.doctor_check(tmp_path)
    assert c.status == "missing" and "only zeros" in c.detail and "MacBook Pro Microphone" in c.detail
    assert "Sound" in c.fix
    mic_health.note(False, 1.0, data=tmp_path)
    assert mic_health.doctor_check(tmp_path).status == "ok"


def test_a_tap_is_too_short_to_judge(tmp_path):
    mic_health.note(True, 0.2, data=tmp_path)
    mic_health.note(True, 0.2, data=tmp_path)
    assert mic_health.read(tmp_path).get("streak", 0) == 0


def test_the_engine_reports_mute_only_when_no_words_came(tmp_path, monkeypatch):
    from spacedive import config

    monkeypatch.setattr(config, "DATA", tmp_path)

    class Dead:
        def digital_silence(self):
            return True

    assert live_speech.mic_signal(Dead(), 1.0, "silence") == "mute"
    assert live_speech.mic_signal(Dead(), 1.0, "apple") == "apple"  # words came from somewhere: keep them
    assert live_speech.mic_signal(object(), 1.0, "silence") == "silence"  # no clip recorder: unknown
    assert mic_health.read(tmp_path)["streak"] == 2


def test_the_doctor_lists_the_row(monkeypatch):
    import inspect

    from spacedive import doctor

    assert "mic_health.doctor_check" in inspect.getsource(doctor.gather)
