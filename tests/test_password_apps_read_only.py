"""Password and login apps are read-only by default: no click or typing there, even with an empty saved list."""

from __future__ import annotations

from spacedive import safety


def test_password_apps_are_read_only_without_a_saved_list(monkeypatch):
    monkeypatch.setattr(safety, "read_only_apps", lambda: [])
    for app in ("1Password 7", "Keychain Access", "Passwords", "Bitwarden", "SecurityAgent", "loginwindow"):
        assert safety.is_read_only(app), app
        kind, line = safety.blocked("click", app)
        assert kind == "read_only" and ("read-only" in line or "system prompt" in line)


def test_ordinary_apps_stay_free(monkeypatch):
    monkeypatch.setattr(safety, "read_only_apps", lambda: [])
    for app in ("Safari", "Notes", "Mail", "Password Generator Notes", ""):
        assert safety.is_read_only(app) == "", app
    assert safety.always_read_only("1Passwordish") == ""


def test_the_saved_list_still_works(monkeypatch):
    monkeypatch.setattr(safety, "read_only_apps", lambda: ["Banking"])
    assert safety.is_read_only("banking") == "Banking"
