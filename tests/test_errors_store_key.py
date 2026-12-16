"""Settings keeps a pasted key clean, and removing a key says when the app must restart (like setting one does).
The real Keychain is never touched."""
from __future__ import annotations

import io
import json

import pytest

from spacedive import apikey, settings

GEM = "AIzaSy" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p"


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    p = tmp_path / "Spacedive" / ".env"
    monkeypatch.setenv("SPACEDIVE_SETTINGS_FILE", str(p))
    monkeypatch.setenv("SPACEDIVE_NO_KEYCHAIN", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(settings, "running", lambda: [])
    return p


@pytest.mark.parametrize("pasted", [
    f"Bearer {GEM}", f'"{GEM}"', f"'{GEM}'\n", f"  {GEM}  ", f"GEMINI_API_KEY={GEM}", f"export GEMINI_API_KEY=\"{GEM}\"",
    f"“{GEM}”", f"{GEM}  # my key",
])
def test_a_pasted_key_is_stored_clean(env_file, pasted):
    assert settings.store_key("gemini", pasted) == "file"
    assert settings.key_value("gemini") == GEM


def test_clean_still_handles_the_openrouter_line():
    k = "sk-or-v1-" + "1a2b3c4d" * 8
    assert apikey.clean(f"export OPENROUTER_API_KEY='{k}'") == k and apikey.clean(f"bearer {k}") == k


def test_removing_a_key_returns_the_restart_flag(env_file, monkeypatch):
    settings.store_key("gemini", GEM)
    assert settings.remove_key("gemini") == {"ok": True, "name": "gemini", "restart": False}
    assert settings.key_value("gemini") == ""
    settings.store_key("gemini", GEM)
    monkeypatch.setattr(settings, "running", lambda: [4242])
    assert settings.remove_key("gemini")["restart"] is True
    with pytest.raises(ValueError):
        settings.remove_key("nope")


def test_key_rm_cli_prints_the_restart_flag(env_file, monkeypatch, capsys):
    settings.store_key("gemini", GEM)
    monkeypatch.setattr(settings, "running", lambda: [4242])
    assert settings.main(["key-rm", "gemini"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"ok": True, "name": "gemini", "restart": True}


def test_key_cli_cleans_stdin(env_file, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(f"Bearer {GEM}\n"))
    assert settings.main(["key", "gemini"]) == 0
    assert json.loads(capsys.readouterr().out)["ending"] == GEM[-4:] and settings.key_value("gemini") == GEM
