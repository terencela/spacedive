"""The system's own prompts (a permission request, the accessibility warning, "downloaded from the internet, open
it?", a password sheet) are never answered by Spacedive: no click, key or typing there, whatever the saved list,
the policy or "Always allow" says. Looking stays allowed."""
from __future__ import annotations

import pytest

from spacedive import safety


@pytest.fixture(autouse=True)
def _empty_list(monkeypatch):
    monkeypatch.setattr(safety, "read_only_apps", lambda: [])
    monkeypatch.setattr(safety, "paused", lambda: False)


@pytest.mark.parametrize("app", ["UserNotificationCenter", "universalAccessAuthWarn", "CoreServicesUIAgent",
                                 "SecurityAgent", "coreautha"])
@pytest.mark.parametrize("kind", ["click", "key", "type", "fill"])
def test_no_step_runs_in_a_system_prompt(app, kind):
    blocked, line = safety.blocked(kind, app)
    assert blocked == "read_only"
    assert line == "Only you can answer this system prompt."


@pytest.mark.parametrize("kind", ["observe", "read", "point", "look"])
def test_looking_stays_allowed(kind):
    assert safety.blocked(kind, "UserNotificationCenter") == ("", "")


def test_other_apps_keep_their_line(monkeypatch):
    monkeypatch.setattr(safety, "read_only_apps", lambda: ["Banking"])
    assert safety.blocked("click", "Banking") == ("read_only", "Banking is read-only for Spacedive.")
    assert safety.blocked("click", "Notification Center") == ("", "")  # the notification list itself is not a prompt


def test_german_line(monkeypatch):
    from spacedive import lang

    monkeypatch.setattr(lang, "current", lambda: "de")
    assert safety.read_only_line("CoreServicesUIAgent") == "Diese Systemabfrage beantwortest nur du."
