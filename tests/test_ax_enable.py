"""Chromium browsers and Electron apps are asked once to fill their Accessibility tree (AXManualAccessibility, or
AXEnhancedUserInterface for a Chromium browser that refuses it); native apps are never touched; what we turned on
goes off again on exit and after a crash. Fake apps only: no real app is touched."""
from __future__ import annotations

import pytest

from spacedive.see import ax_enable


class Apps:
    def __init__(self, apps: dict[int, tuple[str, str, float]], refuse=(), on=()):
        self.apps = apps
        self.flags: dict[tuple[int, str], bool] = {k: True for k in on}
        self.refuse = set(refuse)
        self.sets: list[tuple[int, str, bool]] = []

    def identity(self, pid):
        return self.apps.get(pid)

    def read(self, pid, attr):
        return self.flags.get((pid, attr))

    def set(self, pid, attr, value):
        self.sets.append((pid, attr, value))
        if (pid, attr) in self.refuse:
            return False
        self.flags[(pid, attr)] = value
        return True


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setenv("SPACEDIVE_AX_ENABLE", "on")
    ax_enable.reset()
    yield
    ax_enable.reset()


CHROME = ("com.google.Chrome", "/Applications/Google Chrome.app", 100.0)
MAIL = ("com.apple.mail", "/System/Applications/Mail.app", 50.0)


def electron_app(tmp_path):
    app = tmp_path / "Slack.app"
    (app / "Contents" / "Frameworks" / "Electron Framework.framework").mkdir(parents=True)
    return ("com.tinyspeck.slackmacgap", str(app), 70.0)


def test_chromium_gets_manual_accessibility_once(tmp_path):
    apps = Apps({11: CHROME})
    assert ax_enable.enable(11, apps=apps, data=tmp_path) == "flipped:AXManualAccessibility"
    assert ax_enable.enable(11, apps=apps, data=tmp_path) == ""
    assert apps.sets == [(11, "AXManualAccessibility", True)]
    assert (tmp_path / ax_enable.FILE).exists()


def test_electron_apps_too(tmp_path):
    apps = Apps({12: electron_app(tmp_path)})
    assert ax_enable.enable(12, apps=apps, data=tmp_path) == "flipped:AXManualAccessibility"


def test_native_apps_are_never_touched(tmp_path):
    apps = Apps({13: MAIL})
    assert ax_enable.enable(13, apps=apps, data=tmp_path) == "skipped"
    assert ax_enable.enable(13, apps=apps, data=tmp_path) == ""
    assert apps.sets == []


def test_a_page_that_showed_nothing_forces_it(tmp_path):
    apps = Apps({13: MAIL})
    assert ax_enable.enable(13, force=True, apps=apps, data=tmp_path) == "flipped:AXManualAccessibility"
    assert apps.sets == [(13, "AXManualAccessibility", True)]


def test_already_on_is_left_as_it_is(tmp_path):
    apps = Apps({11: CHROME}, on=[(11, "AXManualAccessibility")])
    assert ax_enable.enable(11, apps=apps, data=tmp_path) == "already"
    assert ax_enable.restore(apps=apps, data=tmp_path) == 0
    assert apps.sets == []  # someone else (VoiceOver, another tool) turned it on: never turned off by us


def test_enhanced_ui_only_when_manual_is_refused_and_only_for_chromium(tmp_path):
    apps = Apps({11: CHROME, 12: electron_app(tmp_path)},
                refuse=[(11, "AXManualAccessibility"), (12, "AXManualAccessibility")])
    assert ax_enable.enable(11, apps=apps, data=tmp_path) == "flipped:AXEnhancedUserInterface"
    assert ax_enable.enable(12, apps=apps, data=tmp_path) == "failed"
    assert (12, "AXEnhancedUserInterface", True) not in apps.sets


def test_a_failed_set_is_tried_again_later(tmp_path):
    t = [1000.0]
    apps = Apps({12: electron_app(tmp_path)}, refuse=[(12, "AXManualAccessibility")])
    assert ax_enable.enable(12, apps=apps, data=tmp_path, clock=lambda: t[0]) == "failed"
    assert ax_enable.enable(12, apps=apps, data=tmp_path, clock=lambda: t[0]) == ""
    t[0] += ax_enable.RETRY_S + 1
    apps.refuse.clear()
    assert ax_enable.enable(12, apps=apps, data=tmp_path, clock=lambda: t[0]) == "flipped:AXManualAccessibility"


def test_restore_turns_off_only_what_we_turned_on(tmp_path):
    apps = Apps({11: CHROME, 14: ("com.brave.Browser", "/Applications/Brave Browser.app", 9.0)},
                refuse=[(11, "AXManualAccessibility")])
    ax_enable.enable(11, apps=apps, data=tmp_path)
    ax_enable.enable(14, apps=apps, data=tmp_path)
    apps.sets.clear()
    assert ax_enable.restore(apps=apps, data=tmp_path) == 2
    assert sorted(apps.sets) == [(11, "AXEnhancedUserInterface", False), (14, "AXManualAccessibility", False)]
    assert not (tmp_path / ax_enable.FILE).exists()


def test_a_restarted_app_under_the_same_pid_is_left_alone(tmp_path):
    apps = Apps({11: CHROME})
    ax_enable.enable(11, apps=apps, data=tmp_path)
    apps.apps[11] = ("com.google.Chrome", "/Applications/Google Chrome.app", 999.0)  # a new launch
    apps.sets.clear()
    assert ax_enable.restore(apps=apps, data=tmp_path) == 0 and apps.sets == []


def test_after_a_crash_the_next_start_sets_it_back(tmp_path):
    apps = Apps({11: CHROME, 12: MAIL})
    ax_enable.enable(11, apps=apps, data=tmp_path)
    ax_enable.reset()  # the process died without restore
    apps.sets.clear()
    ax_enable.enable(12, apps=apps, data=tmp_path)  # the next run's first call checks the file
    assert (11, "AXManualAccessibility", False) in apps.sets
    assert not (tmp_path / ax_enable.FILE).exists()


def test_off_switch_and_own_pid(tmp_path, monkeypatch):
    import os

    apps = Apps({11: CHROME, os.getpid(): CHROME})
    assert ax_enable.enable(os.getpid(), apps=apps, data=tmp_path) == ""
    monkeypatch.setenv("SPACEDIVE_AX_ENABLE", "off")
    assert ax_enable.enable(11, apps=apps, data=tmp_path) == ""
    assert apps.sets == []


def test_the_mask_asks_a_hidden_page_to_fill_in():
    from spacedive.see import mask
    from tests.test_password_web_focus import FakeAX, page

    asked = []
    out = mask.focused_field(page(None, kids=0), FakeAX(), secure_input=lambda: False, hidden_page=lambda: asked.append(1))
    assert out == (False, None) and asked == [1]
