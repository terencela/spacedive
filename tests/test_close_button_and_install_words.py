"""The window's red close button asks like ⌘W; install, shut down and restart buttons are risky words; the real
pointer's default pace matches the one Settings and the overlay show."""

from __future__ import annotations

from pathlib import Path

from spacedive.broker import closing, words


def test_red_close_button_counts_as_closing():
    assert closing.closing("click", "close button", key="close_tab_or_window") == "closes the window or tab"
    src = Path("spacedive/act/agent.py").read_text()
    assert '== "CloseButton"' in src and '("close_tab_or_window", None)' in src


def test_dialog_close_button_still_free():
    assert closing.closing("click", "Close") == ""


def test_install_shutdown_restart_are_risky():
    for label in ("Install", "Install Now", "Shut Down", "Restart", "Jetzt installieren", "Neu starten"):
        assert words.risky(label), label
    assert not words.risky("Installed apps overview list")


def test_mouse_pace_default_matches_settings(monkeypatch):
    from spacedive import settings
    from spacedive.act import mouse

    monkeypatch.delenv("SPACEDIVE_MOUSE_SPEED", raising=False)
    assert mouse.speed() == settings.FIELDS["mouse_speed"].default
