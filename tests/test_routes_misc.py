"""Small things: no invented user name, Google search lines in German too, a misspelled pack never breaks commands."""
import importlib

from spacedive import packs


def test_persona_never_calls_you_wayne(monkeypatch):
    monkeypatch.delenv("USER_NAME", raising=False)
    from spacedive.brain import persona

    persona = importlib.reload(persona)
    assert "Wayne" not in " ".join(persona.HONORIFICS)
    monkeypatch.setenv("USER_NAME", "Anna")
    persona = importlib.reload(persona)
    assert "master Anna" in persona.HONORIFICS
    monkeypatch.delenv("USER_NAME")
    importlib.reload(persona)


def test_google_lines_in_german(monkeypatch, german):
    from spacedive.modes import browser_search

    monkeypatch.setattr(browser_search.time, "sleep", lambda s: None)
    monkeypatch.setattr(browser_search.actions, "press", lambda k: None)
    monkeypatch.setattr(browser_search.actions, "type_text", lambda s: None)
    assert browser_search.google_query("") == "Die Suche ist leer."
    assert browser_search.google_query("Wetter Bern").startswith("Ich suche bei Google nach")


def test_misspelled_pack_fails_soft_once(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("SPACEDIVE_PACKS", str(tmp_path))
    monkeypatch.setenv("SPACEDIVE_PACK", "acmee")
    monkeypatch.setattr(packs, "_ACTIVE", {})
    assert packs.active() is None and packs.active() is None
    assert capsys.readouterr().out.count("not loaded") == 1


def test_pack_connector_runs_once(monkeypatch, tmp_path):
    root = tmp_path / "acme"
    root.mkdir()
    (root / "pack.toml").write_text('name = "acme"\ntitle = "Acme"\nconnector = "c.py"\n')
    (tmp_path / "runs.txt").write_text("")
    (root / "c.py").write_text(f"open({str(tmp_path / 'runs.txt')!r}, 'a').write('x')\ndef context(goal):\n    return 'ctx'\n")
    monkeypatch.setenv("SPACEDIVE_PACKS", str(tmp_path))
    monkeypatch.setenv("SPACEDIVE_PACK", "acme")
    monkeypatch.setattr(packs, "_ACTIVE", {})
    assert [packs.active().context("g") for _ in range(3)] == ["ctx"] * 3
    assert (tmp_path / "runs.txt").read_text() == "x"
