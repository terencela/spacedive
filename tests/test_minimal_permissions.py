"""A new user is asked only for what the free path needs: Accessibility, Input Monitoring (the talk key), Microphone.

Speech Recognition is optional live text (used only when already allowed), Camera and Automation (Calendar, Notes,
Reminders) are asked the first time they are used. Nothing here shows a real prompt: every macOS call is a fake."""
from __future__ import annotations

import datetime as dt
import plistlib
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest

from spacedive import doctor, easyrun, setup

ROOT = Path(__file__).resolve().parents[1]
CORE_ON = {"accessibility": True, "input_monitoring": True, "microphone": "granted", "screen_recording": True}


class Fake:
    """setup.Mac with fakes: records what the first start asks for."""

    def __init__(self, perms: dict, data: Path):
        self.perms, self.data, self.log = dict(perms), data, []

    def mac(self) -> setup.Mac:
        def ask_mic(p):
            self.log.append("ask_mic")
            self.perms["microphone"] = "granted"
            return dict(self.perms)

        return setup.Mac(notify=lambda m: self.log.append(("notify", m)), speak=lambda *a, **k: None,
                         dialog=lambda text, buttons, default: self.log.append(("dialog", text)) or default,
                         wait_dialog=lambda *a, **k: "auto", open_url=lambda u: self.log.append(("open", u)),
                         probe=lambda: dict(self.perms), has=lambda p: setup.granted(self.perms, p),
                         request=lambda p: self.log.append(("request", p)), ask_mic=ask_mic,
                         relaunch=lambda: True, fresh_probe=lambda: None, buddy_ok=lambda: False, data=self.data)


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "_bundle_path", lambda: "/Applications/Spacedive.app")
    monkeypatch.delenv(setup.ONBOARDING_ENV, raising=False)
    return tmp_path


# ------------------------------------------------------------------ first start (spacedive/setup.py)

@pytest.mark.parametrize("speech", ["not_asked", "denied", "restricted", "unknown", None])
def test_first_start_never_asks_or_needs_speech(data, speech):
    fake = Fake({**CORE_ON, "speech": speech}, data)
    assert setup.ensure_permissions(fake.mac()) == "ok"
    assert fake.log == []                                   # no microphone dialog, no Settings page, no notification
    assert "speech" not in setup.required_missing({**CORE_ON, "speech": speech})


def test_first_start_asks_only_the_microphone(data):
    fake = Fake({**CORE_ON, "microphone": "not_asked", "speech": "not_asked", "camera": "not_asked"}, data)
    assert setup.ensure_permissions(fake.mac()) == "ok"
    assert fake.log == ["ask_mic"]
    assert setup.ORDER == ("accessibility", "input_monitoring", "microphone")


def test_first_start_dialogs_name_only_the_core_switches(data):
    fake = Fake({"accessibility": False, "input_monitoring": False, "microphone": "denied", "speech": "denied",
                 "camera": "denied", "automation": {"Calendar": "denied"}}, data)
    setup.ensure_permissions(fake.mac())
    text = " ".join(str(e) for e in fake.log)
    assert "Speech" not in text and "Camera" not in text and "Calendar" not in text
    assert setup.required_missing(fake.perms) == ["accessibility", "input_monitoring", "microphone"]


def test_setup_and_doctor_never_request_speech():
    for f in ("spacedive/setup.py", "spacedive/doctor.py"):
        assert "requestAuthorization" not in (ROOT / f).read_text(), f


def test_doctor_request_asks_microphone_only(monkeypatch):
    """--fix inside the app: the macOS calls are fakes; Speech's request would raise."""
    asked: list[str] = []
    speech = types.SimpleNamespace(SFSpeechRecognizer=types.SimpleNamespace(
        requestAuthorization_=lambda cb: (_ for _ in ()).throw(AssertionError("Speech asked")),
        authorizationStatus=lambda: 0))
    av = types.SimpleNamespace(AVMediaTypeAudio="soun", AVMediaTypeVideo="vide", AVCaptureDevice=types.SimpleNamespace(
        requestAccessForMediaType_completionHandler_=lambda kind, cb: asked.append(kind) or cb(True)))
    foundation = types.SimpleNamespace(NSDate=types.SimpleNamespace(dateWithTimeIntervalSinceNow_=lambda s: s),
                                       NSRunLoop=types.SimpleNamespace(currentRunLoop=lambda: types.SimpleNamespace(
                                           runUntilDate_=lambda d: None)))
    for name, mod in (("Speech", speech), ("AVFoundation", av), ("Foundation", foundation)):
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setattr(doctor, "probe", lambda: {"probed": True})
    assert doctor.request({"microphone": "not_asked", "speech": "not_asked", "camera": "not_asked",
                           "accessibility": True, "input_monitoring": True}, wait_s=1) == {"probed": True}
    assert asked == ["soun"]


# ------------------------------------------------------------------ doctor (spacedive/doctor.py)

@pytest.mark.parametrize("speech", ["not_asked", "denied", "restricted", "unknown"])
@pytest.mark.parametrize("other", ["not_asked", "denied", "restricted"])
def test_doctor_never_marks_optional_permissions_missing(speech, other):
    perms = {**CORE_ON, "speech": speech, "camera": other,
             "automation": {"Notes": other, "Reminders": other, "Calendar": "not_running"}}
    checks = doctor.evaluate(perms, "Spacedive", 15, "/Applications/Spacedive.app", vision=False)
    optional = [c for c in checks if c.id in ("speech", "camera") or c.id.startswith("automation_")]
    want = {"speech", "automation_notes", "automation_reminders", "automation_calendar"}
    assert {c.id for c in optional} - {"camera"} == want  # camera: only in builds with the camera route
    assert all(c.status != "missing" and not c.required for c in optional)
    assert doctor.ready(checks) and doctor.to_fix(checks) == []
    assert "MISSING" not in doctor.render(checks, "Spacedive")


def test_doctor_speech_row_says_optional():
    by = lambda st: {c.id: c for c in doctor.evaluate({**CORE_ON, "speech": st}, "Spacedive", 15, vision=False)}["speech"]  # noqa: E731
    assert by("granted").status == "ok" and "optional" in by("granted").label
    assert by("not_asked").status == "optional" and by("not_asked").fix == ""   # nothing to click: it is not needed
    assert by("denied").detail.startswith("denied") and "> Speech Recognition: turn on Spacedive." in by("denied").fix


def test_doctor_fix_does_not_run_the_app_for_speech_alone(tmp_path):
    ran, opened = [], []
    checks = doctor.evaluate({**CORE_ON, "speech": "not_asked", "camera": "not_asked"}, "Spacedive", 15, vision=False)
    doctor.fix(checks, opener=opened.append, app=tmp_path / "Spacedive.app", run=lambda *a, **k: ran.append(a),
               holder="Spacedive", out=lambda *_: None)
    assert ran == [] and opened == []


def test_status_line_is_all_on_without_speech(tmp_path):
    rt = tmp_path / "runtime"
    rt.mkdir()
    (rt / "permissions.json").write_text('{"time": "2026-12-16 09:00", "perms": {"accessibility": true, '
                                         '"input_monitoring": true, "microphone": "granted", "speech": "not_asked"}}')
    assert easyrun.permissions_line(tmp_path, Path("/Applications/Spacedive.app")).startswith("all on")


# ------------------------------------------------------------------ Info.plist texts

def test_info_plist_names_no_apps_and_speech_is_live_text():
    out = subprocess.run(["sh", str(ROOT / "apps/mac/app/info-plist.sh"), "Spacedive", "app.spacedive", "1.0"],
                         capture_output=True, check=True).stdout
    p = plistlib.loads(out)
    for word in ("Calendar", "Notes", "Reminders"):
        assert word not in p["NSAppleEventsUsageDescription"]
    assert p["NSAppleEventsUsageDescription"] == "Spacedive shows approval questions and works with your apps when you ask it to."
    assert "live" in p["NSSpeechRecognitionUsageDescription"] and "NSCameraUsageDescription" in p


def test_install_app_plist_matches():
    s = (ROOT / "apps/mac/app/install-app.sh").read_text()
    events = re.search(r"<key>NSAppleEventsUsageDescription</key><string>([^<]*)</string>", s).group(1)
    assert not any(w in events for w in ("Calendar", "Notes", "Reminders"))
    assert "live" in re.search(r"<key>NSSpeechRecognitionUsageDescription</key><string>([^<]*)</string>", s).group(1)


