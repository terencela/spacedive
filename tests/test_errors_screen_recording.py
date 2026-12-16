"""Screen Recording: one rule in doctor, setup and onboarding. Optional, with a note, also when vision is on."""
from __future__ import annotations

from spacedive import doctor, setup

PERMS = {"accessibility": True, "input_monitoring": True, "screen_recording": False, "microphone": "granted", "speech": "granted"}


def test_doctor_and_setup_agree_screen_recording_is_optional():
    for vision in (True, False):
        checks = doctor.evaluate(PERMS, "Spacedive", 26, vision=vision)
        sr = {c.id: c for c in checks}["screen_recording"]
        assert sr.status == "optional" and not sr.required
        assert "window's text" in sr.detail and "turn on Spacedive" in sr.fix
        assert doctor.ready(checks)  # nothing required is missing
    assert "screen_recording" not in setup.required_missing(PERMS)


def test_vision_on_says_what_is_lost():
    on = {c.id: c for c in doctor.evaluate(PERMS, "Spacedive", 26, vision=True)}["screen_recording"]
    assert "blind to canvases" in on.detail and on.label.startswith("Screen Recording (optional")
    ok = {c.id: c for c in doctor.evaluate({**PERMS, "screen_recording": True}, "Spacedive", 26, vision=True)}["screen_recording"]
    assert ok.status == "ok" and not ok.required
