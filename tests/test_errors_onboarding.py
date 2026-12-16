"""Onboarding: a chosen model reaches the running engine, a failed save is shown as failed, and "Turn on" asks macOS
through the app first. Fakes only: no permission is ever requested, nothing restarts, no window opens."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

from spacedive import setup

ROOT = Path(__file__).resolve().parent.parent
SWIFT = (ROOT / "apps/mac/buddy/Onboarding.swift").read_text()


# ------------------------------------------------------------------ "Turn on" asks macOS first


def test_request_asks_once_and_never_for_a_switch_that_is_on():
    asked = []
    out = setup.request_one("accessibility", has=lambda p: False, ask=asked.append)
    assert out == {"ok": True, "perm": "accessibility", "asked": True, "on": False} and asked == ["accessibility"]
    asked.clear()
    out = setup.request_one("microphone", has=lambda p: True, ask=asked.append)
    assert out["asked"] is False and asked == []


def test_request_refuses_anything_else():
    ask = Mock(side_effect=AssertionError("never asked"))
    for perm in ("speech", "camera", "automation", ""):
        assert setup.request_one(perm, has=lambda p: False, ask=ask)["ok"] is False


def test_request_cli_answers_json_and_refuses_unknown_names():
    r = subprocess.run([sys.executable, "-m", "spacedive.setup", "request", "camera"], capture_output=True, text=True, timeout=60,
                       cwd=ROOT)
    assert r.returncode == 2 and json.loads(r.stdout.strip().splitlines()[-1])["ok"] is False


def test_swift_turn_on_asks_through_python_then_opens_the_pane():
    assert '["-m", "spacedive.setup", "request", id]' in SWIFT
    turn_on = SWIFT[SWIFT.index("func turnOn("):SWIFT.index("func stop()")]
    assert turn_on.index("requestPermission") < turn_on.rindex("openPane")
    assert 'Button("Turn on") { model.turnOn(k) }' in SWIFT
    for prompt in ("AXIsProcessTrustedWithOptions", "CGRequestListenEventAccess", "CGRequestScreenCaptureAccess", "requestAccess(for"):
        assert prompt not in SWIFT  # the window itself never prompts


# ------------------------------------------------------------------ a failed save is not "saved"


def test_swift_needs_ok_before_it_says_saved():
    save = SWIFT[SWIFT.index("func saveKey()"):SWIFT.index("func confirmBrain()")]
    assert '(r["ok"] as? Bool) == true' in save and "saveFailed" in save
    assert save.index('(r["ok"] as? Bool) == true') < save.index("self.keyEnding =")
    confirm = SWIFT[SWIFT.index("func confirmBrain()"):SWIFT.index("var canContinueBrain")]
    assert '(r["ok"] as? Bool) == true' in confirm and confirm.index("saveNote") < confirm.index("self.next()")
    assert 'saveFailed = "Could not save. See spacedive log"' in SWIFT


def test_the_helpers_answer_ok_when_they_saved(tmp_path, monkeypatch, capsys):
    from spacedive import settings

    monkeypatch.setenv("SPACEDIVE_SETTINGS_FILE", str(tmp_path / ".env"))
    monkeypatch.setenv("SPACEDIVE_NO_KEYCHAIN", "1")
    monkeypatch.setattr(settings, "running", lambda: [])
    assert settings.main(["set", "provider", "chatgpt"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("sk-or-v1-" + "1a2b3c4d" * 8 + "\n"))
    assert settings.main(["key", "openrouter"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


# ------------------------------------------------------------------ the engine picks up the new model


def test_swift_sends_model_changed_at_finish_only_when_something_was_saved():
    finish = SWIFT[SWIFT.index("func finish()"):]
    finish = finish[:finish.index("\n    }\n")]
    assert 'if self?.modelChanged == true { emit(["event": "model_changed"]) }' in finish
    assert finish.index("markOnboarded") < finish.index("model_changed")
    assert SWIFT.count("self.modelChanged = true") == 2  # a saved key, a confirmed choice


def test_model_changed_restarts_the_engine_once(tmp_path):
    relaunch = Mock(return_value=True)
    t = [1000.0]
    mac = setup.Mac(relaunch=relaunch, notify=Mock(), data=tmp_path, wall=lambda: t[0])
    assert setup.on_model_changed(mac) == "relaunch" and relaunch.call_count == 1
    t[0] += 10
    assert setup.on_model_changed(mac) == "" and relaunch.call_count == 1  # never twice in a minute
    t[0] += 120
    assert setup.on_model_changed(mac) == "relaunch"


def test_model_changed_without_an_app_says_restart(tmp_path):
    notes = []
    mac = setup.Mac(relaunch=lambda: False, notify=notes.append, data=tmp_path, wall=lambda: 5000.0)
    assert setup.on_model_changed(mac) == ""
    assert notes and ("starts again" in notes[0] or "Neustart" in notes[0])
