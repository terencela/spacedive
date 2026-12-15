"""Our own versions of typing, the Codex check, the talk chord and takeover, plus the small privacy items:
background mode ignores your input, the takeover tap turns itself back on, the log is private, secrets are not kept.
No screen, no real Codex, no real event tap."""
from __future__ import annotations

import os
import stat
import subprocess

import pytest

from spacedive import applog, control
from spacedive.act import run_mode
from spacedive.act import typing as typ
from spacedive.brain import providers
from spacedive.voice import hotkey as h


# ------------------------------------------------------------------ 1. typing


def test_typing_outcomes_and_timings_are_ours():
    assert (typ.PLACED, typ.SET_VALUE, typ.KEYS) == ("placed", "set-value", "keys")
    assert typ.FRONT_GRACE_S == 0.6 and typ.FRONT_CHECK_EVERY_S == 0.025
    e = typ.not_in_front(7, "safari")
    assert isinstance(e, RuntimeError)
    assert str(e) == "Typing stopped: Safari is not in front, so the keys would land somewhere else."


def test_front_within_polls_at_our_pace():
    slept, fronts = [], iter([1, 1, 7])
    assert typ.front_within(7, front=lambda: next(fronts), sleep=slept.append)
    assert slept == [typ.FRONT_CHECK_EVERY_S] * 2


# ------------------------------------------------------------------ 2. Codex (ChatGPT plan)


def test_sign_in_states_and_words():
    assert providers.read_sign_in(0, "Logged in using ChatGPT") == "plan"
    assert providers.read_sign_in(0, "Logged in using an API key - sk-***") == "key"
    assert providers.read_sign_in(1, "Logged in using ChatGPT") == "out"  # a failed command never counts as signed in
    assert providers.read_sign_in(0, "You are logged out") == "out"
    assert providers.read_sign_in(0, "") == "unclear"
    assert providers.sign_in_line("plan") == "Signed in to ChatGPT"
    assert providers.sign_in_line("key").startswith("Codex uses an API key here, not your ChatGPT plan")
    assert providers.sign_in_line("out") == "Codex isn't signed in. Open Terminal and run: codex login"


def test_codex_env_is_minimal(tmp_path):
    exe = tmp_path / "codex"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    env = providers.child_env(str(exe), {"HOME": "/h", "USER": "u", "LANG": "de_CH.UTF-8", "TMPDIR": "/t",
                                         "CODEX_HOME": "/c", "https_proxy": "p", "SSL_CERT_FILE": "/ca",
                                         "SHELL": "/bin/zsh", "TERM": "xterm", "LOGNAME": "u", "OPENAI_API_KEY": "sk-x",
                                         "ANTHROPIC_API_KEY": "k", "PATH": "/evil"})
    assert set(env) == {"HOME", "USER", "LANG", "TMPDIR", "CODEX_HOME", "https_proxy", "SSL_CERT_FILE", "PATH"}
    assert env["PATH"].split(os.pathsep)[0] == str(tmp_path) and "/evil" not in env["PATH"]


def test_lock_check_files_and_folders(tmp_path):
    f = tmp_path / "codex"
    f.write_text("x")
    f.chmod(0o755)
    assert providers._locked(f, folder=False)
    f.chmod(0o775)  # group may write the file itself: refused
    assert not providers._locked(f, folder=False)
    f.chmod(0o757)
    assert not providers._locked(f, folder=False)
    tmp_path.chmod(0o755)
    assert providers._locked(tmp_path, folder=True)


def test_codex_search_takes_path_first_then_our_folders(tmp_path, monkeypatch):
    first, second = tmp_path / "a", tmp_path / "b"
    for d in (first, second):
        d.mkdir(mode=0o755)
        (d / "codex").write_text("#!/bin/sh\n")
        (d / "codex").chmod(0o755)
    monkeypatch.setattr(providers, "_known_folders", lambda home: [str(second)])
    assert providers.find_codex({"PATH": str(first)}) == str(first / "codex")
    assert providers.find_codex({"PATH": "relative:."}) == str(second / "codex")
    (first / "codex").chmod(0o777)  # anyone may replace it: skipped
    assert providers.find_codex({"PATH": str(first)}) == str(second / "codex")


def test_codex_status_reports_state_and_fix(tmp_path, monkeypatch):
    exe = tmp_path / "bin" / "codex"
    exe.parent.mkdir(mode=0o755)
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    monkeypatch.setenv("SPACEDIVE_CODEX_BIN", str(exe))
    run = lambda argv, **k: subprocess.CompletedProcess(argv, 0, "Logged in using an API key", "")  # noqa: E731
    st = providers.codex_status(run, fresh=True)
    assert st["login"] == "key" and not st["ok"] and st["fix"] == providers.SIGN_IN_WORDS["key"][1]
    providers._status_cache.clear()


# ------------------------------------------------------------------ 3. talk chord


ONE = [{"InputSourceKind": "Keyboard Layout"}, {"InputSourceKind": "Non Keyboard Input Method"}]
TWO = ONE + [{"InputSourceKind": "Input Mode"}]


def test_detect_layout_clash_is_a_small_reason_object():
    clash = h.detect_layout_clash(prefs=(None, TWO))
    assert clash and clash.keyboards == 2 and clash.label == "⌃Space"
    assert clash.moved_line() == "Your Mac switches keyboards with ⌃Space, so Spacedive listens on ⌃⇧Space."
    assert not h.detect_layout_clash(prefs=(None, ONE))
    off = {"60": {"enabled": 0, "value": {"parameters": [32, 49, 262144]}}}
    assert (49, h.FLAG_CONTROL) not in h.detect_layout_clash(prefs=(off, TWO)).switch_chords
    assert not h.detect_layout_clash(h.SPACE_KEYCODE, h.FLAG_CONTROL | h.FLAG_SHIFT, (None, TWO))


# ------------------------------------------------------------------ 4. takeover


def test_takeover_presets_and_old_values():
    assert control.TAKEOVER_PRESETS == ("quick", "steady", "never")
    assert [control.preset_name(v) for v in ("strict", "assistive", "off", "", "nonsense")] == \
        ["quick", "steady", "never", "quick", "quick"]


def test_quick_grab_rule_is_distance_in_time():
    t = control.Takeover("quick")
    assert not t.feed("move", False, 0.0, at=(0, 0))
    assert not t.feed("move", False, 0.1, at=(20, 0))  # 20 pt: under a control's width
    assert t.feed("move", False, 0.15, at=(24, 0))
    t = control.Takeover("quick")
    assert not t.feed("move", False, 0.0, at=(0, 0)) and not t.feed("move", False, 0.3, at=(24, 0))  # too slow
    blind = control.Takeover("quick")
    assert [blind.feed("move", False, i * 0.05) for i in range(4)] == [False, False, False, True]


def test_background_mode_ignores_your_input_but_not_drive():
    with run_mode.forced("background"):
        w = control.takeover_watch(on_takeover=lambda: None, preset="quick", use_tap=False)
        assert w.decide.preset == "never" and not w.event("click", ours=False) and not w.event("key", ours=False)
    with run_mode.forced("drive"):
        assert control.takeover_watch(on_takeover=lambda: None, preset="quick", use_tap=False).event("key", ours=False)
    assert control.effective_preset("steady", "dry_run") == "steady"


def test_tap_turns_itself_back_on():
    calls = []
    enable = lambda tap, on: calls.append((tap, on))  # noqa: E731
    assert control.revive_tap(control.TAP_OFF_TIMEOUT, "tap", enable) and control.revive_tap(control.TAP_OFF_INPUT, "tap", enable)
    assert not control.revive_tap(5, "tap", enable)  # a mouse move is not a notice
    assert calls == [("tap", True), ("tap", True)]
    import Quartz  # type: ignore

    assert (control.TAP_OFF_TIMEOUT, control.TAP_OFF_INPUT) == (Quartz.kCGEventTapDisabledByTimeout & 0xFFFFFFFF,
                                                                Quartz.kCGEventTapDisabledByUserInput & 0xFFFFFFFF)


# ------------------------------------------------------------------ small items


def test_log_file_is_private(tmp_path, monkeypatch):
    monkeypatch.setenv("SPACEDIVE_LOG_DIR", str(tmp_path))
    monkeypatch.delenv("SPACEDIVE_LOG", raising=False)
    applog.log_path().parent.mkdir(parents=True, exist_ok=True)
    applog.log_path().write_text("")
    applog.log_path().chmod(0o644)  # an older log, readable by others
    applog.info("test", "hello")
    assert stat.S_IMODE(applog.log_path().stat().st_mode) == 0o600
