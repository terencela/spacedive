"""First-start permissions never loop.

Seen on a real Mac: the long-running app process kept reading Accessibility / Input Monitoring as off after the
switches went on, so the osascript dialogs came back about 100 times and every restart asked again, while a fresh
process (`doctor --probe-json`) said both were on. These tests run that exact situation with fakes."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from spacedive import setup

ROOT = Path(__file__).resolve().parents[1]
STALE = {"accessibility": False, "input_monitoring": False, "microphone": "granted", "speech": "granted", "screen_recording": False}
FRESH_ON = {"accessibility": True, "input_monitoring": True, "microphone": "granted", "speech": "granted", "screen_recording": False}


class Launch:
    """One start of the app. `state` (the data folder) carries over between launches, like the real disk."""

    def __init__(self, data: Path, in_process: dict, fresh: dict | None, buddy: bool = False, wall: float = 1_000_000.0,
                 wait: str = "Done"):
        self.data, self.in_process, self.fresh, self.buddy, self.t, self.wait = data, dict(in_process), fresh, buddy, wall, wait
        self.log: list[tuple] = []
        self.mono = 0.0

    def mac(self) -> setup.Mac:
        def wait_dialog(text, buttons, default, until):
            self.log.append(("wait", text))
            for _ in range(200):  # the real dialog polls twice a second for 100 s
                self.mono += 0.5
                if until():
                    return "auto"
            return self.wait

        def fresh():
            self.log.append(("fresh",))
            return dict(self.fresh) if self.fresh is not None else None

        def tick():
            return self.mono

        return setup.Mac(notify=lambda m: self.log.append(("notify", m)), speak=lambda *a, **k: None,
                         dialog=lambda text, buttons, default: self.log.append(("dialog", text)) or default,
                         wait_dialog=wait_dialog, open_url=lambda u: self.log.append(("open", u)),
                         probe=lambda: dict(self.in_process), has=lambda p: setup.granted(self.in_process, p),  # stale: never flips
                         request=lambda p: self.log.append(("request", p)), ask_mic_and_speech=lambda p: dict(p),
                         relaunch=lambda: self.log.append(("relaunch",)) or True, fresh_probe=fresh,
                         buddy_ok=lambda: self.buddy, clock=tick, wall=lambda: self.t, data=self.data)

    def run(self) -> str:
        return setup.ensure_permissions(self.mac())

    def count(self, kind: str) -> int:
        return sum(1 for e in self.log if e[0] == kind)


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "_bundle_path", lambda: "/Applications/Spacedive.app")
    monkeypatch.delenv(setup.ONBOARDING_ENV, raising=False)
    return tmp_path


def test_stale_in_process_check_but_fresh_probe_says_granted_shows_no_dialog(data):
    launch = Launch(data, STALE, FRESH_ON)
    assert launch.run() == "relaunch"                       # one restart so this process's event tap works
    assert launch.count("dialog") == 0 and launch.count("wait") == 0 and launch.count("open") == 0
    saved = json.loads((data / "runtime" / "permissions.json").read_text())["perms"]
    assert saved["accessibility"] is True and saved["input_monitoring"] is True


def test_restarted_process_still_stale_does_not_restart_again(data):
    first = Launch(data, STALE, FRESH_ON)
    assert first.run() == "relaunch"
    for i in range(5):                                      # the relaunched process (and any after it) reads stale too
        again = Launch(data, STALE, FRESH_ON, wall=1_000_000.0 + 2 + i)
        assert again.run() == "ok"
        assert again.count("relaunch") == 0 and again.count("dialog") == 0


def test_restart_allowed_again_only_after_the_window(data):
    assert Launch(data, STALE, FRESH_ON).run() == "relaunch"
    assert Launch(data, STALE, FRESH_ON, wall=1_000_000.0 + setup.RELAUNCH_WINDOW_S - 1).run() == "ok"
    assert Launch(data, STALE, FRESH_ON, wall=1_000_000.0 + setup.RELAUNCH_WINDOW_S + 1).run() == "relaunch"


def test_dialog_closes_when_a_fresh_probe_sees_the_switch_although_this_process_never_does(data):
    # No fresh answer at start (switch really off), then the person turns it on; this process keeps reading "off".
    launch = Launch(data, {**STALE, "accessibility": True}, None)
    answers = iter([None] + [FRESH_ON] * 50)
    m = launch.mac()
    m.fresh_probe = lambda: (launch.log.append(("fresh",)), next(answers))[1]
    assert setup.ensure_permissions(m) == "relaunch"        # Input Monitoring on: one restart for the talk key
    assert launch.count("dialog") == 1 and launch.count("wait") == 1
    # fresh probes are throttled (each starts the app hidden): not one per 0.5 s poll
    assert launch.count("fresh") <= 4


def test_same_dialog_never_twice_in_one_run_and_not_again_next_launch(data):
    off = {**STALE, "accessibility": True}
    first = Launch(data, off, None, wait="Done")               # Done pressed, switch still really off
    assert first.run() == "ok"                                # starts anyway: no restart loop
    assert first.count("dialog") == 1 and first.count("relaunch") == 0
    assert "Input Monitoring is still off" in [e[1] for e in first.log if e[0] == "notify"][-1]
    for _ in range(3):                                        # later launches: remembered, no dialog
        nxt = Launch(data, off, None)
        assert nxt.run() == "ok" and nxt.count("dialog") == 0 and nxt.count("wait") == 0 and nxt.count("notify") == 1
    st = json.loads(setup.state_path(data).read_text())
    assert "input_monitoring" in st["asked"]


def test_a_switch_seen_on_is_forgotten_so_turning_it_off_later_asks_once_more(data):
    off = {**STALE, "accessibility": True}
    Launch(data, off, None).run()
    Launch(data, {**off, "input_monitoring": True}, None).run()
    assert "input_monitoring" not in json.loads(setup.state_path(data).read_text())["asked"]
    assert Launch(data, off, None).run() == "ok"


def test_buddy_available_uses_onboarding_window_not_osascript(data, monkeypatch):
    import os

    launch = Launch(data, {**STALE, "accessibility": True}, None, buddy=True)
    assert launch.run() == "ok"
    assert launch.count("dialog") == 0 and launch.count("wait") == 0
    assert os.environ[setup.ONBOARDING_ENV] == "permissions"
    monkeypatch.delenv(setup.ONBOARDING_ENV)
    nxt = Launch(data, {**STALE, "accessibility": True}, None, buddy=True)
    assert nxt.run() == "ok" and setup.ONBOARDING_ENV not in os.environ   # already shown: not opened again by itself


def test_screen_recording_is_never_asked(data):
    launch = Launch(data, {**FRESH_ON, "screen_recording": False}, None)
    assert launch.run() == "ok" and launch.log == []
    assert "screen_recording" not in setup.required_missing({"screen_recording": False})


def test_buddy_permission_event_restarts_once_after_input_monitoring(data):
    def mac(t):
        return Launch(data, STALE, None, wall=t).mac()

    assert setup.on_buddy_permission("accessibility", True, mac(1_000_000.0)) == ""
    assert setup.on_buddy_permission("input_monitoring", True, mac(1_000_000.0)) == "relaunch"
    assert setup.resume_page(data) == "permissions" and setup.resume_page(data) == ""
    assert setup.on_buddy_permission("input_monitoring", True, mac(1_000_010.0)) == ""   # not a second time


def test_main_opens_onboarding_on_the_permissions_page(data, monkeypatch):
    from spacedive import config, main

    monkeypatch.setattr(config, "DATA", data)
    monkeypatch.setenv(setup.ONBOARDING_ENV, "permissions")
    assert main.onboarding_page(onboarded=True) == "permissions"
    assert main.onboarding_page(onboarded=True) is None          # read once
    assert main.onboarding_page(onboarded=False) == ""


def test_onboarding_swift_sends_flips_and_keeps_screen_recording_optional():
    s = (ROOT / "apps/mac/buddy/Onboarding.swift").read_text()
    assert '"event": "permission"' in s and "requiredCases" in s and "self != .screen" in s
    assert "func open(page: String?)" in s
    m = (ROOT / "apps/mac/buddy/main.swift").read_text()
    assert 'page: msg["page"] as? String' in m
