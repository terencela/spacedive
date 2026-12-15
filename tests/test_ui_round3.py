"""Round 3 UI: the listening bubble / working bar messages (spacedive/pointer/buddy.py), Settings (spacedive/settings.py),
the talk key choice (spacedive/voice/hotkey.py) and the microphone level (spacedive/voice/live_speech.py). Fakes only:
no buddy process, no Keychain, no network, no microphone."""
from __future__ import annotations

import json
import os
import stat

import httpx
import pytest

from spacedive.pointer import buddy as buddy_mod


class FakeBuddy(buddy_mod.Buddy):
    def __init__(self) -> None:
        super().__init__()
        self.sent: list[dict] = []

    def send(self, **msg: object) -> bool:  # type: ignore[override]
        self.sent.append(dict(msg))
        return True

    def bubble(self) -> list[dict]:
        """Only the bubble's messages (not the cursor's show/hide/state)."""
        return [m for m in self.sent if m["cmd"] not in ("show", "hide", "state")]

    def cmds(self) -> list[str]:
        return [m["cmd"] for m in self.bubble()]

    @property
    def last(self) -> dict:
        return self.bubble()[-1]


# ---------------------------------------------------------------- the working bar's words

@pytest.mark.parametrize("said,shown", [
    ("open Gmail", "Opening Gmail"),
    ("can you move the crit to tomorrow?", "Moving the crit to tomorrow"),
    ("Hey Spacedive, draft a new email to Andrew", "Drafting a new email to Andrew"),
    ("please put the whale clip first", "Putting the whale clip first"),
    ("make it a list", "Making it a list"),
    ("play the game yourself", "Playing the game yourself"),
    ("öffne Gmail", "Öffne Gmail"),
    ("what is on my calendar", "What is on my calendar"),
    ("", ""),
])
def test_doing_turns_a_command_into_what_it_does_now(said, shown):
    assert buddy_mod.doing(said) == shown


def test_short_error_keeps_the_first_sentence_and_stays_short():
    assert buddy_mod.short_error("I couldn't find the Send button. Try again.") == "I couldn't find the Send button."
    long = "x" * 200
    assert len(buddy_mod.short_error(long)) <= 72 and buddy_mod.short_error(long).endswith("…")


# ---------------------------------------------------------------- the bubble's life

def test_press_speak_release_work_done():
    b = FakeBuddy()
    b.state("listening", "…")                   # key down: OVERLAY.set("listening", "…")
    b.state("listening", "open gmail")          # partial
    b.state("idle")                             # release: OVERLAY.hide()
    b.state("thinking")                         # _buddy_busy()
    assert b.cmds() == ["listen_start", "partial", "listen_end", "working"]
    pending = b.last
    assert pending["task"] is False and pending["text"] == "Opening gmail"
    b.begin("open Gmail")                       # exec_plan starts the task
    assert b.sent[-1] == {"cmd": "working", "text": "Opening Gmail", "task": True}
    b.state("idle")                             # a hide during the task does not end the bar
    assert b.last["cmd"] == "working"
    b.finish("Opening Gmail.")
    assert b.sent[-1] == {"cmd": "done", "text": ""} and b.phase == "hidden"


def test_failed_task_shows_a_short_error_and_ignored_just_leaves():
    b = FakeBuddy()
    b.begin("send it")
    b.finish("I couldn't find the Send button. The window changed.", failed=True)
    assert b.sent[-1] == {"cmd": "error", "text": "I couldn't find the Send button."}
    b.begin("hm")
    b.finish("ignored: shortcut idle")
    assert b.sent[-1]["cmd"] == "dismiss"
    b.begin("x")
    b.finish("")
    assert b.sent[-1]["cmd"] == "dismiss"


def test_release_without_a_command_dismisses_quietly():
    b = FakeBuddy()
    b.state("listening", "…")
    b.state("idle")
    b.state("thinking")
    b.state("idle")  # empty final: OVERLAY.hide()
    assert b.cmds()[-1] == "dismiss" and b.phase == "hidden"


def test_final_transcript_updates_the_pending_bar():
    b = FakeBuddy()
    b.state("listening", "move the")
    b.state("idle")
    b.state("thinking")
    b.state("heard", "move the crit to tomorrow")
    assert b.last == {"cmd": "working", "text": "Moving the crit to tomorrow", "task": False}


def test_task_started_mid_sentence_keeps_the_bubble_until_release():
    b = FakeBuddy()
    b.state("listening", "open notes")
    b.begin("open notes")                       # PartialController fires while the key is held
    assert b.phase == "listening"
    b.state("listening", "open notes and write hello")
    assert b.cmds().count("listen_start") == 1  # no second bubble
    b.state("idle")
    assert b.phase == "working"


def test_task_that_ends_while_still_holding_shows_nothing():
    b = FakeBuddy()
    b.state("listening", "open notes")
    b.begin("open notes")
    b.finish("Opening Notes.")
    assert b.sent[-1]["cmd"] == "working_clear" and b.phase == "listening"


def test_speech_error_while_holding_is_shown():
    b = FakeBuddy()
    b.state("listening", "…")
    b.state("error", "Microphone not authorized for this process (no prompt).")
    assert b.last["cmd"] == "error"


def test_level_is_clamped_and_throttled():
    from spacedive.pointer.level import Throttle

    sent, clock = [], [100.0]
    t = Throttle(sent.append, clock=lambda: clock[0])
    assert t(1.7) and sent[-1] == 1.0
    assert not t(0.2)                       # same instant: skipped
    clock[0] += 0.05
    assert t(0.2) and sent[-1] == 0.2
    clock[0] += 0.05
    assert not t(0.205)                     # tiny change: skipped
    assert t(-1) and sent[-1] == 0.0        # a drop to 0 always goes through


def test_stop_event_cancels_the_task(monkeypatch):
    from spacedive import control

    hit = []
    monkeypatch.setattr(control, "cancel_task", lambda: hit.append(1) or 1)
    buddy_mod._on_event({"event": "stop"})
    assert hit == [1]


def test_buddy_dispatches_stop_from_the_swift_side(monkeypatch):
    from spacedive import control

    hit = []
    monkeypatch.setattr(control, "cancel_task", lambda: hit.append(1) or 1)
    b = FakeBuddy()
    b.handlers.append(buddy_mod._on_event)
    b.dispatch('{"event": "stop"}\n')
    assert hit == [1]


# ---------------------------------------------------------------- microphone level

def test_level_from_samples():
    import numpy as np

    from spacedive.voice.live_speech import level_from_samples

    assert level_from_samples([]) == 0.0
    assert level_from_samples(np.zeros(512)) == 0.0
    quiet = level_from_samples(np.full(512, 0.003, dtype=np.float32))
    loud = level_from_samples(np.full(512, 0.3, dtype=np.float32))
    assert 0.0 <= quiet < 0.3 < loud <= 1.0


@pytest.mark.skipif(not hasattr(os, "uname") or os.uname().sysname != "Darwin", reason="AVFoundation")
def test_buffer_level_reads_an_avaudio_buffer():
    from AVFoundation import AVAudioFormat, AVAudioPCMBuffer  # type: ignore  (a buffer in memory, no microphone)

    from spacedive.voice.live_speech import buffer_level

    fmt = AVAudioFormat.alloc().initStandardFormatWithSampleRate_channels_(16000.0, 1)
    buf = AVAudioPCMBuffer.alloc().initWithPCMFormat_frameCapacity_(fmt, 256)
    buf.setFrameLength_(256)
    assert buffer_level(buf) == 0.0
    ch = buf.floatChannelData()[0]
    for i in range(256):
        ch[i] = 0.25 if i % 2 else -0.25
    assert buffer_level(buf) > 0.8


# ---------------------------------------------------------------- talk key

def test_talk_key_choices():
    from spacedive.voice import hotkey

    assert hotkey.talk_key("", "ISO").keycodes == {hotkey.ISO_SECTION}
    ro = hotkey.talk_key("right_option")
    assert ro.keycodes == {61} and ro.is_modifier and ro.flag == hotkey.FLAG_OPTION
    fn = hotkey.talk_key("fn")
    assert fn.keycodes == {63} and fn.flag == hotkey.FLAG_FN
    assert hotkey.talk_key("f5").keycodes == {96} and not hotkey.talk_key("f5").is_modifier
    rec = hotkey.talk_key("key:49:1048576")  # ⌘Space
    assert rec.keycodes == {49} and rec.mods == 0x100000
    assert rec.matches_down(49, 0x100000) and not rec.matches_down(49, 0)
    assert hotkey.talk_key("key:nonsense", "ANSI").keycodes == {hotkey.ANSI_GRAVE}


def test_talk_key_reads_the_environment(monkeypatch):
    from spacedive.voice import hotkey

    monkeypatch.setenv("SPACEDIVE_TALK_KEY", "f5")
    assert hotkey.talk_key().keycodes == {96}


# ---------------------------------------------------------------- settings file

@pytest.fixture
def env_file(tmp_path, monkeypatch):
    p = tmp_path / "Spacedive" / ".env"
    monkeypatch.setenv("SPACEDIVE_SETTINGS_FILE", str(p))
    monkeypatch.setenv("SPACEDIVE_NO_KEYCHAIN", "1")
    monkeypatch.setenv("HOME", str(tmp_path))  # spacedive/login.py writes under HOME
    from spacedive import settings

    monkeypatch.setattr(settings, "running", lambda: [])
    return p


def test_write_env_keeps_comments_order_and_is_private(env_file):
    from spacedive import settings

    env_file.parent.mkdir(parents=True)
    env_file.write_text("# mine\nOPENROUTER_API_KEY=sk-or-abc\nTTS_ENGINE=say\nAUTODO_TALK=all\nTTS_ENGINE=dup\n")
    settings.set_value("voice", "elevenlabs")
    settings.set_value("talk", "everything")
    text = env_file.read_text()
    assert text.splitlines()[:3] == ["# mine", "OPENROUTER_API_KEY=sk-or-abc", "TTS_ENGINE=elevenlabs"]
    assert "TTS_ENGINE=dup" not in text and "AUTODO_TALK" not in text and "SPACEDIVE_TALK=all" in text
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600


def test_settings_defaults_and_round_trip(env_file):
    from spacedive import settings

    cur = settings.current()
    assert cur == {"voice": "say", "talk": "answers", "language": "auto", "talk_key": "section", "vision": "auto",
                   "local": "off", "login": "off", "mouse_speed": "fast",
                   "click_with": "mouse", "guide": "ask", "mode": "drive", "provider": "auto", "takeover": "quick",
                   "talk_combo": "auto"}
    for name, value, stored in (("language", "de", "de"), ("talk_key", "key:49:1048576", "key:49:1048576"),
                                ("vision", "on", "always"), ("local", "on", "on"), ("voice", "free", "kokoro"),
                                ("talk", "silent", "off")):
        r = settings.set_value(name, value)
        assert r["ok"] and r["value"] == stored and r["restart"] is False
        assert settings.current()[name] == stored
    assert "SPACEDIVE_LOCAL=1" in env_file.read_text()
    settings.set_value("language", "auto")
    settings.set_value("local", "off")
    text = env_file.read_text()
    assert "SPACEDIVE_LANG" not in text and "SPACEDIVE_LOCAL" not in text


def test_settings_refuse_bad_values(env_file):
    from spacedive import settings

    for name, value in (("voice", "robot"), ("talk_key", "key:999"), ("nope", "x"), ("language", "xx")):
        with pytest.raises(ValueError):
            settings.set_value(name, value)
    with pytest.raises(ValueError):
        settings.write_env({"BAD NAME": "x"})
    with pytest.raises(ValueError):
        settings.write_env({"OK": "a\nINJECTED=1"})


def test_config_reads_the_settings_file(env_file, tmp_path):
    import subprocess
    import sys

    from spacedive import settings

    settings.set_value("talk", "all")
    env = {k: v for k, v in os.environ.items() if k not in ("SPACEDIVE_TALK", "AUTODO_TALK", "SPACEDIVE_TALK")}
    env["SPACEDIVE_SETTINGS_FILE"] = str(env_file)
    out = subprocess.run([sys.executable, "-c", "import os, spacedive.config; print(os.environ.get('SPACEDIVE_TALK'))"],
                         env=env, capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "all", out.stderr


def test_keys_go_to_the_file_when_the_keychain_is_off_and_show_only_the_end(env_file):
    from spacedive import settings

    where = settings.store_key("elevenlabs", "  sk_0123456789abcdef0123456789abcd  ")
    assert where == "file" and settings.key_ending("elevenlabs") == "abcd"
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    assert settings.snapshot()["keys"] == {"openrouter": "", "elevenlabs": "abcd", "gemini": ""}
    with pytest.raises(ValueError):
        settings.store_key("elevenlabs", "not a key")
    settings.remove_key("elevenlabs")
    assert settings.key_ending("elevenlabs") == ""


def test_keychain_accounts_are_separate_and_safe():
    from spacedive import keychain

    calls = []

    class Run:
        def __call__(self, args, **kw):
            calls.append((args, kw.get("input")))
            return type("R", (), {"returncode": 0, "stdout": "k" * 30 + "\n", "stderr": ""})()

    os.environ.pop("SPACEDIVE_NO_KEYCHAIN_TMP", None)
    old = os.environ.get("SPACEDIVE_NO_KEYCHAIN")
    os.environ["SPACEDIVE_NO_KEYCHAIN"] = "0"
    try:
        assert keychain.read(Run(), account="elevenlabs") == "k" * 30
        assert "elevenlabs" in calls[-1][0]
        assert keychain.write("k" * 30, Run(), account="gemini")
        assert "-a gemini" in calls[-1][1] and "Spacedive Gemini key" in calls[-1][1]
        assert keychain.write("k" * 30, Run(), account="x -s evil") is False
    finally:
        os.environ["SPACEDIVE_NO_KEYCHAIN"] = old or "1"


def test_validate_keys_with_fake_servers(env_file):
    from spacedive import settings

    def client(code):
        return httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(code)))

    assert settings.validate("elevenlabs", "k" * 30, client=client(200)) == "ok"
    assert settings.validate("elevenlabs", "k" * 30, client=client(401)) == "invalid"
    assert settings.validate("gemini", "k" * 30, client=client(400)) == "invalid"
    assert settings.validate("gemini", "", client=client(200)) == "missing"
    settings.set_value("local", "on")
    assert settings.validate("gemini", "k" * 30, client=client(200)) == "unreachable"  # local only: nothing sent


def test_login_toggle_uses_the_launch_agent(env_file, tmp_path):
    from spacedive import login, settings

    app = tmp_path / "Spacedive.app"
    settings.set_login(True, app=app)
    assert login.enabled() and login.target() == str(app) and settings.current()["login"] == "on"
    settings.set_login(False)
    assert not login.enabled()


def test_cli_get_and_set_json(env_file, capsys):
    from spacedive import settings

    assert settings.main(["set", "talk", "all"]) == 0
    assert json.loads(capsys.readouterr().out)["value"] == "all"
    assert settings.main(["get", "--json"]) == 0
    snap = json.loads(capsys.readouterr().out)
    assert snap["settings"]["talk"] == "all" and snap["running"] is False
    assert settings.main(["set", "talk", "loud"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_open_window_without_the_binary_says_how_to_build(env_file, monkeypatch, tmp_path, capsys):
    from spacedive import settings

    monkeypatch.setattr(settings, "buddy_exe", lambda: tmp_path / "missing")
    assert settings.open_window() is False
    assert "build-buddy.sh" in capsys.readouterr().err


def test_open_window_starts_its_own_process(env_file, monkeypatch, tmp_path):
    from spacedive import settings

    exe = tmp_path / "spacedive-buddy"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    started = []
    monkeypatch.setattr(settings, "buddy_exe", lambda: exe)
    monkeypatch.setattr(settings.subprocess, "Popen", lambda args, **kw: started.append((args, kw)))
    assert settings.open_window()
    args, kw = started[0]
    assert args == [str(exe), "--settings"] and kw["start_new_session"] and "SPACEDIVE_PY" in kw["env"]


def test_menubar_has_settings():
    from spacedive.voice.menubar import SETTINGS_TITLE, MenuBar

    assert SETTINGS_TITLE in MenuBar(lambda: None, lambda: None).titles()


def test_main_routes_settings_to_the_cli(monkeypatch):
    import sys

    from spacedive import main as jmain
    from spacedive import settings

    seen = []
    monkeypatch.setattr(settings, "main", lambda argv: seen.append(argv) or 0)
    monkeypatch.setattr(sys, "argv", ["spacedive", "settings", "get"])
    assert jmain.main() == 0 and seen == [["get"]]


def test_mouse_speed_setting_round_trips(tmp_path, monkeypatch):
    from spacedive import settings

    assert settings.FIELDS["mouse_speed"].env == "SPACEDIVE_MOUSE_SPEED"
    assert settings.FIELDS["mouse_speed"].default == "fast"
    assert set(settings.FIELDS["mouse_speed"].choices) == {"deliberate", "balanced", "fast"}
